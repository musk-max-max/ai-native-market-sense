"""L215b 守门：v_cend_market_overview 的 derivation 标记必须与取值方式一致。

口径（docs/design/c-end-metrics-catalog-2026-11-11.md §1.4「可追溯」）：
- '直取' = 单行单字段直接读取（例：index.shcomp_pct_change 取 dwd_index_daily 某一行）；
- '派生' = 跨行聚合或计算（SUM/AVG/COUNT/percentile_cont/覆盖率守卫后的 CASE）。

历史事故：原实现把 flow.net_inflow_total(SUM)、flow.lhb_net_total(SUM)、
flow.margin_financing_balance(SUM+守卫)、quote.last_close_avg(AVG) 全标成 '直取'，
而前端按派生标记渲染「数据来源 · 直取」，读数上把全市场合计说成单行原值。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
METRICS_SQL = ROOT / "warehouse" / "serving" / "c-end-metrics.sql"

# metric_key -> 期望的 derivation 标记
EXPECTED: dict[str, str] = {
    # 跨行聚合 / 覆盖守卫 → 派生
    "quote.last_close_avg": "派生",
    "quote.limit_up_count": "派生",
    "quote.limit_down_count": "派生",
    "quote.limit_st_excluded_count": "派生",
    "flow.net_inflow_total": "派生",
    "flow.margin_financing_balance": "派生",
    "flow.lhb_net_total": "派生",
    "fundamental.pe_ttm_median": "派生",
    "fundamental.pb_median": "派生",
    "fundamental.dividend_yield_ttm_avg": "派生",
    "fundamental.total_mv_sum": "派生",
    "sector.board_up_count": "派生",
    "sector.board_down_count": "派生",
    "sector.board_turnover_avg": "派生",
    "research.fund_nav_count": "派生",
    "research.hk_hold_total_ratio": "派生",
    # 单行单字段 → 直取
    "index.shcomp_pct_change": "直取",
    "index.szcomp_pct_change": "直取",
    "index.chinext_pct_change": "直取",
    "research.fut_settle_latest": "直取",
}


def _overview_sql() -> str:
    text = METRICS_SQL.read_text(encoding="utf-8")
    match = re.search(
        r"CREATE OR REPLACE VIEW serving\.v_cend_market_overview AS(.*?);\n", text, re.S
    )
    assert match is not None, "v_cend_market_overview 视图段可解析"
    return match.group(1)


def _branches() -> dict[str, str]:
    """metric_key -> 该分支末尾出现的 derivation 标记（取最后一个 '直取'/'派生' 字面量）。"""
    out: dict[str, str] = {}
    for branch in _overview_sql().split("UNION ALL"):
        keys = re.findall(r"'([a-z_]+\.[a-z_]+)'", branch)
        marks = re.findall(r"'(直取|派生)'", branch)
        if not keys or not marks:
            continue
        out[keys[0]] = marks[-1]
    return out


def test_every_overview_metric_has_expected_derivation() -> None:
    actual = _branches()
    assert set(actual) == set(EXPECTED), (
        f"概览指标集合变化：仅实际有 {sorted(set(actual) - set(EXPECTED))}，"
        f"仅期望有 {sorted(set(EXPECTED) - set(actual))}"
    )
    wrong = {k: (actual[k], v) for k, v in EXPECTED.items() if actual[k] != v}
    assert not wrong, f"derivation 标记与取值方式不符（实际, 期望）：{wrong}"


def test_aggregate_metrics_are_not_marked_direct() -> None:
    """SUM/AVG/COUNT/percentile_cont 出现的分支不得标 '直取'（防止再退回 L215 前的误标）。"""
    for branch in _overview_sql().split("UNION ALL"):
        keys = re.findall(r"'([a-z_]+\.[a-z_]+)'", branch)
        marks = re.findall(r"'(直取|派生)'", branch)
        if not keys or not marks:
            continue
        body = branch[: branch.rfind("'" + marks[-1] + "'")]
        if re.search(r"\b(SUM|AVG|COUNT|percentile_cont)\(", body):
            assert marks[-1] == "派生", f"{keys[0]} 含聚合函数却标了 '直取'"


# ---------------------------------------------------------------------------
# L215d（2026-12-14）空源守卫：源表 0 行时 count(*) 的 0 不得冒充结论。
#
# 生产实测（2026-12-14）：dwd_dc_index / dwd_research_fund_nav 均为 0 行，
# 概览页却显示「上涨板块 0 家」「下跌板块 0 家」「基金 0 只」——读数上像结论
# （全市场板块都在跌 / 没有基金），实际是「没有这块数据」。同 margin 覆盖守卫口径：
# 未知 → NULL（H4：NULL=未知不表态）。
# ---------------------------------------------------------------------------

EMPTY_GUARDED: tuple[tuple[str, str], ...] = (
    ("sector.board_up_count", "dwd_dc_index"),
    ("sector.board_down_count", "dwd_dc_index"),
    ("research.fund_nav_count", "dwd_research_fund_nav"),
    # L219（2026-12-14）：期货结算价空源守卫（原为裸标量子查询，无守卫锚）。
    ("research.fut_settle_latest", "dwd_research_fut_settle"),
)


def test_empty_source_metrics_yield_null_not_zero() -> None:
    branches = {}
    for branch in _overview_sql().split("UNION ALL"):
        keys = re.findall(r"'([a-z_]+.[a-z_]+)'", branch)
        if keys:
            branches[keys[0]] = branch
    for metric_key, table in EMPTY_GUARDED:
        branch = branches[metric_key]
        assert f"NOT EXISTS (SELECT 1 FROM {table}) THEN NULL" in branch, (
            f"{metric_key} 缺空源守卫：{table} 无数据时必须给 NULL，不能给 count=0"
        )


def test_fut_settle_latest_uses_latest_trade_date_not_ingest_order() -> None:
    """L219：latest 必须按业务日 trade_date 取，不能按写入时间（回补旧日期会覆盖最新结算价）。"""
    branch = next(
        b
        for b in _overview_sql().split("UNION ALL")
        if "'research.fut_settle_latest'" in b
    )
    assert "WHERE settlement_price IS NOT NULL" in branch, "结算价缺失行不得占位（C10 不补 0）"
    assert "ORDER BY trade_date DESC, ingested_at DESC, futures_code" in branch, (
        "latest 语义：先取最新 trade_date，再按写入时间与合约代码决胜；不得只按 ingested_at"
    )
    assert "ORDER BY ingested_at DESC LIMIT 1" not in branch, "旧的最后写入语义不得回归"
