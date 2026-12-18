"""DWD 构建：ODS 批次 → canonical 行（去重 / 幂等 / 修订留痕）。

设计约束（ADR-002 D2/D3/C15，task-6 验收）：
  * 主键 (instrument_id, trade_date) 幂等：同一批次重复执行得到完全相同的行，不产生修订。
  * 批次内重复主键 → 结构违规（无法判定哪一行可信）；批次间冲突 → 按 (as_of, fetched_at, batch_id)
    取较新者，并为每个变化字段写 dwd_bar_revision（revision 递增，只增不改）。
  * 停牌行（suspended:true）不生成 bar，只作为「该交易日确实无行情」的证据（C08）；
    证据写入 dwd_suspended_daily（同一 (instrument_id, trade_date) 以较新批次为准）。
  * 不写数据库：P0 用内存表 + schema.sql；写库在 P1 由 A1/A13 的 PG 环境启用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable

from warehouse.ods.loader import RESEARCH_ENDPOINTS, Batch

BAR_VALUE_FIELDS = ("open", "high", "low", "close", "volume", "amount", "prev_close", "market_segment")
FACTOR_VALUE_FIELDS = ("factor",)
#: 研究数据集 DWD 表的业务列（不含 PK 与 source/as_of/fetched_at/batch_id/ingested_at）。
#: 顺序与 schema.sql 一致；字段名保持 A1 canonical，不在 DWD 重命名（provisional 等 H4 对齐）。
RESEARCH_VALUE_FIELDS: dict[str, tuple[str, ...]] = {
    "daily_basic": (
        "close",
        "turnover_rate_pct",
        "free_float_turnover_rate_pct",
        "volume_ratio",
        "pe",
        "pe_ttm",
        "pb",
        "ps",
        "ps_ttm",
        "dividend_yield_pct",
        "dividend_yield_ttm_pct",
        "total_shares",
        "float_shares",
        "free_float_shares",
        "total_market_value",
        "circulating_market_value",
        "limit_status",
    ),
    "index_daily": (
        "open",
        "high",
        "low",
        "close",
        "prev_close",
        "change",
        "pct_change_pct",
        "volume",
        "amount",
    ),
    "top_list": (
        "name",
        "close",
        "pct_change_pct",
        "turnover_rate_pct",
        "amount",
        "lhb_sell_amount",
        "lhb_buy_amount",
        "lhb_amount",
        "lhb_net_amount",
        "lhb_net_rate_pct",
        "lhb_amount_rate_pct",
        "float_market_value",
        "reason",
    ),
    "top_inst": (
        "seat_name",
        "side",
        "buy_amount",
        "buy_rate_pct",
        "sell_amount",
        "sell_rate_pct",
        "net_buy_amount",
        "reason",
    ),
    "moneyflow": (
        "buy_small_volume",
        "buy_small_amount",
        "sell_small_volume",
        "sell_small_amount",
        "buy_medium_volume",
        "buy_medium_amount",
        "sell_medium_volume",
        "sell_medium_amount",
        "buy_large_volume",
        "buy_large_amount",
        "sell_large_volume",
        "sell_large_amount",
        "buy_extra_large_volume",
        "buy_extra_large_amount",
        "sell_extra_large_volume",
        "sell_extra_large_amount",
        "net_inflow_volume",
        "net_inflow_amount",
    ),
    "margin": (
        "financing_balance",
        "financing_buy_amount",
        "financing_repayment_amount",
        "securities_balance",
        "securities_sell_volume",
        "margin_balance",
        "securities_volume",
    ),
    "hk_hold": (
        "name",
        "holding_volume",
        "holding_ratio_pct",
        "northbound_channel",
    ),
    "fina_indicator": (
        "report_end_date",
        "announced_at",
        "revision_flag",
        "ar_turn","assets_turn","assets_yoy_pct","bps","bps_yoy_pct","current_ratio",
        "debt_to_assets","dt_eps","dt_netprofit_yoy_pct","ebit","ebitda","eps",
        "eqt_yoy_pct","extra_item","fixed_assets","grossprofit_margin","inv_turn",
        "netprofit_margin","netprofit_yoy_pct","npta","ocfps","op_yoy_pct","or_yoy_pct",
        "profit_dedt","q_eps","q_gsprofit_margin","q_netprofit_margin","q_op_qoq_pct",
        "q_profit_qoq_pct","q_roe","q_sales_qoq_pct","q_sales_yoy_pct","quick_ratio",
        "revenue_ps","roa","roe","roe_dt","roe_waa","roe_yoy_pct","roic",
        "total_revenue_ps","tr_yoy_pct",
    ),
    "stk_limit": (
        "previous_close","up_limit","down_limit","limit_pct","limit_pct_source",
        "asset_type","exchange",
    ),
    # L210：income（利润表绝对值，元）。列序与 schema.sql 的 dwd_research_income 一致；
    # report_end_date 是 PK 成员，故不出现在 value fields。
    "income": (
        "announced_at",
        "total_revenue","revenue","operating_cost","total_operating_cost",
        "operating_profit","total_profit","net_profit","net_profit_parent",
        "basic_eps","diluted_eps",
    ),
    "index_classify": (
        "industry_name","parent_code","level","industry_code","is_published",
        "classification_source","coverage",
    ),
    "index_member_all": (
        "name","l1_name","l2_name","l3_name","in_date","out_date","is_new","coverage",
    ),
    # L216：dwd_dc_index 的非主键列（PK 是 (board_code, trade_date)，见 RESEARCH_KEY_FIELDS）。
    "dc_index": (
        "board_name",
        "leading_name",
        "leading_code",
        "pct_change",
        "leading_pct",
        "total_mv",
        "turnover_rate",
        "up_num",
        "down_num",
        "idx_type",
        "level",
    ),
    # L218：三数据集的非主键列（列序对齐 schema.sql；PK 字段见 RESEARCH_KEY_FIELDS）。
    # pledge_stat 的 unpledge_count/total_pledge_ratio_pct 与 stk_holdernumber 的
    # holder_number_change/avg_market_value/avg_hold_volume 源侧无字段 → 恒 NULL（C10）。
    "pledge_stat": (
        "pledge_count",
        "unpledge_count",
        "pledge_ratio_pct",
        "total_shares_pledged",
        "total_pledge_ratio_pct",
    ),
    "margin_detail": (
        "financing_balance",
        "securities_balance",
        "securities_sell_volume",
        "margin_balance",
    ),
    "stk_holdernumber": (
        "report_end_date",
        "holder_number",
        "holder_number_change",
        "avg_market_value",
        "avg_hold_volume",
    ),
    # L220：fund_nav / fut_settle 的非主键列（列序对齐 schema.sql；PK 见 RESEARCH_KEY_FIELDS）。
    # fund_nav 两收益列源无字段 → 恒 NULL；fut_settle 的 settlement_margin / delivery_price 同理。
    "fund_nav": (
        "unit_nav",
        "accumulated_nav",
        "unit_nav_return_pct",
        "accum_nav_return_pct",
    ),
    "fut_settle": (
        "settlement_price",
        "settlement_margin",
        "settlement_fee",
        "delivery_price",
    ),
}

FUNDAMENTAL_VALUE_FIELDS = (
    "report_end_date",
    "announced_at",
    "currency",
    "revenue",
    "net_profit",
    "revenue_yoy_pct",
    "net_profit_yoy_pct",
    "eps",
    "roe_pct",
    "gross_margin_pct",
)


@dataclass
class BuildIssue:
    """构建阶段发现的结构性违规（进入质量分，不抛异常）。"""

    rule_id: str
    severity: str  # blocker | warn
    instrument_id: str
    trade_date: date | None
    detail: str


@dataclass
class Revision:
    instrument_id: str
    trade_date: date
    revision: int
    field: str
    old_value: str | None
    new_value: str | None
    detected_at: datetime
    batch_id: str


@dataclass
class DwdState:
    """DWD 的确定性内存表示（与 schema.sql 列一一对应，已按 ODS loader 规范序列化）。"""

    bars: dict[tuple[str, date], dict[str, Any]] = field(default_factory=dict)
    factors: dict[tuple[str, date], dict[str, Any]] = field(default_factory=dict)
    instruments: dict[str, dict[str, Any]] = field(default_factory=dict)
    revisions: list[Revision] = field(default_factory=list)
    suspended: set[tuple[str, date]] = field(default_factory=set)
    # 停牌证据行（dwd_suspended_daily 内存表示）；suspended 集合保留给质量规则 COMP-03 使用。
    suspended_rows: dict[tuple[str, date], dict[str, Any]] = field(default_factory=dict)
    issues: list[BuildIssue] = field(default_factory=list)
    # 财务摘要（dwd_fundamental_report 内存表示，PK=instrument_id+report_period+statement_basis）
    fundamentals: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)
    # 批次元信息（质量规则 COMP-02 使用）
    bar_batches: list[Batch] = field(default_factory=list)
    # 研究数据集（KD-AIP0-INF-05）：last-write-wins，不参与 bar 修订留痕。
    # 主键：daily_basic/index_daily/top_list/moneyflow/hk_hold=(instrument_id, trade_date)；
    #       top_inst=(instrument_id, trade_date, seat_name, side)；
    #       margin=(exchange, trade_date)。
    daily_basic: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    index_daily: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    top_list: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    top_inst: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    moneyflow: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    margin: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    hk_hold: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    # KD-DSW-P2（A1 commit 9ebdb73）：
    #   stk_limit=(instrument_id, trade_date)；fina_indicator=(instrument_id, report_period)；
    #   index_classify=(index_code, snapshot_date)；
    #   index_member_all=(instrument_id, l1_code, l2_code, l3_code, snapshot_date)。
    stk_limit: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    fina_indicator: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    # L210：income=(instrument_id, report_end_date)（对齐 schema.sql 的 dwd_research_income PK）。
    income: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    index_classify: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    index_member_all: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    # L216：dc_index=(board_code, trade_date)（东财板块行情；板块非证券，无 instrument_id）。
    dc_index: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    # L218：pledge_stat=(instrument_id, announced_at)；margin_detail=(instrument_id, trade_date)；
    # stk_holdernumber=(instrument_id, announced_at, report_end_date)（schema.sql PK 已同步）。
    pledge_stat: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    margin_detail: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    stk_holdernumber: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    # L220：fund_nav=(fund_code, announced_at)；fut_settle=(futures_code, trade_date)。
    fund_nav: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    fut_settle: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    # 已注册为研究 endpoint、但尚未建模的批次（如 A1 新增而 A2 未跟进）——显式暴露，不静默丢。
    unmodeled_research: set[str] = field(default_factory=set)

    def bars_for(self, instrument_id: str) -> list[dict[str, Any]]:
        return sorted(
            (b for (iid, _), b in self.bars.items() if iid == instrument_id),
            key=lambda b: b["trade_date"],
        )

    def factor_for(self, instrument_id: str, trade_date: date) -> Decimal | None:
        row = self.factors.get((instrument_id, trade_date))
        return None if row is None else row["factor"]

    def instrument_ids(self) -> set[str]:
        return set(self.instruments)


def _sort_key(batch: Batch) -> tuple[datetime, datetime, str]:
    return (batch.source.as_of, batch.source.fetched_at, batch.batch_id)


def _values(row: dict[str, Any], fields: Iterable[str]) -> dict[str, Any]:
    return {f: row.get(f) for f in fields}


def _fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def build_dwd(
    batches: list[Batch],
    *,
    display_safety: dict[str, bool] | None = None,
    research_coverage: dict[tuple[str, str], str] | None = None,
) -> DwdState:
    """把 ODS 批次折叠为 DWD 状态。输入输出均为纯数据，可重复执行（幂等）。

    `display_safety` 是 `load_display_safety()` 派生的证据映射（instrument_id -> bool）；
    证据式派生（H4 2026-11-04 裁定，agents/decisions.md L42）：`display_safe = origin=='display' AND evidence==True`。
    internal 批次不参与展示态；旧平铺 root 没有可展示性证据，一律 false（离线回归需显式构造
    display root + manifest，或直接读 build 结果验证）。缺证据时 false，绝不默认 true。
    """
    state = DwdState()
    coverage = research_coverage or {}
    ordered = sorted(batches, key=_sort_key)
    evidence = display_safety or {}

    display_instruments: set[str] = set()
    for batch in ordered:
        if batch.endpoint == "instrument":
            for row in batch.rows:
                instrument_id = row["instrument_id"]
                if batch.origin == "display":
                    # L34：display root 是展示态唯一权威；但必须同时有 manifest 证据（H4）
                    display_instruments.add(instrument_id)
                    display_safe = bool(evidence.get(instrument_id, False))
                elif batch.origin == "internal":
                    # internal 只做审计/交叉校验：不得覆盖 display 的维表行
                    if instrument_id in display_instruments:
                        continue
                    display_safe = False
                else:
                    # 旧平铺 root：没有 root 证据，fail-closed；离线回归不产生可展示标的
                    display_safe = False
                state.instruments[instrument_id] = {
                    **row,
                    "display_safe": display_safe,
                    "source": batch.source.source,
                    "as_of": batch.source.as_of,
                    "fetched_at": batch.source.fetched_at,
                    "ingested_at": batch.source.fetched_at,
                }
            continue

        if batch.endpoint == "bar":
            state.bar_batches.append(batch)
            seen_in_batch: set[tuple[str, date]] = set()
            for row in batch.rows:
                key = (row["instrument_id"], row["trade_date"])
                if key in seen_in_batch:
                    state.issues.append(
                        BuildIssue(
                            rule_id="STRUCT-02",
                            severity="blocker",
                            instrument_id=key[0],
                            trade_date=key[1],
                            detail=f"同一批次 {batch.batch_id} 内主键重复",
                        )
                    )
                    continue
                seen_in_batch.add(key)
                if row.get("suspended"):
                    state.suspended.add(key)
                    state.suspended_rows[key] = {
                        "instrument_id": key[0],
                        "trade_date": key[1],
                        "source": batch.source.source,
                        "as_of": batch.source.as_of,
                        "fetched_at": batch.source.fetched_at,
                        "batch_id": batch.batch_id,
                        "ingested_at": batch.source.fetched_at,
                    }
                    state.bars.pop(key, None)  # 停牌证据优先于任何残留 bar
                    continue
                _upsert_bar(state, row, batch)
            continue

        if batch.endpoint == "adj_factor":
            for row in batch.rows:
                _upsert_factor(state, row, batch)
            continue

        if batch.endpoint == "fundamental":
            for row in batch.rows:
                _upsert_fundamental(state, row, batch)
            continue

        if batch.endpoint in RESEARCH_ENDPOINTS:
            if batch.endpoint in RESEARCH_VALUE_FIELDS:
                _upsert_research(state, row_batch=batch, coverage=coverage)
            else:
                state.unmodeled_research.add(batch.endpoint)

    return state


def _upsert_bar(state: DwdState, row: dict[str, Any], batch: Batch) -> None:
    key = (row["instrument_id"], row["trade_date"])
    record = {
        "instrument_id": row["instrument_id"],
        "trade_date": row["trade_date"],
        "open": row["open"],
        "high": row["high"],
        "low": row["low"],
        "close": row["close"],
        "volume": row["volume"],
        "amount": row["amount"],
        "prev_close": row.get("prev_close"),
        "market_segment": row.get("market_segment"),
        "source": batch.source.source,
        "as_of": batch.source.as_of,
        "fetched_at": batch.source.fetched_at,
        "batch_id": batch.batch_id,
        "revision": 0,
        "ingested_at": batch.source.fetched_at,
    }
    existing = state.bars.get(key)
    if existing is None:
        state.bars[key] = record
        return

    changed = [f for f in BAR_VALUE_FIELDS if existing.get(f) != record.get(f)]
    if not changed:
        return  # 幂等：同值重复批次不改库、不留修订

    revision = existing["revision"] + 1
    for name in changed:
        state.revisions.append(
            Revision(
                instrument_id=key[0],
                trade_date=key[1],
                revision=revision,
                field=name,
                old_value=_fmt(existing.get(name)),
                new_value=_fmt(record.get(name)),
                detected_at=batch.source.fetched_at,
                batch_id=batch.batch_id,
            )
        )
    record["revision"] = revision
    state.bars[key] = record


def _upsert_factor(state: DwdState, row: dict[str, Any], batch: Batch) -> None:
    key = (row["instrument_id"], row["trade_date"])
    record = {
        "instrument_id": row["instrument_id"],
        "trade_date": row["trade_date"],
        "factor": row["factor"],
        "source": batch.source.source,
        "as_of": batch.source.as_of,
        "fetched_at": batch.source.fetched_at,
        "batch_id": batch.batch_id,
        "revision": 0,
        "ingested_at": batch.source.fetched_at,
    }
    existing = state.factors.get(key)
    if existing is None:
        state.factors[key] = record
        return
    changed = [f for f in FACTOR_VALUE_FIELDS if existing.get(f) != record.get(f)]
    if not changed:
        return
    revision = existing["revision"] + 1
    for name in changed:
        state.revisions.append(
            Revision(
                instrument_id=key[0],
                trade_date=key[1],
                revision=revision,
                field=name,
                old_value=_fmt(existing.get(name)),
                new_value=_fmt(record.get(name)),
                detected_at=batch.source.fetched_at,
                batch_id=batch.batch_id,
            )
        )
    record["revision"] = revision
    state.factors[key] = record


def _upsert_fundamental(state: DwdState, row: dict[str, Any], batch: Batch) -> None:
    """M06：reported/restated 两套并存（PK 含 statement_basis）；同键由较新批次覆盖。"""
    key = (row["instrument_id"], row["report_period"], row["statement_basis"])
    record = {
        "instrument_id": key[0],
        "report_period": key[1],
        "report_end_date": row["report_end_date"],
        "announced_at": row["announced_at"],
        "statement_basis": key[2],
        "currency": row["currency"],
        "revenue": row["revenue"],
        "net_profit": row["net_profit"],
        "revenue_yoy_pct": row.get("revenue_yoy_pct"),
        "net_profit_yoy_pct": row.get("net_profit_yoy_pct"),
        "eps": row.get("eps"),
        "roe_pct": row.get("roe_pct"),
        "gross_margin_pct": row.get("gross_margin_pct"),
        "source": batch.source.source,
        "as_of": batch.source.as_of,
        "fetched_at": batch.source.fetched_at,
        "batch_id": batch.batch_id,
        "ingested_at": batch.source.fetched_at,
    }
    existing = state.fundamentals.get(key)
    if existing is None or any(existing.get(f) != record.get(f) for f in FUNDAMENTAL_VALUE_FIELDS):
        state.fundamentals[key] = record


RESEARCH_KEY_FIELDS: dict[str, tuple[str, ...]] = {
    "top_list": ("instrument_id", "trade_date", "reason"),
    "top_inst": ("instrument_id", "trade_date", "seat_name", "side", "reason"),
    "margin": ("exchange", "trade_date"),
    "stk_limit": ("instrument_id", "trade_date"),
    "fina_indicator": ("instrument_id", "report_period"),
    # L210：dwd_research_income 的 PK 是 (instrument_id, report_end_date)（无 report_period 列）。
    "income": ("instrument_id", "report_end_date"),
    # index_classify / index_member_all 是快照：主键含 snapshot_date（由信封 as_of 的日期派生）。
    "index_classify": ("index_code", "snapshot_date"),
    # L217：PK 补 in_date——同一标的可在同一 L3 行业里有多个不连续成分期（实测 SSE:600059
    # 1997-05-16..2011-01-07 与 2011-01-10 起两段），旧 PK 会判成批次内主键重复（STRUCT-02）。
    "index_member_all": ("instrument_id", "l1_code", "l2_code", "l3_code", "in_date", "snapshot_date"),
    # L216：板块不是证券，主键是板块代码而非 instrument_id。
    "dc_index": ("board_code", "trade_date"),
    # L218：pledge_stat 的 announced_at 是源 end_date（周频快照日）；stk_holdernumber 的
    # (announced_at, report_end_date) 双日期——同一公告日可披露多个报告期，同一报告期可
    # 多次更正公告（实测源侧 (代码,ann_date) 重复 327、(代码,end_date) 重复 436；C01 禁源格式字面），
    # 旧 PK (instrument_id, announced_at) 必然 STRUCT-02。
    "pledge_stat": ("instrument_id", "announced_at"),
    "margin_detail": ("instrument_id", "trade_date"),
    "stk_holdernumber": ("instrument_id", "announced_at", "report_end_date"),
    # L220：基金净值主键 (fund_code, announced_at=nav_date)；期货结算 (futures_code, trade_date)。
    "fund_nav": ("fund_code", "announced_at"),
    "fut_settle": ("futures_code", "trade_date"),
}

# snapshot 类 endpoint：行内没有 trade_date，快照日 = 信封 source.as_of 的日期（A1 dt=运行日）。
RESEARCH_SNAPSHOT_ENDPOINTS: tuple[str, ...] = ("index_classify", "index_member_all")


def _research_key(endpoint: str, row: dict[str, Any]) -> tuple[Any, ...]:
    fields = RESEARCH_KEY_FIELDS.get(endpoint, ("instrument_id", "trade_date"))
    return tuple(row[field] for field in fields)


def _aggregate_top_inst(
    target: dict[tuple[Any, ...], dict[str, Any]],
    key: tuple[Any, ...],
    row: dict[str, Any],
    fields: tuple[str, ...],
) -> bool:
    """L181 top_inst 同 PK 行聚合（tushare seat_name 分类名多营业部）。"""
    record = target.get(key)
    if record is None:
        return False
    for f in fields:
        if f in ("buy_amount", "sell_amount", "net_buy_amount"):
            new_val = _to_decimal(row.get(f))
            old_val = _to_decimal(record.get(f))
            if new_val is None and old_val is None:
                continue
            record[f] = str((old_val or Decimal(0)) + (new_val or Decimal(0)))
        elif f in ("buy_rate_pct", "sell_rate_pct"):
            new_val = _to_decimal(row.get(f))
            old_val = _to_decimal(record.get(f))
            if new_val is None:
                continue
            if old_val is None or new_val > old_val:
                record[f] = str(new_val)
    return True


def _to_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _upsert_research(
    state: DwdState,
    *,
    row_batch: Batch,
    coverage: dict[tuple[str, str], str] | None = None,
) -> None:
    """研究数据集 upsert：批次已按 (as_of, fetched_at, batch_id) 排序，后写覆盖。

    不做修订留痕（研究态快照；修订表只服务行情 bar）。批次内主键重复记 STRUCT-02，
    因为无法判定哪一行可信（与 bar 同规则）。
    """
    endpoint = row_batch.endpoint
    target: dict[tuple[Any, ...], dict[str, Any]] = getattr(state, endpoint)
    fields = RESEARCH_VALUE_FIELDS[endpoint]
    seen: set[tuple[Any, ...]] = set()
    coverage_map = coverage or {}
    for row in row_batch.rows:
        if endpoint in RESEARCH_SNAPSHOT_ENDPOINTS:
            # 快照日优先取行内 snapshot_date（A1 9ebdb73 起写入），缺失才回退信封 as_of 日期。
            snapshot_date = row.get("snapshot_date") or row_batch.source.as_of.date()
            if not isinstance(snapshot_date, date):
                snapshot_date = row_batch.source.as_of.date()
            row = {
                **row,
                "snapshot_date": snapshot_date,
                "coverage": coverage_map.get((endpoint, snapshot_date.isoformat())),
            }
        key = _research_key(endpoint, row)
        if key in seen:
            if endpoint == "top_inst" and _aggregate_top_inst(target, key, row, fields):
                # L181: tushare top_inst seat_name 分类名（非唯一席位），同分类多营业部多行同 PK。
                # 聚合：amount 求和，rate 取 max。其他端点仍走 STRUCT-02 blocker。
                continue
            state.issues.append(
                BuildIssue(
                    rule_id="STRUCT-02",
                    severity="blocker",
                    instrument_id=str(row.get("instrument_id") or row.get("exchange") or ""),
                    trade_date=row.get("trade_date"),
                    detail=f"研究批次 {row_batch.batch_id} 内主键重复: {key}",
                )
            )
            continue
        seen.add(key)
        record = {field: row.get(field) for field in fields}
        record.update(
            {
                **{field: row[field] for field in RESEARCH_KEY_FIELDS.get(endpoint, ("instrument_id", "trade_date"))},
                "source": row_batch.source.source,
                "as_of": row_batch.source.as_of,
                "fetched_at": row_batch.source.fetched_at,
                "batch_id": row_batch.batch_id,
                "ingested_at": row_batch.source.fetched_at,
            }
        )
        existing = target.get(key)
        if existing is None or any(existing.get(field) != record.get(field) for field in fields):
            target[key] = record
