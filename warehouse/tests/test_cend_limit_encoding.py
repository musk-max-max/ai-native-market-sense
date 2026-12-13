"""L212 涨跌停编码守门：tushare daily_basic.limit_status 的语义映射不得回归。

口径依据（2026-12-14，L0 实测 + tushare 官方文档 https://tushare.pro/document/2?doc_id=32）：
    0-平盘，1-上涨(不含涨停)，2-涨停(不含一字涨停)，3-一字涨停，
    4-下跌(不含跌停)，5-跌停(不含一字跌停)，6-一字跌停。

生产 PG 21 个交易日 117087 行交叉验证（join dwd_stk_limit + dwd_stock_bar_daily）：
    2.0/3.0 全部 close = up_limit（涨停；3.0 为一字板 low=up_limit）；
    5.0/6.0 全部 close = down_limit（跌停；6.0 为一字板 high=down_limit）；
    0/1/4 无一例 close 落在限价上（非涨跌停）。

历史事故：L202/L202b/L203 曾把 1,5 当涨停、2,6 当跌停（臆造语义），
生产把 2869 只标成涨停（真实 61）、64 只标成跌停（真实 12），存活两周无人发现。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
METRICS_SQL = ROOT / "warehouse" / "serving" / "c-end-metrics.sql"
THEMES_SQL = ROOT / "warehouse" / "serving" / "c-end-themes.sql"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_limit_ladder_case_maps_up_to_2_and_3() -> None:
    text = _text(METRICS_SQL)
    assert "WHEN limit_status::numeric IN (2, 3) THEN 'U'" in text, "涨停必须是 2(涨停)/3(一字涨停)"
    assert "WHEN limit_status::numeric IN (5, 6) THEN 'D'" in text, "跌停必须是 5(跌停)/6(一字跌停)"


def test_limit_ladder_case_rejects_legacy_misencoding() -> None:
    text = _text(METRICS_SQL)
    for legacy in (
        "WHEN limit_status::numeric = 1 THEN 'U'",
        "WHEN limit_status::numeric = 2 THEN 'D'",
        "WHEN limit_status::numeric = 3 THEN 'Z'",
        "WHEN limit_status::numeric = 5 THEN 'U'",
        "WHEN limit_status::numeric = 6 THEN 'D'",
    ):
        assert legacy not in text, f"L202 臆造映射回归：{legacy}"


def test_market_overview_limit_counts_use_2_3_and_5_6() -> None:
    text = _text(METRICS_SQL)
    assert "AND limit_status::numeric IN (2, 3))::text," in text, "quote.limit_up_count 须为 IN (2, 3)"
    assert "AND limit_status::numeric IN (5, 6))::text," in text, "quote.limit_down_count 须为 IN (5, 6)"


def test_sentiment_market_uses_same_caliber() -> None:
    text = _text(THEMES_SQL)
    assert "limit_status::numeric IN (2, 3)" in text, "市场级涨停计数须为 IN (2, 3)"
    assert "limit_status::numeric IN (5, 6)" in text, "市场级跌停计数须为 IN (5, 6)"
    assert "limit_status::numeric IN (1, 5)" not in text, "L202b 旧口径 IN (1, 5) 回归"
    assert "limit_status::numeric IN (2, 6)" not in text, "L202b 旧口径 IN (2, 6) 回归"


def test_stock_sentiment_segment_still_excludes_limit_status() -> None:
    """H3 m02407 红线：个股情绪视图段禁涨跌停源，本轮口径更正不得顺手放开。"""
    text = _text(THEMES_SQL)
    match = re.search(r"v_cend_theme_sentiment_stock AS(.*?);", text, re.S)
    assert match is not None, "个股情绪视图段可解析"
    segment = match.group(1)
    assert "limit_status" not in segment
    assert "dwd_stk_limit" not in segment

# ---------------------------------------------------------------------------
# L213（2026-12-14）性能守门：v_cend_limit_ladder 必须只扫「最近一个有 daily_basic 的交易日」。
#
# 根因：原实现 3 个 `DISTINCT ON (instrument_id) ... ORDER BY instrument_id, trade_date DESC`
# 扫全历史（stk_limit 11.8 万 + daily_basic 11.7 万 + moneyflow 11.7 万行），生产实测 665ms，
# 撞 services/market/src/plugin.ts 的 query_timeout=1000ms → /v1/c-end/limits 500。
# 重写后：market_day CTE 收敛到单日，实测 22ms（LIMIT 100）/ 59ms（count）。
# ---------------------------------------------------------------------------


def _ladder_view_text() -> str:
    text = _text(METRICS_SQL)
    match = re.search(r"CREATE OR REPLACE VIEW serving\.v_cend_limit_ladder AS(.*?);\n", text, re.S)
    assert match is not None, "v_cend_limit_ladder 视图段可解析"
    return match.group(1)


def test_limit_ladder_scans_single_market_day() -> None:
    """梯队只取最近一个交易日的快照：必须有 market_day CTE 且两张历史表都 join 它。"""
    view = _ladder_view_text()
    assert "market_day AS" in view, "缺少 market_day CTE（性能重写被回退？）"
    assert "SELECT MAX(trade_date) AS trade_date FROM dwd_daily_basic" in view
    for table in ("dwd_stk_limit", "dwd_daily_basic", "dwd_moneyflow"):
        assert re.search(rf"FROM {table} \w+ JOIN market_day", view), f"{table} 未按 market_day 收敛"


def test_limit_ladder_has_no_unbounded_distinct_on_history_scan() -> None:
    """防回归：视图内不得再出现「DISTINCT ON + ORDER BY instrument_id, trade_date DESC」全历史去重。"""
    view = _ladder_view_text()
    # dwd_index_member_all 按 snapshot_date 去重（表极小）允许保留；其余三张历史表不允许。
    offenders = re.findall(
        r"FROM (dwd_stk_limit|dwd_daily_basic|dwd_moneyflow)\s*\n?\s*ORDER BY instrument_id, trade_date DESC",
        view,
    )
    assert not offenders, f"全历史 DISTINCT ON 扫描回归（L213）：{offenders}"
