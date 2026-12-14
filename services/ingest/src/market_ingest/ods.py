"""ODS canonical 批次文件写出（A1 → A2 交换格式 v1）。

布局与信封以 ``warehouse/README.md §2`` / ``warehouse/ods/loader.py`` 为准：

    <ODS_ROOT>/<endpoint>/dt=<batch 内最早 trade_date>/<batch_id>.json

约束（loader 整批拒绝，不猜测补齐）：
- 信封字段：``batch_id/endpoint/schema/source/rows_total/rows_rejected/rows``；
- ``schema`` 必须与 endpoint 匹配（bar.v1 / adj_factor.v1 / instrument.v1）；
- 价格/金额一律十进制字符串（禁 JSON float），``volume`` 为整数（股），``amount`` 元；
- ``rows_total == len(rows) + rows_rejected``；
- 行内不得出现数据源字段名（C01）——本模块只吃 canonical 记录，天然满足。

本模块不读数据库、不调用数据源：输入是 canonical 记录，输出是文件；便于单测与重放。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Sequence

from .models import (
    AdjFactorRecord,
    BarRecord,
    FundamentalRecord,
    InstrumentRecord,
    SourceRef,
    SuspensionRecord,
    market_now,
)

#: 研究数据集 endpoint（KD-AIP0-INF-05，A2 建研 DWD/DWS 的 ODS 输入）。
#: 日频研究接口（必须有 trade_date）；其余为时点/财务快照。
_DAILY_RESEARCH_ENDPOINTS: frozenset[str] = frozenset(
    {
        "top_list",
        "top_inst",
        "moneyflow",
        "margin",
        "hk_hold",
        "daily_basic",
        "index_daily",
        "stk_limit",
        # L216：东财板块行情（日频，行内有 trade_date；主键 board_code + trade_date）。
        "dc_index",
        # L218：融资融券明细（个股 × 交易日，行内有 trade_date）。
        "margin_detail",
        # L220：期货结算参数（合约 × 交易日，行内有 trade_date）。
        "fut_settle",
    }
)

#: 报告期（季频）研究接口：按行内 report_end_date 分区、按 (instrument_id, report_end_date) 排序。
#: L210 起 fina_indicator 与 income 同属此类（两者都来自源侧 *_vip period 端点）。
_PERIOD_RESEARCH_ENDPOINTS: frozenset[str] = frozenset({"fina_indicator", "income"})

RESEARCH_ENDPOINTS: tuple[str, ...] = (
    "top_list",
    "top_inst",
    "moneyflow",
    "margin",
    "hk_hold",
    "daily_basic",
    "index_daily",
    "stk_limit",
    "fina_indicator",
    # L210：L208 只在适配层与 production-sync 加了 income（源侧 VIP period 端点），
    # 漏了本白名单 → 生产 sync-research 报 unsupported research endpoint: 'income'。
    "income",
    "index_classify",
    "index_member_all",
    # L216：东财板块行情。适配层 _DATASET_MODES 早已有 dc_index="daily"，但本白名单
    # （与 L210 的 income 同一个坑）漏了 → 生产 sync-research 报
    # unsupported research endpoint: 'dc_index'。三处白名单必须同步：
    # 本文件 RESEARCH_ENDPOINTS + warehouse/ods/loader.py + config/ingest.yaml。
    "dc_index",
    # L218：三数据集补齐（适配层端点在研究域里早已存在，但写出/落库/配置白名单没接）。
    # pledge_stat / stk_holdernumber 无 trade_date（按 end_date 取切面，行内带
    # announced_at），不能进 _DAILY_RESEARCH_ENDPOINTS。
    "pledge_stat",
    "stk_holdernumber",
    "margin_detail",
    # L220：公募基金净值（无 trade_date，按 nav_date 映射为 announced_at）与期货结算参数。
    "fund_nav",
    "fut_settle",
)

#: endpoint -> schema（与 A2 loader 的 ENDPOINT_SCHEMAS 保持一致）。
ENDPOINT_SCHEMAS: dict[str, str] = {
    "bar": "bar.v1",
    "adj_factor": "adj_factor.v1",
    "instrument": "instrument.v1",
    "fundamental": "fundamental.v1",
    **{name: f"{name}.v1" for name in RESEARCH_ENDPOINTS},
}


class OdsFormatError(ValueError):
    """批次内容不满足交换格式 v1（本地侧提前失败，避免写坏文件）。"""


def _decimal_text(value: Decimal) -> str:
    """Decimal → 十进制字符串（禁止科学计数法，避免下游解析歧义）。"""
    return format(value, "f")


#: 北交所连续竞价起点：此前 BSE 代码的成交属 NEEQ/精选层，不得当北交所连续竞价数据
#: （H4 m03705 ②）。
BSE_CONTINUOUS_AUCTION_START = date(2021, 11, 15)
MARKET_SEGMENT_NEEQ_SELECT = "neeq_select"


def market_segment_for(instrument_id: str, trade_date: date) -> str | None:
    """BSE 代码在连续竞价开始前打 ``neeq_select`` 段标记；其余返回 None（不写字段）。"""
    if instrument_id.startswith("BSE:") and trade_date < BSE_CONTINUOUS_AUCTION_START:
        return MARKET_SEGMENT_NEEQ_SELECT
    return None


def bar_rows(
    bars: Sequence[BarRecord],
    suspension_rows: Sequence[SuspensionRecord] = (),
) -> list[dict[str, Any]]:
    """canonical bar + 停牌证据行 → ``bar.v1`` 行（股/元/十进制字符串）。"""
    rows: list[dict[str, Any]] = []
    for bar in bars:
        row: dict[str, Any] = {
            "instrument_id": bar.instrument_id,
            "trade_date": bar.trade_date.isoformat(),
            "open": _decimal_text(bar.open),
            "high": _decimal_text(bar.high),
            "low": _decimal_text(bar.low),
            "close": _decimal_text(bar.close),
            "volume": str(bar.volume),
            "amount": _decimal_text(bar.amount),
        }
        if bar.prev_close is not None:
            row["prev_close"] = _decimal_text(bar.prev_close)
        segment = market_segment_for(bar.instrument_id, bar.trade_date)
        if segment is not None:
            row["market_segment"] = segment
        rows.append(row)
    for suspended in suspension_rows:
        rows.append(
            {
                "instrument_id": suspended.instrument_id,
                "trade_date": suspended.trade_date.isoformat(),
                "suspended": True,
            }
        )
    rows.sort(key=lambda row: (row["trade_date"], row["instrument_id"]))
    return rows


def adj_factor_rows(records: Sequence[AdjFactorRecord]) -> list[dict[str, Any]]:
    """canonical 复权因子 → ``adj_factor.v1`` 行。"""
    rows = [
        {
            "instrument_id": record.instrument_id,
            "trade_date": record.trade_date.isoformat(),
            "factor": _decimal_text(record.factor),
        }
        for record in records
    ]
    rows.sort(key=lambda row: (row["trade_date"], row["instrument_id"]))
    return rows


#: display root 的 instrument.v1 行**恰好**这 7 个字段（H4 m01335 §2）：
#: ``code`` 由 instrument_id 派生不重复存，``lot_size`` 只进 internal root。
DISPLAY_INSTRUMENT_FIELDS: tuple[str, ...] = (
    "instrument_id",
    "name",
    "exchange",
    "board",
    "security_type",
    "list_status",
    "listed_at",
)


def instrument_rows(
    records: Sequence[InstrumentRecord], *, for_display: bool = False
) -> list[dict[str, Any]]:
    """canonical 主数据 → ``instrument.v1`` 行（L17：一次 stock_basic 全量在册）。

    ``for_display=True`` 时只产 display 白名单的 7 字段（H4 m01335 §2）；
    默认产 internal 形状（9 字段，含 ``code``/``lot_size``）。
    """
    rows: list[dict[str, Any]] = []
    for record in records:
        if for_display:
            row: dict[str, Any] = {
                "instrument_id": record.instrument_id,
                "name": record.name,
                "exchange": record.exchange.value,
                "board": record.board.value,
                "security_type": record.security_type.value,
                "list_status": record.list_status.value,
                "listed_at": record.listed_at.isoformat() if record.listed_at is not None else None,
            }
        else:
            row = {
                "instrument_id": record.instrument_id,
                "exchange": record.exchange.value,
                "code": record.code,
                "name": record.name,
                "board": record.board.value,
                "security_type": record.security_type.value,
                "list_status": record.list_status.value,
                "lot_size": record.lot_size,
            }
            if record.listed_at is not None:
                row["listed_at"] = record.listed_at.isoformat()
        rows.append(row)
    rows.sort(key=lambda row: str(row["instrument_id"]))
    return rows


def validate_display_instrument_rows(rows: Sequence[Mapping[str, Any]]) -> None:
    """display root 硬校验：出现白名单外字段即整批失败（H4 m01335 §2）。"""
    allowed = set(DISPLAY_INSTRUMENT_FIELDS)
    for index, row in enumerate(rows):
        keys = set(row)
        if keys != allowed:
            extra = sorted(keys - allowed)
            missing = sorted(allowed - keys)
            raise OdsFormatError(
                f"display instrument row {index} field mismatch (H4 m01335): "
                f"extra={extra} missing={missing}"
            )


def fundamental_rows(records: Sequence[FundamentalRecord]) -> list[dict[str, Any]]:
    """canonical 财务摘要 → ``fundamental.v1`` 行（金额=元、比率=百分数、可为负）。"""
    rows: list[dict[str, Any]] = []
    for record in records:
        row: dict[str, Any] = {
            "instrument_id": record.instrument_id,
            "report_period": record.report_period,
            "report_end_date": record.report_end_date.isoformat(),
            "announced_at": record.announced_at.isoformat(),
            "statement_basis": record.statement_basis,
            "currency": record.currency,
            "revenue": _decimal_text(record.revenue),
            "net_profit": _decimal_text(record.net_profit),
        }
        for key, value in (
            ("revenue_yoy_pct", record.revenue_yoy_pct),
            ("net_profit_yoy_pct", record.net_profit_yoy_pct),
            ("eps", record.eps),
            ("roe_pct", record.roe_pct),
            ("gross_margin_pct", record.gross_margin_pct),
        ):
            if value is not None:
                row[key] = _decimal_text(value)
        rows.append(row)
    rows.sort(key=lambda row: (str(row["report_end_date"]), str(row["instrument_id"])))
    return rows


def partition_date_for(endpoint: str, rows: Sequence[Mapping[str, Any]], fallback: date) -> date:
    """研究批次的分区日：财务按报告期，快照按拉取日，其余按行内交易日/回退调用日。"""
    if endpoint in _PERIOD_RESEARCH_ENDPOINTS:
        values = [str(row.get("report_end_date")) for row in rows if row.get("report_end_date")]
        if values:
            return max(date.fromisoformat(value) for value in values)
        return fallback
    snapshot_dates = [
        str(row.get("snapshot_date")) for row in rows if row.get("snapshot_date")
    ]
    if snapshot_dates:  # H4 m02718：快照 append-only，主键含 snapshot_date（拉取日）
        return max(date.fromisoformat(value) for value in snapshot_dates)
    dates = [str(row.get("trade_date")) for row in rows if row.get("trade_date")]
    if dates:
        return min(date.fromisoformat(value) for value in dates)
    return fallback


def research_rows(rows: Sequence[Mapping[str, Any]], *, endpoint: str) -> list[dict[str, Any]]:
    """研究数据集行 → ODS 行（canonical：金额元/量股/比率百分数，均为字符串）。

    行形状由适配层的 ``research.py`` 保证（字段映射与单位换算集中在适配层）；
    本函数只做 endpoint 校验、主键存在性校验与确定性排序。日频接口必须有
    ``trade_date``；时点/财务接口按各自主键校验（禁止把无日期行伪装成日频）。
    """
    if endpoint not in RESEARCH_ENDPOINTS:
        raise OdsFormatError(f"unsupported research endpoint: {endpoint!r}")
    required: tuple[str, ...]
    if endpoint in _DAILY_RESEARCH_ENDPOINTS:
        required = ("trade_date",)
    elif endpoint in _PERIOD_RESEARCH_ENDPOINTS:
        required = ("instrument_id", "report_end_date", "report_period")
    elif endpoint == "index_classify":
        required = ("index_code", "snapshot_date")
    elif endpoint == "index_member_all":
        required = ("instrument_id", "snapshot_date")
    elif endpoint in ("pledge_stat", "stk_holdernumber"):
        # L218：时点研究数据集（行内无 trade_date；announced_at 由适配层保证非空）。
        required = ("instrument_id", "announced_at")
    elif endpoint == "fund_nav":
        # L220：基金净值无 trade_date；announced_at 存净值日 nav_date（业务净值日）。
        required = ("fund_code", "announced_at")
    else:
        required = ("instrument_id",)
    out: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        missing = [name for name in required if not row.get(name)]
        if missing:
            raise OdsFormatError(f"{endpoint} row {index} is missing {', '.join(missing)}")
        normalized = dict(row)
        if endpoint == "index_member_all" and normalized.get("out_date") in (None, ""):
            # 当前成分（is_new=Y）没有退出日：省略该键而不是写 null，
            # 下游质量规则（RES-08）要求「Y 行不得带 out_date」（H4 m02718/m02923）。
            normalized.pop("out_date", None)
        out.append(normalized)
    if endpoint in _DAILY_RESEARCH_ENDPOINTS:
        out.sort(
            key=lambda row: (
                str(row["trade_date"]),
                str(
                    row.get("instrument_id")
                    or row.get("exchange")
                    or row.get("futures_code")
                    or row.get("board_code")
                    or ""
                ),
            )
        )
    elif endpoint == "fund_nav":
        out.sort(key=lambda row: (str(row["announced_at"]), str(row["fund_code"])))
    elif endpoint in _PERIOD_RESEARCH_ENDPOINTS:
        out.sort(key=lambda row: (str(row["instrument_id"]), str(row["report_end_date"])))
    elif endpoint == "index_classify":
        out.sort(
            key=lambda row: (
                str(row["snapshot_date"]),
                str(row["index_code"]),
            )
        )
    elif endpoint in ("pledge_stat", "stk_holdernumber"):
        out.sort(
            key=lambda row: (
                str(row["announced_at"]),
                str(row["instrument_id"]),
                str(row.get("report_end_date") or ""),
            )
        )
    else:
        out.sort(
            key=lambda row: (
                str(row["snapshot_date"]),
                str(row["instrument_id"]),
                str(row.get("l3_code") or ""),
            )
        )
    return out


@dataclass(frozen=True, slots=True)
class OdsBatch:
    """一个待写出的 canonical 批次。"""

    batch_id: str
    endpoint: str
    source: SourceRef
    rows: tuple[Mapping[str, Any], ...]
    rows_rejected: int = 0
    #: 非行情批次（instrument/fundamental）用显式分区日；缺省沿用「批次内最早 trade_date」。
    partition_date_override: date | None = None

    def __post_init__(self) -> None:
        if not self.batch_id.strip():
            raise OdsFormatError("batch_id must be non-empty")
        if self.endpoint not in ENDPOINT_SCHEMAS:
            raise OdsFormatError(f"unsupported endpoint: {self.endpoint!r}")
        if self.rows_rejected < 0:
            raise OdsFormatError("rows_rejected must be >= 0")

    @property
    def schema(self) -> str:
        return ENDPOINT_SCHEMAS[self.endpoint]

    @property
    def rows_total(self) -> int:
        return len(self.rows) + self.rows_rejected

    @property
    def partition_date(self) -> date:
        if self.partition_date_override is not None:
            return self.partition_date_override
        dates = [date.fromisoformat(str(row["trade_date"])) for row in self.rows if "trade_date" in row]
        return min(dates) if dates else market_now().date()


def write_batch(root: str | Path, batch: OdsBatch) -> Path:
    """按 v1 布局写出批次文件并返回路径（同 batch_id 重写覆盖，幂等）。"""
    root = Path(root)
    target = root / batch.endpoint / f"dt={batch.partition_date.isoformat()}" / f"{batch.batch_id}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "batch_id": batch.batch_id,
        "endpoint": batch.endpoint,
        "schema": batch.schema,
        "source": {
            "source": batch.source.source,
            "as_of": batch.source.as_of.isoformat(),
            "fetched_at": batch.source.fetched_at.isoformat(),
        },
        "rows_total": batch.rows_total,
        "rows_rejected": batch.rows_rejected,
        "rows": [dict(row) for row in batch.rows],
    }
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(target)  # 原子写：A2 不会读到半截 JSON
    return target


__all__ = [
    "ENDPOINT_SCHEMAS",
    "OdsBatch",
    "OdsFormatError",
    "RESEARCH_ENDPOINTS",
    "adj_factor_rows",
    "bar_rows",
    "fundamental_rows",
    "instrument_rows",
    "partition_date_for",
    "research_rows",
    "write_batch",
]
