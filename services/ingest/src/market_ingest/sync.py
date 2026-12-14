"""同步服务：分块 + checkpoint 断点续跑 + 预算/中断 + raw 落库 + ODS 批次导出。

可中断/可续跑语义：
- 每完成一个 chunk 就推进 ``checkpoint(last_success_trade_date = chunk_end)``；
- 中断（信号/配额耗尽）只停止后续 chunk，已完成 chunk 的 checkpoint 与 ODS 批次已落盘；
- 下次运行从 ``checkpoint + 1 天`` 开始，重复区间不重抓（幂等，C15）。

只采「不复权」源真值（ADR-002 D2：DWD 存不复权 bar + 复权因子，复权在读侧/DWD 计算），
避免同一条事实以三种口径重复落 ODS 并放大配额消耗。

ODS 导出（A1 → A2 交换格式 v1）按块成批：
- 每个成功 chunk 写一个 ``bar.v1`` 批次（含该块内的停牌证据行 ``suspended: true``）；
- 每个标的每个运行窗口写一个 ``adj_factor.v1`` 批次（已按锚点归一化）；
- 中断后重跑只补剩余块，不会在已完成区间产生缺口。
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

from . import manifest, ods
from .models import (
    AdjFactorRecord,
    AdjType,
    BarRecord,
    FundamentalRecord,
    InstrumentRecord,
    SourceRef,
    SuspensionRecord,
    market_close_at,
    market_now,
)
from .ports import (
    MarketDataSource,
    QuotaExhaustedError,
    RawPage,
    RejectedRow,
    SchemaDriftError,
    SourceAuthError,
    SourceUnavailableError,
)
from .quota import QuotaGuard
from .storage import SqliteStorage

#: 触发 ODS 导出所需的数据源扩展方法（不在 MarketDataSource 端口内，A2 专用）。
_ODS_SOURCE_METHODS = (
    "list_adj_factors",
    "factor_anchor",
    "list_trading_days",
    "list_suspensions",
    "fetch_market_snapshot",
    "fetch_market_factors",
    "fetch_market_suspensions",
)
#: market-wide 模式的 checkpoint scope：checkpoint = 已完成的最后一个交易日。
_MARKET_SCOPE = "market"
#: 快照数据集的 checkpoint scope（无交易日概念，按「同步日」幂等）。
_SNAPSHOT_SCOPE = "snapshot"


@dataclass(frozen=True, slots=True)
class SyncRequest:
    instruments: tuple[str, ...]
    start: date
    end: date
    chunk_days: int = 8766
    dataset: str = "bars"
    #: True = 按交易日全市场批量拉取（L11 P0 默认模式）；instruments 仅作 per-instrument 模式用。
    market_wide: bool = False

    def __post_init__(self) -> None:
        if not self.instruments and not self.market_wide:
            raise ValueError("instruments must not be empty in per-instrument mode")
        if self.chunk_days < 1:
            raise ValueError("chunk_days must be >= 1")
        if self.start > self.end:
            raise ValueError("start must be <= end")


@dataclass(frozen=True, slots=True)
class SyncResult:
    batch_id: str
    dataset: str
    status: str  # succeeded | interrupted | failed
    halted_reason: str | None
    instruments_total: int
    instruments_completed: int
    instruments_skipped: int
    chunks_done: int
    rows_ingested: int
    factor_rows: int
    suspended_rows: int
    rejected_rows: int
    calls_used: int
    ods_batches: int
    started_at: datetime
    finished_at: datetime
    checkpoint_scopes: dict[str, str] = field(default_factory=dict)

    def summary(self) -> dict[str, object]:
        return {
            "batch_id": self.batch_id,
            "dataset": self.dataset,
            "status": self.status,
            "halted_reason": self.halted_reason,
            "instruments_total": self.instruments_total,
            "instruments_completed": self.instruments_completed,
            "instruments_skipped": self.instruments_skipped,
            "chunks_done": self.chunks_done,
            "rows_ingested": self.rows_ingested,
            "factor_rows": self.factor_rows,
            "suspended_rows": self.suspended_rows,
            "rejected_rows": self.rejected_rows,
            "calls_used": self.calls_used,
            "ods_batches": self.ods_batches,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "checkpoint_scopes": dict(self.checkpoint_scopes),
        }


def iter_chunks(start: date, end: date, chunk_days: int) -> Iterator[tuple[date, date]]:
    """按自然日切块，最后一块截断到 ``end``。"""
    cursor = start
    while cursor <= end:
        chunk_end = min(end, cursor + timedelta(days=chunk_days - 1))
        yield cursor, chunk_end
        cursor = chunk_end + timedelta(days=1)


def chunk_count(start: date, end: date, chunk_days: int) -> int:
    return sum(1 for _ in iter_chunks(start, end, chunk_days))


def _approx_pages(start: date, end: date, *, page_limit: int, trading_days_per_year: int = 243) -> int:
    days = (end - start).days + 1
    approx_rows = int(days / 366 * trading_days_per_year) + 1
    return max(1, -(-approx_rows // page_limit))


def estimate_calls(
    instruments: int,
    start: date,
    end: date,
    *,
    chunk_days: int,
    page_limit: int,
    trading_days_per_year: int = 243,
) -> int:
    """日线调用估算（兼容旧接口；优先用 :func:`estimate_plan` 看完整预算分解）。"""
    if instruments < 1:
        return 0
    total = 0
    for chunk_start, chunk_end in iter_chunks(start, end, chunk_days):
        total += _approx_pages(chunk_start, chunk_end, page_limit=page_limit, trading_days_per_year=trading_days_per_year)
    return total * instruments


def estimate_plan(
    instruments: int,
    start: date,
    end: date,
    *,
    chunk_days: int,
    page_limit: int,
    calls_per_minute: int = 500,
    reserve_ratio: float = 0.2,
    first_run: bool = True,
    trading_days_per_year: int = 243,
) -> dict[str, Any]:
    """回补预算分解（四列口径：每标的调用 × 标的数 = 总数 ÷ 单分钟配额 = 预计耗时）。

    - ``bars``：分块后每块的日线页数；
    - ``factors``：整个窗口的复权因子页数（每标的 1 次窗口抓取，含分页）；
    - ``anchor``：首次运行每标的 1 次锚点抓取（1990-12-19 起的因子页数，通常 2 页，按 2 计）；
    - ``suspensions``：按交易日批量取停牌，最多「区间内交易日数」次（全市场共享，非每标的）；
      实际只在出现「交易日无 bar」时才调用，正常行情下接近 0。
    """
    if instruments < 1:
        return {"instruments": 0, "calls_per_instrument": 0, "total_calls": 0}
    bars = estimate_calls(
        instruments, start, end, chunk_days=chunk_days, page_limit=page_limit,
        trading_days_per_year=trading_days_per_year,
    )
    factor_pages = _approx_pages(start, end, page_limit=page_limit, trading_days_per_year=trading_days_per_year)
    factors = factor_pages * instruments
    anchor_pages_per_instrument = _approx_pages(date(1990, 12, 19), end, page_limit=page_limit, trading_days_per_year=trading_days_per_year)
    anchors = anchor_pages_per_instrument * instruments if first_run else 0
    trading_days = int(((end - start).days + 1) / 366 * trading_days_per_year) + 1
    # 停牌证据：每交易日最多 1 次（全市场一次拿完），不是每标的一次（L8）。
    suspensions_upper = trading_days
    per_instrument = bars // instruments + factor_pages + (anchor_pages_per_instrument if first_run else 0)
    total = bars + factors + anchors + suspensions_upper
    effective_per_minute = max(1, int(calls_per_minute * (1.0 - reserve_ratio)))
    eta_minutes = -(-total // effective_per_minute)
    return {
        "instruments": instruments,
        "chunks_per_instrument": chunk_count(start, end, chunk_days),
        "bars_calls_per_instrument": bars // instruments,
        "factor_calls_per_instrument": factor_pages,
        "anchor_calls_per_instrument": anchor_pages_per_instrument if first_run else 0,
        "calls_per_instrument": per_instrument,
        "bars_calls": bars,
        "factor_calls": factors,
        "anchor_calls": anchors,
        "suspension_calls_upper_bound": suspensions_upper,
        "total_calls": total,
        "calls_per_minute": calls_per_minute,
        "effective_calls_per_minute": effective_per_minute,
        "eta_minutes": eta_minutes,
        "eta_hours": round(eta_minutes / 60, 2),
    }


def estimate_market_plan(
    start: date,
    end: date,
    *,
    calls_per_minute: int = 500,
    reserve_ratio: float = 0.2,
    include_factors: bool = True,
    anchors_first_run: int = 0,
    trading_days_per_year: int = 243,
) -> dict[str, Any]:
    """market-wide 预算：每交易日 3 次（日线 + 因子 + 停牌名单）+ 首次锚点。

    四列口径改为「每交易日调用 × 交易日数 = 总调用 ÷ 单分钟配额 = 预计耗时」；
    ``anchors_first_run`` = 首次运行需补锚点的标的数（走 per-instrument 锚点抓取，
    之后由 ``ingest_factor_anchor`` 缓存，增量运行不再消耗）。
    """
    calendar_days = (end - start).days + 1
    trading_days = max(1, int(calendar_days / 366 * trading_days_per_year) + 1)
    bars = trading_days  # 全市场日线 ~5400 行 < page_limit，通常 1 页/日
    factors = trading_days if include_factors else 0
    suspensions = trading_days if include_factors else 0
    calendar = 1
    total = bars + factors + suspensions + calendar + max(0, anchors_first_run)
    effective_per_minute = max(1, int(calls_per_minute * (1.0 - reserve_ratio)))
    eta_minutes = -(-total // effective_per_minute)
    per_day = 3 if include_factors else 1
    return {
        "mode": "market_wide",
        "trading_days": trading_days,
        "calls_per_trading_day": per_day,
        "bars_calls": bars,
        "factor_calls": factors,
        "suspension_calls": suspensions,
        "calendar_calls": calendar,
        "anchor_calls": max(0, anchors_first_run),
        "total_calls": total,
        "calls_per_minute": calls_per_minute,
        "effective_calls_per_minute": effective_per_minute,
        "eta_minutes": eta_minutes,
        "eta_hours": round(eta_minutes / 60, 2),
    }


class BarsSyncService:
    """日线同步编排：数据源端口 + 存储 + ODS 导出，不含任何数据源细节。"""

    def __init__(
        self,
        source: MarketDataSource,
        storage: SqliteStorage,
        *,
        guard: QuotaGuard | None = None,
        clock: Callable[[], datetime] = market_now,
        ods_root: str | Path | None = None,
        skip_factor_anchor: bool = False,
    ) -> None:
        self._source = source
        self._storage = storage
        self._guard = guard
        self._clock = clock
        self._ods_root = Path(ods_root) if ods_root is not None else None
        # L180: SKIP_ANCHOR_PRELOAD=1 时跳过 bars 主循环的 _ensure_anchors + fetch_market_factors，
        # 让 raw bars 先落 ODS（mirror 1000/UTC-day 对 5580 instrument 远不够 anchor 全量预取；
        # serving.v_cend_* 视图当前只读 dwd_stock_bar_daily.close/volume/amount，不依赖 adj_factor）。
        self._skip_factor_anchor = skip_factor_anchor
        if self._ods_root is not None:
            missing = [name for name in _ODS_SOURCE_METHODS if not callable(getattr(source, name, None))]
            if missing:
                raise ValueError(
                    f"ODS export requires source extension methods {missing} (adapter must implement them)"
                )

    # ---------- 主流程 ----------

    def sync(self, request: SyncRequest, *, interrupt: Callable[[], bool] | None = None) -> SyncResult:
        is_interrupted = interrupt or (lambda: False)
        if request.market_wide:
            return self._sync_market(request, is_interrupted)
        started_at = self._clock()
        run_id = self._new_batch_id(started_at)
        self._storage.create_batch(run_id, request.dataset, adapter_name(self._source), started_at)

        rows_ingested = 0
        factor_rows = 0
        suspended_rows = 0
        ods_batches = 0
        chunks_done = 0
        completed = 0
        skipped = 0
        checkpoints: dict[str, str] = {}
        status = "succeeded"
        halted: str | None = None

        raw_sink = lambda page: self._storage.append_raw_page(  # noqa: E731
            run_id, page, created_at=self._clock()
        )
        reject_sink = lambda row: self._storage.append_rejected(  # noqa: E731
            run_id, row, created_at=self._clock()
        )

        capture_factory = getattr(self._source, "capture", None)
        context = (
            capture_factory(raw_sink, reject_sink) if callable(capture_factory) else nullcontext()
        )

        suspension_cache: dict[date, frozenset[str]] = {}

        try:
            with context:
                trading_days = self._load_trading_days(request)
                for instrument_id in request.instruments:
                    resume_from = self._resume_point(request.dataset, instrument_id)
                    window_start = max(request.start, resume_from) if resume_from else request.start
                    if window_start > request.end:
                        skipped += 1
                        continue

                    instrument_ok = True
                    try:
                        if self._ods_root is not None:
                            factor_rows, ods_batches = self._fetch_and_write_factors(
                                request, instrument_id, window_start, run_id, factor_rows, ods_batches
                            )
                    except (QuotaExhaustedError, SourceAuthError, SchemaDriftError, SourceUnavailableError) as exc:
                        status, halted = self._classify_failure(exc)
                        instrument_ok = False

                    chunks = list(iter_chunks(window_start, request.end, max(1, request.chunk_days))) if instrument_ok else []
                    for chunk_start, chunk_end in chunks:
                        if is_interrupted():
                            status, halted = "interrupted", "interrupt_signal"
                            instrument_ok = False
                            break
                        rejected_before = self._storage.count_rejected(run_id)
                        try:
                            bars = self._source.list_bars(
                                instrument_id, chunk_start, chunk_end, AdjType.NONE
                            )
                        except (QuotaExhaustedError, SourceAuthError, SchemaDriftError, SourceUnavailableError) as exc:
                            status, halted = self._classify_failure(exc)
                            instrument_ok = False
                            break

                        chunk_rejected = self._storage.count_rejected(run_id) - rejected_before
                        suspensions = self._suspension_evidence(
                            instrument_id, bars, chunk_start, chunk_end, trading_days, suspension_cache, request
                        )
                        if self._ods_root is not None:
                            self._write_bar_batch(
                                request, instrument_id, chunk_start, bars, suspensions,
                                chunk_rejected, run_id,
                            )
                            ods_batches += 1
                        suspended_rows += len(suspensions)
                        rows_ingested += len(bars)
                        chunks_done += 1
                        self._storage.set_checkpoint(
                            request.dataset, instrument_id, chunk_end, run_id, self._clock()
                        )
                        checkpoints[instrument_id] = chunk_end.isoformat()

                    if instrument_ok:
                        completed += 1
                    else:
                        break

            finished_at = self._clock()
            self._storage.finish_batch(
                run_id,
                finished_at=finished_at,
                status=status,
                row_count=rows_ingested,
                rejected_count=self._storage.count_rejected(run_id),
                note=halted,
            )
        except BaseException:
            self._storage.finish_batch(
                run_id,
                finished_at=self._clock(),
                status="failed",
                row_count=rows_ingested,
                rejected_count=self._storage.count_rejected(run_id),
                note="unexpected_error",
            )
            raise

        finished_at = self._clock()
        return SyncResult(
            batch_id=run_id,
            dataset=request.dataset,
            status=status,
            halted_reason=halted,
            instruments_total=len(request.instruments),
            instruments_completed=completed,
            instruments_skipped=skipped,
            chunks_done=chunks_done,
            rows_ingested=rows_ingested,
            factor_rows=factor_rows,
            suspended_rows=suspended_rows,
            rejected_rows=self._storage.count_rejected(run_id),
            calls_used=self._guard.run_calls if self._guard is not None else 0,
            ods_batches=ods_batches,
            started_at=started_at,
            finished_at=finished_at,
            checkpoint_scopes=checkpoints,
        )

    # ---------- market-wide（按交易日全市场，L11/L12） ----------

    def _sync_market(self, request: SyncRequest, is_interrupted: Callable[[], bool]) -> SyncResult:
        """按交易日循环：日线/因子/停牌各 1 次/日；checkpoint 记「已完成到哪天」。"""
        started_at = self._clock()
        run_id = self._new_batch_id(started_at)
        self._storage.create_batch(run_id, request.dataset, adapter_name(self._source), started_at)

        rows_ingested = 0
        factor_rows = 0
        suspended_rows = 0
        ods_batches = 0
        days_done = 0
        status = "succeeded"
        halted: str | None = None
        checkpoints: dict[str, str] = {}
        anchors: dict[str, Decimal] = {}

        raw_sink = lambda page: self._storage.append_raw_page(  # noqa: E731
            run_id, page, created_at=self._clock()
        )
        reject_sink = lambda row: self._storage.append_rejected(  # noqa: E731
            run_id, row, created_at=self._clock()
        )
        capture_factory = getattr(self._source, "capture", None)
        context = (
            capture_factory(raw_sink, reject_sink) if callable(capture_factory) else nullcontext()
        )

        try:
            with context:
                all_days = self._load_trading_days(request)
                resume = self._storage.get_checkpoint(request.dataset, _MARKET_SCOPE)
                window = [day for day in all_days if resume is None or day > resume]
                for day in window:
                    if is_interrupted():
                        status, halted = "interrupted", "interrupt_signal"
                        break
                    rejected_before = self._storage.count_rejected(run_id)
                    try:
                        bars = self._source.fetch_market_snapshot(day)  # type: ignore[attr-defined]
                        suspensions: list[SuspensionRecord] = []
                        factors: list[AdjFactorRecord] = []
                        if self._ods_root is not None:
                            bar_ids = {bar.instrument_id for bar in bars}
                            # 防御：当天既有 bar 又在停牌名单的标的不重复出证据行（同一 (instrument, date) 唯一）。
                            suspensions = [
                                record
                                for record in self._source.fetch_market_suspensions(day)  # type: ignore[attr-defined]
                                if record.instrument_id not in bar_ids
                            ]
                            # L180: SKIP_ANCHOR_PRELOAD 跳过 anchor 预取，让 raw bars 先落地。
                            if not self._skip_factor_anchor:
                                self._ensure_anchors([bar.instrument_id for bar in bars], anchors)
                                factors = self._source.fetch_market_factors(day, anchors=anchors)  # type: ignore[attr-defined]
                    except (QuotaExhaustedError, SourceAuthError, SchemaDriftError, SourceUnavailableError) as exc:
                        status, halted = self._classify_failure(exc)
                        break

                    day_rejected = self._storage.count_rejected(run_id) - rejected_before
                    if self._ods_root is not None:
                        self._write_ods_batch(
                            f"{run_id}-market-{day:%Y%m%d}",
                            "bar",
                            self._market_source(day, bars, suspensions),
                            ods.bar_rows(bars, suspensions),
                            rows_rejected=day_rejected,
                        )
                        ods_batches += 1
                        if factors:
                            self._write_ods_batch(
                                f"{run_id}-market-{day:%Y%m%d}-factor",
                                "adj_factor",
                                factors[0].source,
                                ods.adj_factor_rows(factors),
                                rows_rejected=day_rejected,
                            )
                            ods_batches += 1
                    rows_ingested += len(bars)
                    suspended_rows += len(suspensions)
                    factor_rows += len(factors)
                    days_done += 1
                    self._storage.set_checkpoint(
                        request.dataset, _MARKET_SCOPE, day, run_id, self._clock()
                    )
                    checkpoints[_MARKET_SCOPE] = day.isoformat()

            finished_at = self._clock()
            self._storage.finish_batch(
                run_id,
                finished_at=finished_at,
                status=status,
                row_count=rows_ingested,
                rejected_count=self._storage.count_rejected(run_id),
                note=halted,
            )
        except BaseException:
            self._storage.finish_batch(
                run_id,
                finished_at=self._clock(),
                status="failed",
                row_count=rows_ingested,
                rejected_count=self._storage.count_rejected(run_id),
                note="unexpected_error",
            )
            raise

        finished_at = self._clock()
        return SyncResult(
            batch_id=run_id,
            dataset=request.dataset,
            status=status,
            halted_reason=halted,
            instruments_total=0,
            instruments_completed=0,
            instruments_skipped=0,
            chunks_done=days_done,
            rows_ingested=rows_ingested,
            factor_rows=factor_rows,
            suspended_rows=suspended_rows,
            rejected_rows=self._storage.count_rejected(run_id),
            calls_used=self._guard.run_calls if self._guard is not None else 0,
            ods_batches=ods_batches,
            started_at=started_at,
            finished_at=finished_at,
            checkpoint_scopes=checkpoints,
        )

    def _ensure_anchors(self, instrument_ids: Sequence[str], cache: dict[str, Decimal]) -> None:
        """按需补锚点（SQLite 缓存；首次全市场回补每标的 1 次，之后不再消耗配额）。"""
        missing = sorted({instrument_id for instrument_id in instrument_ids if instrument_id not in cache})
        if not missing:
            return
        source = self._source
        for instrument_id in missing:
            stored = self._storage.get_factor_anchor(instrument_id)
            if stored is None:
                anchor_date, anchor_value = source.factor_anchor(instrument_id)  # type: ignore[attr-defined]
                self._storage.set_factor_anchor(
                    instrument_id,
                    anchor_date,
                    anchor_value,
                    source=adapter_name(source),
                    updated_at=self._clock(),
                )
            else:
                anchor_value = stored[1]
            cache[instrument_id] = anchor_value

    def _market_source(
        self, day: date, bars: Sequence[BarRecord], suspensions: Sequence[SuspensionRecord]
    ) -> SourceRef:
        if bars:
            return bars[0].source
        if suspensions:
            return suspensions[0].source
        return SourceRef(
            source=adapter_name(self._source), as_of=_close_as_of(day), fetched_at=self._clock()
        )

    # ---------- 复权因子（ODS adj_factor.v1） ----------

    def _fetch_and_write_factors(
        self,
        request: SyncRequest,
        instrument_id: str,
        window_start: date,
        run_id: str,
        factor_rows: int,
        ods_batches: int,
    ) -> tuple[int, int]:
        source = self._source
        anchor = self._storage.get_factor_anchor(instrument_id)
        if anchor is None:
            anchor = source.factor_anchor(instrument_id)  # type: ignore[attr-defined]
            self._storage.set_factor_anchor(
                instrument_id, anchor[0], anchor[1], source=adapter_name(source), updated_at=self._clock()
            )
        records: list[AdjFactorRecord] = source.list_adj_factors(  # type: ignore[attr-defined]
            instrument_id, window_start, request.end, anchor=anchor[1]
        )
        factor_rows += len(records)
        if self._ods_root is not None and records:
            self._write_ods_batch(
                f"{run_id}-{_slug(instrument_id)}-factor",
                "adj_factor",
                # 同 bar：信封 as_of 取批次内最新一条，避免行级 as_of 早于交易日。
                max(records, key=lambda record: record.trade_date).source,
                ods.adj_factor_rows(records),
            )
            ods_batches += 1
        return factor_rows, ods_batches

    # ---------- 停牌证据（L8：按交易日批量） ----------

    def _load_trading_days(self, request: SyncRequest) -> list[date]:
        if self._ods_root is None:
            return []
        return list(self._source.list_trading_days(request.start, request.end))  # type: ignore[attr-defined]

    def _suspension_evidence(
        self,
        instrument_id: str,
        bars: Sequence[BarRecord],
        chunk_start: date,
        chunk_end: date,
        trading_days: Sequence[date],
        cache: dict[date, frozenset[str]],
        request: SyncRequest,
    ) -> list[SuspensionRecord]:
        """该 chunk 内「交易日但无 bar」的日期 → 按日批量查停牌名单（全运行每天最多 1 次）。"""
        if self._ods_root is None:
            return []
        bar_dates = {bar.trade_date for bar in bars}
        missing = [day for day in trading_days if chunk_start <= day <= chunk_end and day not in bar_dates]
        if not missing:
            return []
        for day in missing:
            if day in cache:
                continue
            records = self._source.list_suspensions([day], request.instruments)  # type: ignore[attr-defined]
            cache[day] = frozenset(record.instrument_id for record in records)
        fetched_at = self._clock()
        return self._suspension_rows(instrument_id, missing, cache, fetched_at)

    def _suspension_rows(
        self,
        instrument_id: str,
        missing: Sequence[date],
        cache: dict[date, frozenset[str]],
        fetched_at: datetime,
    ) -> list[SuspensionRecord]:
        rows: list[SuspensionRecord] = []
        for day in missing:
            if instrument_id not in cache[day]:
                continue
            rows.append(
                SuspensionRecord(
                    instrument_id=instrument_id,
                    trade_date=day,
                    source=SourceRef(source=adapter_name(self._source), as_of=_close_as_of(day), fetched_at=fetched_at),
                )
            )
        return rows

    # ---------- ODS 写出 ----------

    def _write_bar_batch(
        self,
        request: SyncRequest,
        instrument_id: str,
        chunk_start: date,
        bars: Sequence[BarRecord],
        suspensions: Sequence[SuspensionRecord],
        rows_rejected: int,
        run_id: str,
    ) -> None:
        rows = ods.bar_rows(bars, suspensions)
        # 批次信封的 as_of 必须是「批次内最新交易日收盘」：A2 loader 让行级 source/as_of
        # 继承信封，若取最早一条会导致后续交易日的 as_of 早于交易日（COMP-02 blocker）。
        if bars:
            source = max(bars, key=lambda bar: bar.trade_date).source
        elif suspensions:
            source = max(suspensions, key=lambda record: record.trade_date).source
        else:
            source = None
        if source is None:
            return  # 空块（无 bar 且无停牌证据）不产空批次
        self._write_ods_batch(
            f"{run_id}-{_slug(instrument_id)}-{chunk_start:%Y%m%d}",
            "bar",
            source,
            rows,
            rows_rejected=rows_rejected,
        )

    def _write_ods_batch(
        self,
        batch_id: str,
        endpoint: str,
        source: SourceRef,
        rows: list[dict[str, Any]],
        *,
        rows_rejected: int = 0,
    ) -> None:
        assert self._ods_root is not None
        ods.write_batch(
            self._ods_root,
            ods.OdsBatch(
                batch_id=batch_id,
                endpoint=endpoint,
                source=source,
                rows=tuple(rows),
                rows_rejected=rows_rejected,
            ),
        )

    # ---------- 工具 ----------

    def _resume_point(self, dataset: str, instrument_id: str) -> date | None:
        checkpoint = self._storage.get_checkpoint(dataset, instrument_id)
        return None if checkpoint is None else checkpoint + timedelta(days=1)

    @staticmethod
    def _classify_failure(exc: Exception) -> tuple[str, str]:
        if isinstance(exc, QuotaExhaustedError):
            return "interrupted", "quota_exhausted"
        if isinstance(exc, SourceAuthError):
            return "failed", "source_auth"
        if isinstance(exc, SchemaDriftError):
            return "failed", "schema_drift"
        return "failed", "source_unavailable"

    @staticmethod
    def _new_batch_id(now: datetime) -> str:
        return f"ing-{now.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"


# --------------------------------------------------------------------------
# 主数据 / 财务摘要（L16/L17）：一次性批次，无 checkpoint（幂等覆盖由 A2 DWD 落库保证）
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MasterSyncResult:
    """主数据 / 财务最小批次的运行结果。"""

    batch_id: str
    dataset: str
    status: str  # succeeded | failed
    rows: int
    rejected_rows: int
    calls_used: int
    started_at: datetime
    finished_at: datetime
    ods_path: str | None = None
    checksum_sha256: str = ""

    def summary(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "dataset": self.dataset,
            "status": self.status,
            "rows": self.rows,
            "rejected_rows": self.rejected_rows,
            "calls_used": self.calls_used,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "ods_path": self.ods_path,
        }


def new_run_id(now: datetime) -> str:
    """运行 id：同一批次族的前缀（instrument/fundamental 共用）。"""
    return f"ing-{now.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"


def _master_source(source: object, records: Sequence[object], *, clock: Callable[[], datetime]) -> SourceRef:
    for record in records:
        ref = getattr(record, "source", None)
        if isinstance(ref, SourceRef):
            return ref
    now = clock()
    return SourceRef(source=adapter_name(source), as_of=market_close_at(now.date()), fetched_at=now)


def _require_method(source: object, name: str) -> None:
    if not callable(getattr(source, name, None)):
        raise ValueError(f"adapter {adapter_name(source)!r} does not provide {name}() (L16 master batch)")


def sync_instrument_master(
    source: object,
    storage: SqliteStorage,
    *,
    ods_root: str | Path | None = None,
    clock: Callable[[], datetime] = market_now,
    run_id: str | None = None,
    guard: QuotaGuard | None = None,
    display: bool = False,
) -> MasterSyncResult:
    """一次 ``stock_basic`` 取全量在册 → ``instrument.v1`` 批次（L17）。

    ``display=True`` 时按 H4 m01335 产 display 白名单 7 字段并做硬校验；
    internal 批次（默认）保留 ``code``/``lot_size``。

    调用数固定 1 次（不随标的变化）；不做 checkpoint：主数据是全量覆盖语义。
    """
    _require_method(source, "fetch_instruments")
    now = clock()
    run_id = run_id or new_run_id(now)
    batch_id = f"{run_id}-instrument"
    storage.create_batch(batch_id, "instrument", adapter_name(source), now)

    def _raw(page: RawPage) -> None:
        storage.append_raw_page(batch_id, page, created_at=clock())

    def _reject(row: RejectedRow) -> None:
        storage.append_rejected(batch_id, row, created_at=clock())

    started = now
    status = "succeeded"
    records: list[InstrumentRecord] = []
    capture_factory = getattr(source, "capture", None)
    try:
        with capture_factory(_raw, _reject) if callable(capture_factory) else nullcontext():
            records = list(source.fetch_instruments())  # type: ignore[attr-defined]
    except SourceUnavailableError:
        status = "failed"
    except SchemaDriftError:
        status = "failed"

    rejected = storage.count_rejected(batch_id)
    finished = clock()
    storage.finish_batch(
        batch_id,
        finished_at=finished,
        status=status,
        row_count=len(records),
        rejected_count=rejected,
        note=None if status == "succeeded" else "source failure during instrument master fetch",
    )
    ods_path: str | None = None
    rows = tuple(ods.instrument_rows(records, for_display=display))
    if display:
        ods.validate_display_instrument_rows(rows)
    if status == "succeeded" and ods_root is not None:
        batch = ods.OdsBatch(
            batch_id=batch_id,
            endpoint="instrument",
            source=_master_source(source, records, clock=clock),
            rows=rows,
            rows_rejected=rejected,
            partition_date_override=now.date(),
        )
        ods_path = str(ods.write_batch(ods_root, batch))
    checksum = ""
    if status == "succeeded":
        payload = json.dumps(list(rows), ensure_ascii=False, sort_keys=True)
        checksum = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return MasterSyncResult(
        batch_id=batch_id,
        dataset="instrument",
        status=status,
        rows=len(records),
        rejected_rows=rejected,
        calls_used=guard.run_calls if guard is not None else 0,
        started_at=started,
        finished_at=finished,
        ods_path=ods_path,
        checksum_sha256=checksum,
    )


def sync_fundamentals(
    source: object,
    storage: SqliteStorage,
    *,
    instrument_ids: Sequence[str],
    ods_root: str | Path | None = None,
    clock: Callable[[], datetime] = market_now,
    run_id: str | None = None,
    guard: QuotaGuard | None = None,
) -> MasterSyncResult:
    """切片标的的最近一期财务摘要 → ``fundamental.v1`` 批次（L16 最小批次）。

    每标的 2 次调用（财务指标 + 利润表绝对值）；无已披露数据的标的不产行（serving 返 404）。
    """
    if not instrument_ids:
        raise ValueError("instrument_ids must not be empty")
    _require_method(source, "fetch_fundamentals")
    now = clock()
    run_id = run_id or new_run_id(now)
    batch_id = f"{run_id}-fundamental"
    storage.create_batch(batch_id, "fundamental", adapter_name(source), now)

    def _raw(page: RawPage) -> None:
        storage.append_raw_page(batch_id, page, created_at=clock())

    def _reject(row: RejectedRow) -> None:
        storage.append_rejected(batch_id, row, created_at=clock())

    started = now
    status = "succeeded"
    records: list[FundamentalRecord] = []
    capture_factory = getattr(source, "capture", None)
    try:
        with capture_factory(_raw, _reject) if callable(capture_factory) else nullcontext():
            records = list(source.fetch_fundamentals(list(instrument_ids)))  # type: ignore[attr-defined]
    except SourceUnavailableError:
        status = "failed"
    except SchemaDriftError:
        status = "failed"

    rejected = storage.count_rejected(batch_id)
    finished = clock()
    storage.finish_batch(
        batch_id,
        finished_at=finished,
        status=status,
        row_count=len(records),
        rejected_count=rejected,
        note=None if status == "succeeded" else "source failure during fundamental fetch",
    )
    ods_path: str | None = None
    if status == "succeeded" and ods_root is not None:
        batch = ods.OdsBatch(
            batch_id=batch_id,
            endpoint="fundamental",
            source=_master_source(source, records, clock=clock),
            rows=tuple(ods.fundamental_rows(records)),
            rows_rejected=rejected,
            partition_date_override=(
                max(record.report_end_date for record in records) if records else now.date()
            ),
        )
        ods_path = str(ods.write_batch(ods_root, batch))
    return MasterSyncResult(
        batch_id=batch_id,
        dataset="fundamental",
        status=status,
        rows=len(records),
        rejected_rows=rejected,
        calls_used=guard.run_calls if guard is not None else 0,
        started_at=started,
        finished_at=finished,
        ods_path=ods_path,
    )


# --------------------------------------------------------------------------
# 研究数据集（KD-AIP0-INF-05）：按交易日 checkpoint，ODS 只读可查，DWD 归 A2
# --------------------------------------------------------------------------


def _research_mode(source: object, dataset: str) -> str:
    """数据集抓取形态由适配器声明（业务层不 import 适配层实现）。"""
    mode_fn = getattr(source, "research_mode", None)
    if callable(mode_fn):
        mode = mode_fn(dataset)
        if mode in ("daily", "snapshot", "per_instrument", "per_period"):
            return str(mode)
    return "daily"


#: 季末日（MMDD）：per_period 模式的迭代日期集合（L208 方案甲）。
_PERIOD_ENDS: tuple[tuple[int, int], ...] = ((3, 31), (6, 30), (9, 30), (12, 31))


def _period_dates(start: date, end: date) -> list[date]:
    """窗口内所有季末日（升序）。

    per_period **不按 checkpoint 收窄窗口**：季频行在报告期结束后数周才公告，
    收窄到 resume+1 会永久错过尚未拉取的新报告期；VIP 端点 1 通/期、
    750 天窗口至多 8 期，全窗口幂等重拉的成本可接受（L208 裁定 3）。
    """
    dates: list[date] = []
    for year in range(start.year, end.year + 1):
        for month, day in _PERIOD_ENDS:
            candidate = date(year, month, day)
            if start <= candidate <= end:
                dates.append(candidate)
    return sorted(dates)


def _period_as_of(rows: Sequence[Mapping[str, Any]]) -> datetime | None:
    """季频批次 as_of = 行内 announced_at 最大值（L208 裁定 5）。

    C04：announced_at（公告日）必然不晚于抓取日 → as_of ≤ fetched_at 天然成立；
    行内无 announced_at（或格式非法）→ None，由 _write 回退 fetched_at。
    """
    announced = [str(row["announced_at"]) for row in rows if row.get("announced_at")]
    if not announced:
        return None
    try:
        latest = date.fromisoformat(max(announced))
    except ValueError:
        return None
    from .models import MARKET_TZ  # 局部导入（同 _close_as_of 模式）

    return datetime(latest.year, latest.month, latest.day, tzinfo=MARKET_TZ)


def estimate_research_plan(
    datasets: Sequence[str],
    start: date,
    end: date,
    *,
    index_codes: Sequence[str] = (),
    instruments: Sequence[str] = (),
    modes: Mapping[str, str] | None = None,
    calls_per_minute: int = 500,
    reserve_ratio: float = 0.2,
    trading_days_per_year: int = 243,
) -> dict[str, Any]:
    """研究接入预算：日频按交易日，快照按 1 次，逐标的按标的数。

    ``modes`` 缺省全部按日频（调用方无法拿到适配器形态时用，属保守上界）。
    """
    calendar_days = (end - start).days + 1
    trading_days = max(1, int(calendar_days / 366 * trading_days_per_year) + 1)
    modes = dict(modes or {})
    calls_by_dataset: dict[str, int] = {}
    per_day = 0
    for dataset in datasets:
        mode = modes.get(dataset, "daily")
        if mode == "per_period":
            # 窗口内季末日各 1 通（VIP 全市场），非交易日数也非标的数。
            calls = len(_period_dates(start, end))
            per_day = max(per_day, calls)
        elif mode == "per_instrument":
            calls = max(1, len(instruments))
            per_day = max(per_day, calls)
        elif mode == "snapshot":
            calls = 1
            per_day = max(per_day, 1)
        elif dataset == "index_daily" and index_codes:
            calls = trading_days * len(index_codes)
            per_day += len(index_codes)
        else:
            calls = trading_days
            per_day += 1
        calls_by_dataset[dataset] = calls
    calendar_calls = 1 if any(modes.get(name, "daily") != "snapshot" for name in datasets) else 0
    total = sum(calls_by_dataset.values()) + calendar_calls
    effective_per_minute = max(1, int(calls_per_minute * (1.0 - reserve_ratio)))
    eta_minutes = -(-total // effective_per_minute)
    return {
        "mode": "research",
        "datasets": list(datasets),
        "dataset_modes": {name: modes.get(name, "daily") for name in datasets},
        "trading_days": trading_days,
        "calls_per_trading_day": per_day,
        "calls_by_dataset": calls_by_dataset,
        "calendar_calls": calendar_calls,
        "total_calls": total,
        "calls_per_minute": calls_per_minute,
        "effective_calls_per_minute": effective_per_minute,
        "eta_minutes": eta_minutes,
        "eta_hours": round(eta_minutes / 60, 2),
    }


@dataclass(frozen=True, slots=True)
class ResearchSyncResult:
    """研究数据集同步结果（按 dataset 独立 checkpoint）。"""

    run_id: str
    datasets: tuple[str, ...]
    status: str  # succeeded | interrupted | failed
    halted_reason: str | None
    days_done: int
    rows_by_dataset: dict[str, int]
    ods_batches: int
    rejected_rows: int
    calls_used: int
    started_at: datetime
    finished_at: datetime
    checkpoints: dict[str, str] = field(default_factory=dict)
    #: 只有当前快照、缺历史进出成分的数据集（H4 m02718）：下游回测必须排除。
    current_snapshot_only: tuple[str, ...] = ()

    def summary(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "datasets": list(self.datasets),
            "status": self.status,
            "halted_reason": self.halted_reason,
            "days_done": self.days_done,
            "rows_by_dataset": dict(self.rows_by_dataset),
            "rows_total": sum(self.rows_by_dataset.values()),
            "ods_batches": self.ods_batches,
            "rejected_rows": self.rejected_rows,
            "calls_used": self.calls_used,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "checkpoints": dict(self.checkpoints),
            "current_snapshot_only": list(self.current_snapshot_only),
        }


def sync_research(
    source: object,
    storage: SqliteStorage,
    *,
    datasets: Sequence[str],
    start: date,
    end: date,
    ods_root: str | Path | None = None,
    index_codes: Sequence[str] = (),
    instruments: Sequence[str] = (),
    board_codes: Sequence[str] = (),
    clock: Callable[[], datetime] = market_now,
    guard: QuotaGuard | None = None,
    interrupt: Callable[[], bool] | None = None,
    manifest_root: str | Path | None = None,
    operator: str | None = None,
) -> ResearchSyncResult:
    """研究数据集同步：按数据集形态抓取 → canonical ODS 行 → checkpoint 续跑。

    五种形态（由适配器 ``research_mode`` 声明）：
    - ``daily``：按交易日逐日抓取，checkpoint 记到日；
    - ``snapshot``：无日期快照（行业树/成分表），一次写入，同日重跑跳过；
    - ``per_instrument``：逐标的按区间抓取（逐标的财务数据），checkpoint 记到标的；
    - ``per_period``：按窗口内季末日迭代、VIP 端点全市场 1 通/期（fina_indicator/
      income 的 vip 端点，L208 方案甲）；**不做 resume 收窄**，每次全窗口幂等重拉；
    - ``per_board``：逐板块代码抓取（dc_member），checkpoint 记到板块。

    验收口径：只保证「数据正确落到 ODS + 字段映射清晰」；DWD/DWS 由 A2 建。
    接口无权限/不可用 → 显式 ``failed``，**绝不造数**。
    """
    requested = tuple(datasets)
    if not requested:
        raise ValueError("datasets must not be empty")
    if start > end:
        raise ValueError("start must be <= end")
    _require_method(source, "fetch_research")
    supported = getattr(source, "research_datasets", None)
    if supported is not None:
        unknown = [name for name in requested if name not in supported]
        if unknown:
            raise ValueError(f"adapter does not support research datasets {unknown}; supported={tuple(supported)}")

    modes = {name: _research_mode(source, name) for name in requested}
    per_instrument = [name for name in requested if modes[name] == "per_instrument"]
    if per_instrument and not instruments:
        raise ValueError(f"datasets {per_instrument} require instruments (per-instrument mode)")
    per_board = [name for name in requested if modes[name] == "per_board"]
    if per_board and not board_codes:
        raise ValueError(f"datasets {per_board} require board_codes (per-board mode)")

    is_interrupted = interrupt or (lambda: False)
    started_at = clock()
    run_id = new_run_id(started_at)
    # 交易日历是控制查询（非研究数据集、不导出 ODS）：在 capture 外取一次，
    # 避免 raw sink 无批次可落，也避免同一日历被多个数据集重复消耗配额。
    trading_days: list[date] = []
    if any(modes[name] == "daily" for name in requested):
        _require_method(source, "list_trading_days")
        trading_days = list(source.list_trading_days(start, end))  # type: ignore[attr-defined]
    rows_by_dataset: dict[str, int] = {name: 0 for name in requested}
    checkpoints: dict[str, str] = {}
    ods_batches = 0
    days_done = 0
    rejected_total = 0
    coverage: dict[str, dict[str, Any]] = {}
    #: per_period 财务端点折叠统计（与 coverage 分开，避免污染快照数据集契约）。
    period_dedupe_coverage: dict[str, dict[str, Any]] = {}
    #: stk_limit 当期「名称含 ST 但 limit_pct=10」的计数（H4 m03258 第 1 条；仅用 ODS 内
    #: instrument 基线做名称交集，不反推 ST、不据此改档）。
    st_rows_by_day: list[tuple[date, list[dict[str, Any]]]] = []

    current: dict[str, str | None] = {"batch": None}

    def _raw(page: RawPage) -> None:
        batch_id = current["batch"]
        assert batch_id is not None
        storage.append_raw_page(batch_id, page, created_at=clock())

    def _reject(row: RejectedRow) -> None:
        batch_id = current["batch"]
        assert batch_id is not None
        storage.append_rejected(batch_id, row, created_at=clock())

    capture_factory = getattr(source, "capture", None)
    context = capture_factory(_raw, _reject) if callable(capture_factory) else nullcontext()

    status = "succeeded"
    halted: str | None = None
    blocked_dataset: str | None = None
    blocked_scope: str | None = None

    def _consistency_report(dataset: str) -> dict[str, Any] | None:
        reader = getattr(source, "research_source_consistency", None)
        if not callable(reader):
            return None
        report = reader().get(dataset)
        return dict(report) if report else None

    def _mark_consistency_blocked(dataset: str, scope: str) -> bool:
        """未知源保真冲突 → 记 blocked（H4 m03664）；返回是否命中。"""
        nonlocal status, halted, blocked_dataset, blocked_scope
        report = _consistency_report(dataset)
        if report and report.get("unknown_conflict_rows"):
            status, halted = "failed", "source_consistency"
            blocked_dataset, blocked_scope = dataset, scope
            return True
        return False

    def _fetch(dataset: str, **kwargs: Any) -> list[dict[str, Any]]:
        return list(
            source.fetch_research(dataset, **kwargs)  # type: ignore[attr-defined]
        )

    def _write(
        dataset: str,
        batch_id: str,
        rows: list[dict[str, Any]],
        rejected: int,
        *,
        as_of: datetime | None = None,
        **kwargs: Any,
    ) -> None:
        nonlocal ods_batches
        if ods_root is not None and rows:
            fetched = clock()
            ods.write_batch(
                ods_root,
                ods.OdsBatch(
                    batch_id=batch_id,
                    endpoint=dataset,
                    source=SourceRef(
                        source=adapter_name(source), as_of=as_of or fetched, fetched_at=fetched
                    ),
                    rows=tuple(ods.research_rows(rows, endpoint=dataset)),
                    rows_rejected=rejected,
                    partition_date_override=ods.partition_date_for(
                        dataset, rows, fallback=fetched.date()
                    ),
                ),
            )
            ods_batches += 1
        rows_by_dataset[dataset] += len(rows)

    try:
        with context:
            for dataset in requested:
                mode = modes[dataset]
                if mode == "snapshot":
                    batch_id = f"{run_id}-{dataset}"
                    current["batch"] = batch_id
                    storage.create_batch(batch_id, dataset, adapter_name(source), clock())
                    today = clock().date()
                    resume = storage.get_checkpoint(dataset, _SNAPSHOT_SCOPE)
                    if resume is not None and resume >= today:
                        storage.finish_batch(
                            batch_id,
                            finished_at=clock(),
                            status="succeeded",
                            row_count=0,
                            rejected_count=0,
                            note="already_synced_today",
                        )
                        checkpoints[dataset] = resume.isoformat()
                        continue
                    rejected_before = storage.count_rejected(batch_id)
                    try:
                        rows = _fetch(dataset)
                    except (QuotaExhaustedError, SourceAuthError, SchemaDriftError, SourceUnavailableError) as exc:
                        status, halted = BarsSyncService._classify_failure(exc)
                        _mark_consistency_blocked(dataset, "snapshot")
                        storage.finish_batch(
                            batch_id,
                            finished_at=clock(),
                            status=status,
                            row_count=0,
                            rejected_count=storage.count_rejected(batch_id),
                            note=halted,
                        )
                        break
                    _write(dataset, batch_id, rows, storage.count_rejected(batch_id) - rejected_before)
                    meta = getattr(source, "last_research_meta", {}).get(dataset)
                    if isinstance(meta, Mapping):
                        coverage[dataset] = dict(meta)
                    storage.set_checkpoint(dataset, _SNAPSHOT_SCOPE, today, run_id, clock())
                    checkpoints[dataset] = today.isoformat()
                    days_done += 1
                    storage.finish_batch(
                        batch_id,
                        finished_at=clock(),
                        status="succeeded",
                        row_count=rows_by_dataset[dataset],
                        rejected_count=storage.count_rejected(batch_id),
                    )
                    continue

                if mode == "per_period":
                    # L208 方案甲：按窗口内季末日逐期全市场拉取（VIP period 端点）。
                    # 不做 resume 收窄——收窄会永久错过新报告期，全窗口幂等重拉；
                    # set_checkpoint 只作观测（下次 resume 不参与窗口计算）。
                    #
                    # L210（C15 修复）：batch_id 必须含报告期。ods.write_batch 按
                    # dt=<partition_date>/<batch_id>.json 落盘，而 fina_indicator/income 的
                    # partition_date 取行内 report_end_date 最大值 → 若整段窗口共用一个
                    # batch_id，同一 batch_id 会散落在多个 dt= 目录，loader 的 C15 幂等键
                    # 唯一性校验直接拒绝落库（2026-12-13 生产 load exit 3）。
                    # 因此逐期 create/finish，语义与 per_board 的 board_code 维度一致。
                    dataset_failed = False
                    for period in _period_dates(start, end):
                        if is_interrupted():
                            status, halted, dataset_failed = "interrupted", "interrupt_signal", True
                            break
                        batch_id = f"{run_id}-{dataset}-{period:%Y%m%d}"
                        current["batch"] = batch_id
                        storage.create_batch(batch_id, dataset, adapter_name(source), clock())
                        rejected_before = storage.count_rejected(batch_id)
                        try:
                            rows = _fetch(dataset, trade_date=period)
                        except (QuotaExhaustedError, SourceAuthError, SchemaDriftError, SourceUnavailableError) as exc:
                            status, halted = BarsSyncService._classify_failure(exc)
                            _mark_consistency_blocked(dataset, period.isoformat())
                            storage.finish_batch(
                                batch_id,
                                finished_at=clock(),
                                status=status,
                                row_count=0,
                                rejected_count=storage.count_rejected(batch_id),
                                note=halted,
                            )
                            dataset_failed = True
                            break
                        rejected_total = storage.count_rejected(batch_id) - rejected_before
                        _write(
                            dataset,
                            batch_id,
                            rows,
                            rejected_total,
                            as_of=_period_as_of(rows) or clock(),
                        )
                        storage.finish_batch(
                            batch_id,
                            finished_at=clock(),
                            status="succeeded",
                            row_count=len(rows),
                            rejected_count=rejected_total,
                        )
                        # L211：per_period 财务端点的多版本披露折叠统计（审计可查，不静默丢弃）。
                        # 写入 research_coverage.json 的独立顶层 period_dedupe 块，不进 datasets——
                        # A2 loader 的 datasets.*.coverage/snapshot_date 契约只描述快照数据集。
                        meta = getattr(source, "last_research_meta", {}).get(dataset)
                        if isinstance(meta, Mapping) and meta.get("period_dedupe"):
                            entry = dict(period_dedupe_coverage.get(dataset) or {})
                            periods = dict(entry.get("period_dedupe_by_period") or {})
                            periods[period.isoformat()] = dict(meta["period_dedupe"])
                            entry["mode"] = meta.get("mode", "per_period")
                            entry["period_dedupe_by_period"] = periods
                            entry["period_dedupe"] = {
                                key: sum(int(item.get(key) or 0) for item in periods.values())
                                for key in (
                                    "input_rows",
                                    "output_rows",
                                    "dropped_rows",
                                    "versioned_keys",
                                    "conflicting_keys",
                                )
                            }
                            period_dedupe_coverage[dataset] = entry
                        days_done += 1
                        storage.set_checkpoint(dataset, _MARKET_SCOPE, period, run_id, clock())
                        checkpoints[dataset] = period.isoformat()
                    if dataset_failed:
                        break
                    continue

                if mode == "per_instrument":
                    dataset_failed = False
                    for instrument in instruments:
                        if is_interrupted():
                            status, halted, dataset_failed = "interrupted", "interrupt_signal", True
                            break
                        batch_id = f"{run_id}-{dataset}-{_slug(instrument)}"
                        current["batch"] = batch_id
                        storage.create_batch(batch_id, dataset, adapter_name(source), clock())
                        resume = storage.get_checkpoint(dataset, instrument)
                        if resume is not None and resume >= end:
                            storage.finish_batch(
                                batch_id,
                                finished_at=clock(),
                                status="succeeded",
                                row_count=0,
                                rejected_count=0,
                                note="already_synced_range",
                            )
                            checkpoints[f"{dataset}:{instrument}"] = resume.isoformat()
                            continue
                        window_start = start if resume is None else max(start, resume + timedelta(days=1))
                        rejected_before = storage.count_rejected(batch_id)
                        try:
                            rows = _fetch(
                                dataset, instrument_id=instrument, start=window_start, end=end
                            )
                        except (QuotaExhaustedError, SourceAuthError, SchemaDriftError, SourceUnavailableError) as exc:
                            status, halted = BarsSyncService._classify_failure(exc)
                            _mark_consistency_blocked(dataset, instrument)
                            storage.finish_batch(
                                batch_id,
                                finished_at=clock(),
                                status=status,
                                row_count=0,
                                rejected_count=storage.count_rejected(batch_id),
                                note=halted,
                            )
                            dataset_failed = True
                            break
                        _write(dataset, batch_id, rows, storage.count_rejected(batch_id) - rejected_before)
                        storage.set_checkpoint(dataset, instrument, end, run_id, clock())
                        checkpoints[f"{dataset}:{instrument}"] = end.isoformat()
                        days_done += 1
                        storage.finish_batch(
                            batch_id,
                            finished_at=clock(),
                            status="succeeded",
                            row_count=rows_by_dataset[dataset],
                            rejected_count=storage.count_rejected(batch_id),
                        )
                    if dataset_failed:
                        break
                    continue

                if mode == "per_board":
                    # dc_member：按板块代码迭代（板块代码需 .DC 后缀）
                    dataset_failed = False
                    for board_code in board_codes:
                        if is_interrupted():
                            status, halted, dataset_failed = "interrupted", "interrupt_signal", True
                            break
                        batch_id = f"{run_id}-{dataset}-{_slug(board_code)}"
                        current["batch"] = batch_id
                        storage.create_batch(batch_id, dataset, adapter_name(source), clock())
                        resume = storage.get_checkpoint(dataset, board_code)
                        if resume is not None and resume >= end:
                            storage.finish_batch(
                                batch_id,
                                finished_at=clock(),
                                status="succeeded",
                                row_count=0,
                                rejected_count=0,
                                note="already_synced_range",
                            )
                            checkpoints[f"{dataset}:{board_code}"] = resume.isoformat()
                            continue
                        window_start = start if resume is None else max(start, resume + timedelta(days=1))
                        rejected_before = storage.count_rejected(batch_id)
                        try:
                            rows = _fetch(dataset, board_codes=(board_code,), trade_date=window_start)
                        except (QuotaExhaustedError, SourceAuthError, SchemaDriftError, SourceUnavailableError) as exc:
                            status, halted = BarsSyncService._classify_failure(exc)
                            _mark_consistency_blocked(dataset, board_code)
                            storage.finish_batch(
                                batch_id,
                                finished_at=clock(),
                                status=status,
                                row_count=0,
                                rejected_count=storage.count_rejected(batch_id),
                                note=halted,
                            )
                            dataset_failed = True
                            break
                        _write(dataset, batch_id, rows, storage.count_rejected(batch_id) - rejected_before)
                        storage.finish_batch(
                            batch_id,
                            finished_at=clock(),
                            status="succeeded",
                            row_count=len(rows),
                            rejected_count=storage.count_rejected(batch_id) - rejected_before,
                        )
                        checkpoints[f"{dataset}:{board_code}"] = window_start.isoformat()
                    if dataset_failed:
                        break
                    continue

                # daily 模式
                batch_id = f"{run_id}-{dataset}"
                current["batch"] = batch_id
                storage.create_batch(batch_id, dataset, adapter_name(source), clock())
                resume = storage.get_checkpoint(dataset, _MARKET_SCOPE)
                window = [day for day in trading_days if resume is None or day > resume]
                dataset_failed = False
                for day in window:
                    if is_interrupted():
                        status, halted, dataset_failed = "interrupted", "interrupt_signal", True
                        break
                    rejected_before = storage.count_rejected(batch_id)
                    try:
                        rows = _fetch(dataset, trade_date=day, index_codes=tuple(index_codes))
                    except (QuotaExhaustedError, SourceAuthError, SchemaDriftError, SourceUnavailableError) as exc:
                        status, halted = BarsSyncService._classify_failure(exc)
                        # H4 m03664/m03861：未知源保真冲突 → 该日零 ODS 写入、退出非 0。
                        _mark_consistency_blocked(dataset, day.isoformat())
                        dataset_failed = True
                        break
                    day_rejected = storage.count_rejected(batch_id) - rejected_before
                    if dataset == "stk_limit":
                        st_rows_by_day.append((day, rows))
                    if ods_root is not None and rows:
                        fetched = clock()
                        ods.write_batch(
                            ods_root,
                            ods.OdsBatch(
                                batch_id=f"{batch_id}-{day:%Y%m%d}",
                                endpoint=dataset,
                                source=SourceRef(
                                    source=adapter_name(source),
                                    as_of=_research_as_of(dataset, day),
                                    fetched_at=fetched,
                                ),
                                rows=tuple(ods.research_rows(rows, endpoint=dataset)),
                                rows_rejected=day_rejected,
                                # L220：显式按业务日期分区（现有日频=行内 trade_date 最小值=day，等价；
                                # fund_nav 行内无 trade_date，不传会落到 market_now() 运行日）。
                                partition_date_override=ods.partition_date_for(
                                    dataset, rows, fallback=day
                                ),
                            ),
                        )
                        ods_batches += 1
                    rows_by_dataset[dataset] += len(rows)
                    days_done += 1
                    storage.set_checkpoint(dataset, _MARKET_SCOPE, day, run_id, clock())
                    checkpoints[dataset] = day.isoformat()
                storage.finish_batch(
                    batch_id,
                    finished_at=clock(),
                    status=status if dataset_failed else "succeeded",
                    row_count=rows_by_dataset[dataset],
                    rejected_count=storage.count_rejected(batch_id),
                    note=halted if dataset_failed else None,
                )
                if dataset_failed:
                    break
    except BaseException:
        failed_batch = current["batch"]
        if failed_batch is not None:
            storage.finish_batch(
                failed_batch,
                finished_at=clock(),
                status="failed",
                row_count=0,
                rejected_count=storage.count_rejected(failed_batch),
                note="unexpected_error",
            )
        raise

    for name in requested:
        rejected_total += storage.count_rejected(f"{run_id}-{name}")

    if blocked_dataset is not None and manifest_root is not None:
        report = _consistency_report(blocked_dataset) or {}
        samples = report.get("unknown_samples") or []
        source_channel, auth, host = _source_channel_meta(source)
        # H4 m03664：blocked 事件是研究题录侧事件；manifest 的 channel 枚举只描述
        # 主数据导入渠道，这里固定用主数据导入渠道常量（真实来源通道仍记 source_channel）。
        event_id = f"research-blocked-{blocked_dataset}-{blocked_scope}"
        if any(item.get("event_id") == event_id for item in manifest.read_events(Path(manifest_root))):
            # H4 m03861：同批重跑幂等——不重复追加 blocked 事件。
            pass
        else:
            event = manifest.ManifestEvent(
                event_id=event_id,
            event_type=manifest.EVENT_TYPE_RESEARCH_SYNC_BLOCKED,
            channel=manifest.CHANNEL_TUSHARE,
            status="blocked",
                started_at=started_at,
                finished_at=clock(),
                operator=operator
                or os.environ.get("DATA_IMPORT_OPERATOR")
                or "ingest-research-sync",
                rows=0,
                conflicts=tuple(
                    f"{item.get('instrument_id') or 'UNMAPPED'} exchange={item.get('exchange')}"
                    f" flags={','.join(item.get('flags') or ())}"
                    for item in samples[:5]
                ),
                reason="source_consistency_conflict",
                note=(
                    f"dataset={blocked_dataset} scope={blocked_scope}"
                    f" unknown_conflict_rows={report.get('unknown_conflict_rows')}"
                ),
                source_url=host,
                source_channel=source_channel,
                authorization_status=auth,
                run_id=run_id,
            )
            manifest.append_event(Path(manifest_root), event)

    if ods_root is not None:
        root = Path(ods_root)
        source_channel, auth, host = _source_channel_meta(source)
        _write_research_coverage(
            root,
            run_id,
            coverage,
            clock(),
            source_channel=source_channel,
            authorization_status=auth,
            endpoint_host=host,
            period_dedupe=period_dedupe_coverage,
        )
        quality = _research_source_quality(
            root,
            requested=requested,
            st_rows_by_day=st_rows_by_day,
            instrument_names=_load_instrument_names(root),
            source=source,
        )
        consistency = None
        consistency_source = getattr(source, "research_source_consistency", None)
        if callable(consistency_source):
            consistency = consistency_source()
        if quality or consistency:
            _write_research_source_quality(
                root, run_id, quality, source_channel, auth, clock(), consistency=consistency
            )
        _append_research_sources(
            root,
            {
                "run_id": run_id,
                "generated_at": clock().isoformat(),
                "source_channel": source_channel,
                "authorization_status": auth,
                "endpoint_host": host,
                "datasets": list(requested),
                "rows_by_dataset": dict(rows_by_dataset),
            },
        )

    return ResearchSyncResult(
        run_id=run_id,
        datasets=requested,
        status=status,
        halted_reason=halted,
        days_done=days_done,
        rows_by_dataset=rows_by_dataset,
        ods_batches=ods_batches,
        rejected_rows=rejected_total,
        calls_used=guard.run_calls if guard is not None else 0,
        started_at=started_at,
        finished_at=clock(),
        checkpoints=checkpoints,
        current_snapshot_only=tuple(
            name for name, meta in coverage.items() if meta.get("coverage") == "current_snapshot_only"
        ),
    )


def _read_previous_period_dedupe(target: Path) -> dict[str, dict[str, Any]]:
    """读上一次 research_coverage.json 的顶层 period_dedupe（不存在/损坏则空）。

    每步 sync 都是独立进程，本函数保证后跑的步骤不会抹掉先跑的折叠审计。
    """
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    previous = payload.get("period_dedupe") if isinstance(payload, dict) else None
    if not isinstance(previous, dict):
        return {}
    return {str(name): dict(meta) for name, meta in previous.items() if isinstance(meta, dict)}

def _write_research_coverage(
    root: Path,
    run_id: str,
    coverage: Mapping[str, Mapping[str, Any]],
    now: datetime,
    *,
    source_channel: str | None = None,
    authorization_status: str | None = None,
    endpoint_host: str | None = None,
    period_dedupe: Mapping[str, Mapping[str, Any]] | None = None,
) -> Path:
    """写 ``<ods_root>/_meta/research_coverage.json``（快照覆盖率审计，H4 m02718）。

    该目录位于 endpoint 目录之外，A2 loader 按 ``<root>/<endpoint>/dt=*`` 读取时不会
    把它当批次文件；下游可用它判断 ``index_member_all`` 是否只是当前快照（回测排除）。
    """
    directory = root / "_meta"
    directory.mkdir(parents=True, exist_ok=True)
    datasets: dict[str, dict[str, Any]] = {}
    for name, meta in coverage.items():
        enriched = dict(meta)
        if enriched.get("mode") == "snapshot":
            # H4 m02923：index_classify 等快照数据集必须把「首快照日期」写进 coverage，
            # 下游据此判断历史分类/成分可回溯的最早时点（首快照之前不可回补）。
            enriched["first_snapshot_date"] = _first_snapshot_partition(
                root, name, fallback=enriched.get("snapshot_date")
            )
        datasets[name] = enriched
    payload: dict[str, Any] = {
        "run_id": run_id,
        "generated_at": now.isoformat(),
        "source_channel": source_channel,
        "authorization_status": authorization_status,
        "endpoint_host": endpoint_host,
        "datasets": datasets,
    }
    # L211：per_period 财务端点多版本披露折叠审计（取最新披露口径）。与 datasets
    # 分开存放——A2 loader 的 datasets.*.coverage/snapshot_date 契约只覆盖快照数据集。
    # production-sync.sh 每步是独立进程，后跑的快照步骤不得抹掉先跑的折叠审计。
    previous_dedupe = _read_previous_period_dedupe(directory / "research_coverage.json")
    if period_dedupe or previous_dedupe:
        merged_dedupe = dict(previous_dedupe)
        merged_dedupe.update({name: dict(meta) for name, meta in (period_dedupe or {}).items()})
        payload["period_dedupe"] = merged_dedupe
    target = directory / "research_coverage.json"
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(target)
    return target


def _source_channel_meta(source: object) -> tuple[str | None, str | None, str | None]:
    """判定数据来源通道/授权状态（H4 m03258）。

    适配器声明 ``source_channel``；业务层只读声明，不解析端点、不出现源域名。
    """
    declared = getattr(source, "source_channel", None)
    endpoint = getattr(source, "source_endpoint", None)
    host = None
    if endpoint and endpoint != "replay":
        host = urlsplit(str(endpoint)).hostname or None
    if isinstance(declared, tuple) and len(declared) == 2:
        return str(declared[0]), str(declared[1]), host
    return None, None, host


def _load_instrument_names(root: Path) -> dict[str, str] | None:
    """从已落 ODS 的 instrument 批次取 ``instrument_id→name``（ST 计数基线）。

    只读取批次，不产生配额；找不到基准则返回 None（计数标注为不可用，不猜）。
    """
    candidates = [
        root / "internal" / "instrument",
        root / "display" / "instrument",
        root / "instrument",
        root.parent / "display" / "instrument",
        root.parent / "internal" / "instrument",
        root.parent / "instrument",
    ]
    for directory in candidates:
        if not directory.is_dir():
            continue
        partitions = sorted(p for p in directory.iterdir() if p.is_dir() and p.name.startswith("dt="))
        if not partitions:
            continue
        files = sorted(partitions[-1].glob("*.json"))
        if not files:
            continue
        try:
            payload = json.loads(files[-1].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        names: dict[str, str] = {}
        for row in payload.get("rows", ()):
            instrument_id = row.get("instrument_id")
            name = row.get("name")
            if isinstance(instrument_id, str) and isinstance(name, str):
                names[instrument_id] = name
        return names or None
    return None


def _count_limit_pct_unresolved(rows: Sequence[Mapping[str, Any]]) -> int:
    """当日「有前收/上下限但候选档重算无唯一命中」的行数（H4 m03419 每日对账 warn 计数）。"""
    count = 0
    for row in rows:
        if row.get("limit_pct"):
            continue
        if (
            row.get("previous_close") not in (None, "")
            and row.get("up_limit") not in (None, "")
            and row.get("down_limit") not in (None, "")
        ):
            count += 1
    return count


def _count_st_named_pct10(rows: Sequence[Mapping[str, Any]], names: Mapping[str, str] | None) -> int:
    """统计「名称含 ST 且 limit_pct==10」的行数；基线缺失时返回 0 并在 coverage 标 note。"""
    if names is None:
        return 0
    st_ids = {instrument_id for instrument_id, name in names.items() if "ST" in name.upper()}
    return sum(
        1
        for row in rows
        if row.get("instrument_id") in st_ids and str(row.get("limit_pct")) == "10"
    )


def _append_research_sources(root: Path, record: Mapping[str, Any]) -> Path:
    """append-only 研究取数审计流 ``<root>/_meta/research_sources.jsonl``（一行一次运行）。"""
    directory = root / "_meta"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "research_sources.jsonl"
    line = json.dumps(record, ensure_ascii=False, sort_keys=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return target


def _research_source_quality(
    root: Path,
    *,
    requested: Sequence[str],
    st_rows_by_day: Sequence[tuple[date, list[dict[str, Any]]]],
    instrument_names: Mapping[str, str] | None,
    source: object,
) -> dict[str, dict[str, Any]]:
    """研究数据源事实标注（H4 m03258/m03352；与 coverage 分开存放，避免改 A2 契约）。

    - ``stk_limit``：主板 ST 自 2026-07-06 起为 10%，5% 档适用 S 股与历史 ST；
      记 ``st_pct_rule_version`` 与「名称含 ST 且 limit_pct=10」的当日计数（warn 级事实，
      不是 blocker，不改源值、不反推 ST）。
    """
    quality: dict[str, dict[str, Any]] = {}
    if "stk_limit" in requested:
        per_day: dict[str, int] = {}
        for day, day_rows in st_rows_by_day:
            per_day[day.isoformat()] = _count_st_named_pct10(day_rows, instrument_names)
        entry: dict[str, Any] = {
            "st_pct_rule_version": "2026-07-06",
            "st_named_but_pct10_days": per_day,
            "st_named_but_pct10": sum(per_day.values()),
        }
        declared = getattr(source, "research_rule_metadata", None)
        if callable(declared):
            entry.update({str(k): str(v) for k, v in declared().items()})
        unresolved: dict[str, int] = {}
        for day, day_rows in st_rows_by_day:
            unresolved[day.isoformat()] = _count_limit_pct_unresolved(day_rows)
        entry["limit_pct_unresolved_days"] = unresolved
        entry["limit_pct_unresolved"] = sum(unresolved.values())
        entry["limit_pct_reconcile_note"] = (
            "每日按交易所+报价单位重算 up/down；与交易所原值不等则 limit_pct=null，"
            "不接受多命中挑一个"
        )
        if instrument_names is None:
            entry["st_named_but_pct10_note"] = (
                "instrument baseline unavailable; run sync-instruments first for name intersection"
            )
        quality["stk_limit"] = entry
    return quality


def _write_research_source_quality(
    root: Path,
    run_id: str,
    quality: Mapping[str, Mapping[str, Any]],
    source_channel: str | None,
    authorization_status: str | None,
    now: datetime,
    *,
    consistency: Mapping[str, Mapping[str, Any]] | None = None,
) -> Path:
    """写 ``<ods_root>/_meta/research_source_quality.json``（源事实标注，A2 可选消费）。

    ``consistency``（H4 m03540）：mirror 的源代码字段后缀 vs exchange/code 段一致性统计，
    不一致行 warn 计数（不阻断入库，但影响 instrument_id 的行单独计数）。
    """
    directory = root / "_meta"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "research_source_quality.json"
    payload: dict[str, Any] = {
        "run_id": run_id,
        "generated_at": now.isoformat(),
        "source_channel": source_channel,
        "authorization_status": authorization_status,
        "datasets": {name: dict(meta) for name, meta in quality.items()},
    }
    if consistency:
        payload["source_consistency"] = {
            name: dict(meta) for name, meta in consistency.items()
        }
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(target)
    return target


def _first_snapshot_partition(root: Path, dataset: str, *, fallback: object = None) -> str | None:
    """扫描 ``<root>/<dataset>/dt=*`` 得到该快照数据集的首个快照分区日期。"""
    dates: list[str] = []
    directory = root / dataset
    if directory.is_dir():
        for entry in directory.iterdir():
            if not entry.is_dir() or not entry.name.startswith("dt="):
                continue
            value = entry.name[3:]
            try:
                date.fromisoformat(value)
            except ValueError:
                continue
            dates.append(value)
    if dates:
        return min(dates)
    return str(fallback) if fallback else None


def _slug(instrument_id: str) -> str:
    return instrument_id.replace(":", "-")


def _close_as_of(day: date) -> datetime:
    from .models import market_close_at

    return market_close_at(day)


def _research_as_of(dataset: str, day: date) -> datetime:
    """研究批次信封 as_of：所有日频数据集统一取交易日 15:00 收盘。

    ``as_of`` 是数据代表的**市场时点**（models.py:126），不是抓取时间（C04 禁止
    与 ``fetched_at`` 混用/倒挂，loader.py:757）。hk_hold 虽然是 T+1 披露（T+1 上午
    才可取到 T 收盘持仓快照），但持仓快照本身对应的市场时点仍是 T 15:00
    收盘——T+1 才可取是**抓取侧约束**，不是 as_of 时点定义。若把 as_of 写成 T+1
    15:00，则日中运行（fetched_at=T+1 10:00）会早于 as_of=T+1 15:00，触发 C04。

    财报/行业快照无 trade_date，不在此函数内（时点由行内公告日/快照日承担）。
    """
    return _close_as_of(day)


def adapter_name(source: object) -> str:
    """取适配器逻辑名用于批次记录；不依赖具体实现。"""
    name = getattr(source, "source_name", None)
    if isinstance(name, str) and name:
        return name
    return type(source).__module__.rsplit(".", 2)[-2] if "." in type(source).__module__ else type(source).__name__


__all__ = [
    "BarsSyncService",
    "MasterSyncResult",
    "SyncRequest",
    "SyncResult",
    "chunk_count",
    "estimate_calls",
    "estimate_market_plan",
    "estimate_plan",
    "estimate_research_plan",
    "iter_chunks",
    "new_run_id",
    "sync_fundamentals",
    "sync_instrument_master",
    "sync_research",
    "RawPage",
    "RejectedRow",
]
