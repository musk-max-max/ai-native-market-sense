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
    assert "AND b.limit_status::numeric IN (2, 3)" in text, "quote.limit_up_count 须为 IN (2, 3)"
    assert "AND b.limit_status::numeric IN (5, 6)" in text, "quote.limit_down_count 须为 IN (5, 6)"


# ---------------------------------------------------------------------------
# L215（2026-12-14）市场级汇总 + ST 显式排除 + margin 覆盖守卫。
#
# 根因 1：/review/limits 长期显示「最高连板 —」「连板分布 当前无可统计样本」
#        「已排除 0 家」—— 前端聚合器（web/h5/src/data/limitLadderAggregate.ts）没有
#        跨日 island 窗口，也拿不到 ST 标记，三项全是硬编码常量。
#        改法：聚合下推到 serving.v_cend_limit_ladder_market（单行市场级汇总）。
# 根因 2：dwd_margin 2026-12-11 源端只回 SSE 一行，SUM 让融资余额凭空掉 1.05 万亿。
#        改法：当日交易所覆盖 < 3 → NULL（未知不表态，同 H4）。
# ---------------------------------------------------------------------------


def _market_ladder_view_text() -> str:
    text = _text(METRICS_SQL)
    match = re.search(
        r"CREATE OR REPLACE VIEW serving\.v_cend_limit_ladder_market AS(.*?);\n", text, re.S
    )
    assert match is not None, "v_cend_limit_ladder_market 视图段可解析"
    return match.group(1)


def test_market_ladder_view_exists_and_is_single_row_per_day() -> None:
    """C 端涨跌停页只允许市场级汇总（H3 m02407）：视图必须按 market_day 收敛成单行。"""
    view = _market_ladder_view_text()
    assert "market_day AS" in view
    assert "SELECT MAX(trade_date) AS trade_date FROM dwd_daily_basic" in view
    for column in (
        "up_count",
        "down_count",
        "st_excluded_count",
        "max_streak_days",
        "streak_buckets",
    ):
        assert column in view, f"市场级汇总缺列：{column}"
    # 视图不得输出任何个股标识（C 端禁个股名单）
    assert "instrument_id," not in view.split("SELECT d.trade_date", 1)[1], "市场级视图不得输出个股行"


def test_market_ladder_view_excludes_st_explicitly() -> None:
    """ST / *ST 必须按名称正则显式排除，且排除数要能输出（不静默过滤）。"""
    view = _market_ladder_view_text()
    assert "'(^|\\*)ST'" in view, "ST 排除须用 dim_instrument.name 正则"
    assert "dim_instrument" in view, "ST 标记来源必须是 dim_instrument.name"
    assert "AS is_st" in view
    assert "FILTER (WHERE t.is_st)" in view, "st_excluded_count 必须是独立计数"
    assert "FILTER (WHERE t.limit_code IN (2, 3) AND NOT t.is_st)" in view, "up_count 须排除 ST"
    assert "FILTER (WHERE t.limit_code IN (5, 6) AND NOT t.is_st)" in view, "down_count 须排除 ST"


def test_market_ladder_view_streak_filters_before_windowing() -> None:
    """连板窗口不得扫全历史（同 L214）：limit_up_base 先过滤涨停再开窗。"""
    view = _market_ladder_view_text()
    base = re.search(r"limit_up_base AS \((.*?)\n\),", view, re.S)
    assert base is not None, "缺少 limit_up_base CTE"
    assert "WHERE b.limit_status::numeric IN (2, 3)" in base.group(1), "窗口前必须先过滤涨停行"


def test_market_overview_limit_counts_exclude_st() -> None:
    """首页概览与涨跌停页必须同一口径：都排除 ST 并给出同一排除数。"""
    text = _text(METRICS_SQL)
    assert "quote.limit_st_excluded_count" in text, "概览须显式披露 ST 排除数"
    overview = text.split("V3: v_cend_limit_ladder", 1)[0]
    assert overview.count("AND NOT COALESCE(i.name ~ '(^|\\*)ST', false))::text,") == 2, (
        "涨停/跌停家数都必须排除 ST"
    )


def test_margin_sum_requires_all_three_exchanges() -> None:
    """margin 覆盖不足 3 所时置 NULL（未知不表态），不用部分合计冒充全市场。"""
    metrics = _text(METRICS_SQL)
    assert "COUNT(DISTINCT exchange) < 3 THEN NULL" in metrics, "概览 margin 缺覆盖守卫"
    themes = _text(THEMES_SQL)
    assert "COUNT(DISTINCT exchange) < 3 THEN NULL" in themes, "情绪序列 margin 缺覆盖守卫"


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

# ---------------------------------------------------------------------------
# L214（2026-12-14）性能守门：v_cend_theme_sentiment_market 的最高连板数不得对全历史
# 11.7 万行开窗口。
#
# 根因：旧实现 base CTE 对 dwd_daily_basic 全量（117083 行 × 5583 标的）做
# LAG(is_up) + 两次 WindowAgg + external merge sort（disk 4832kB），
# EXPLAIN ANALYZE Execution Time 2028ms，撞 query_timeout=1000ms →
# /v1/c-end/themes/money-sentiment 间歇 500（连测 200/500/200，t≈1.03s）。
# 重写后：先 WHERE limit_status IN (2,3) 把 117083 行降到 ~1900 行再开窗口。
# ---------------------------------------------------------------------------


def _sentiment_market_view_text() -> str:
    text = _text(THEMES_SQL)
    match = re.search(
        r"CREATE OR REPLACE VIEW serving\.v_cend_theme_sentiment_market AS(.*?);\n", text, re.S
    )
    assert match is not None, "v_cend_theme_sentiment_market 视图段可解析"
    return match.group(1)


def test_streak_window_filters_limit_up_rows_before_windowing() -> None:
    """连板数只由涨停日连续性决定：窗口前必须先过滤 limit_status IN (2,3)。"""
    view = _sentiment_market_view_text()
    base = re.search(r"limit_up_base AS \((.*?)\n\),", view, re.S)
    assert base is not None, "缺少 limit_up_base CTE（L214 重写被回退？）"
    body = base.group(1)
    assert "FROM dwd_daily_basic" in body
    assert "WHERE b.limit_status::numeric IN (2, 3)" in body, "窗口前必须过滤涨停行"
    assert "LAG(c.day_idx) OVER w" in body


def test_streak_has_no_full_history_window_over_daily_basic() -> None:
    """防回归：streak 链路上不得对 dwd_daily_basic 全量做 PARTITION BY instrument_id 窗口。"""
    view = _sentiment_market_view_text()
    # 旧 CTE 名是裸 base（新实现叫 limit_up_base，正则需行首锚定避免子串误命中）
    assert not re.search(r"(?m)^base AS \(", view), "旧 base CTE 回归（L214 已改为 limit_up_base）"
    assert view.count("FROM dwd_daily_basic") >= 1
    # 窗口函数只能出现在 limit_up_base 里，且它的源必须是过滤后的行
    for m in re.finditer(r"WINDOW w AS \(PARTITION BY (\w+)\.instrument_id ORDER BY c\.day_idx\)", view):
        assert m.group(1) == "b", f"全历史窗口回归：PARTITION BY {m.group(1)}.instrument_id"

# ---------------------------------------------------------------------------
# L215（2026-12-14）跨页口径统一：市场级涨停/跌停家数与连板数一律排除 ST / *ST，
# 与首页概览（c-end-metrics.sql 的 quote.limit_up_count / quote.limit_down_count）和
# 涨跌停页（v_cend_limit_ladder_market）保持一致。
#
# 根因：同一天首页显示「涨停 61 家」、涨跌停页显示「涨停 57 家」，跨页差异会被当 bug；
# 且 H3 m02407 要求 C 端不展示 ST 连板。排除数由概览的 quote.limit_st_excluded_count
# 显式披露，属「不静默过滤」。
# ---------------------------------------------------------------------------


def test_sentiment_day_limits_excludes_st() -> None:
    """市场级日涨停/跌停家数必须排除 ST / *ST（与首页概览同口径）。"""
    view = _sentiment_market_view_text()
    day_limits = re.search(r"day_limits AS \((.*?)\n\),", view, re.S)
    assert day_limits is not None, "缺少 day_limits CTE"
    body = day_limits.group(1)
    assert "LEFT JOIN dim_instrument" in body, "day_limits 必须 join dim_instrument 取名称"
    assert r"NOT COALESCE(i.name ~ '(^|\*)ST', false)" in body, "day_limits 必须排除 ST / *ST"


def test_sentiment_streak_excludes_st() -> None:
    """最高连板数不得统计 ST 连板（C 端不展示 ST 梯队，H3 m02407）。"""
    view = _sentiment_market_view_text()
    base = re.search(r"limit_up_base AS \((.*?)\n\),", view, re.S)
    assert base is not None, "缺少 limit_up_base CTE"
    body = base.group(1)
    assert "LEFT JOIN dim_instrument" in body, "limit_up_base 必须 join dim_instrument"
    assert r"AND NOT COALESCE(i.name ~ '(^|\*)ST', false)" in body, "连板底座必须排除 ST"
