-- C 端展示层视图（金融维度目录 v1.0）
-- 仅数据展示 + 派生计算口径；不输出投资建议/评级/目标价（HANDOFF §1 硬约束 2）。
-- 消费方：services/market（A3）通过 CEndMetricsRepo 读这些 view。
-- 幂等：CREATE SCHEMA IF NOT EXISTS + CREATE OR REPLACE VIEW。

CREATE SCHEMA IF NOT EXISTS serving;

-- ============================================================
-- V1: v_cend_stock_metrics —— 个股全维度（估值/盈利/成长/杠杆/流动性/股东/资金/技术面）
-- 每行 = 一个 instrument 最新可得快照
-- ============================================================
CREATE OR REPLACE VIEW serving.v_cend_stock_metrics AS
WITH latest_daily AS (
    SELECT DISTINCT ON (instrument_id)
           instrument_id, trade_date, close, volume, amount, prev_close, as_of
    FROM dwd_stock_bar_daily
    ORDER BY instrument_id, trade_date DESC
),
latest_daily_basic AS (
    SELECT DISTINCT ON (instrument_id)
           instrument_id, trade_date, turnover_rate_pct, free_float_turnover_rate_pct,
           volume_ratio, pe, pe_ttm, pb, ps, ps_ttm, dividend_yield_pct,
           dividend_yield_ttm_pct, total_market_value, circulating_market_value,
           limit_status, as_of
    FROM dwd_daily_basic
    ORDER BY instrument_id, trade_date DESC
),
latest_fina AS (
    SELECT DISTINCT ON (instrument_id)
           instrument_id, report_end_date, announced_at, grossprofit_margin,
           netprofit_margin, roe, roa, roic, profit_dedt, or_yoy_pct,
           netprofit_yoy_pct, assets_yoy_pct, eqt_yoy_pct, debt_to_assets,
           current_ratio, quick_ratio, q_sales_qoq_pct, as_of
    FROM dwd_fina_indicator
    ORDER BY instrument_id, announced_at DESC NULLS LAST
),
latest_moneyflow AS (
    SELECT DISTINCT ON (instrument_id)
           instrument_id, trade_date, net_inflow_amount,
           buy_extra_large_amount - sell_extra_large_amount AS xl_net,
           buy_large_amount - sell_large_amount AS l_net,
           buy_medium_amount - sell_medium_amount AS m_net,
           buy_small_amount - sell_small_amount AS s_net,
           as_of
    FROM dwd_moneyflow
    ORDER BY instrument_id, trade_date DESC
),
latest_lhb AS (
    SELECT DISTINCT ON (instrument_id)
           instrument_id, trade_date, lhb_net_amount, as_of
    FROM dwd_top_list
    ORDER BY instrument_id, trade_date DESC
),
latest_hk_hold AS (
    SELECT DISTINCT ON (instrument_id)
           instrument_id, trade_date, holding_ratio_pct, as_of
    FROM dwd_hk_hold
    ORDER BY instrument_id, trade_date DESC
),
latest_pledge AS (
    SELECT DISTINCT ON (instrument_id)
           instrument_id, total_shares_pledged, as_of
    FROM dwd_research_pledge_stat
    -- L218：同一批多行共享 ingested_at，只按它排序会任取一行；按业务日期（统计快照日）
    -- 优先，再按落库时间兜底。
    ORDER BY instrument_id, announced_at DESC, ingested_at DESC
),
latest_holder AS (
    SELECT DISTINCT ON (instrument_id)
           instrument_id, holder_number, avg_market_value, as_of
    FROM dwd_research_stk_holdernumber
    -- L218：股东户数同一公告日可带多个报告期、同一报告期可多次更正；取最新报告期。
    ORDER BY instrument_id, report_end_date DESC, announced_at DESC, ingested_at DESC
),
daily_5d AS (
    SELECT instrument_id,
           MAX(CASE WHEN rn = 6 THEN close END) AS close_5d_ago
    FROM (
        SELECT instrument_id, close,
               ROW_NUMBER() OVER (PARTITION BY instrument_id ORDER BY trade_date DESC) AS rn
        FROM dwd_stock_bar_daily
    ) x
    WHERE rn <= 6
    GROUP BY instrument_id
),
daily_20d AS (
    SELECT instrument_id,
           MAX(CASE WHEN rn = 21 THEN close END) AS close_20d_ago,
           AVG(CASE WHEN rn <= 20 THEN close END) AS ma20,
           AVG(CASE WHEN rn <= 5 THEN amount END) AS amount_5d_avg
    FROM (
        SELECT instrument_id, close, amount,
               ROW_NUMBER() OVER (PARTITION BY instrument_id ORDER BY trade_date DESC) AS rn
        FROM dwd_stock_bar_daily
    ) x
    WHERE rn <= 21
    GROUP BY instrument_id
),
daily_60d AS (
    SELECT instrument_id,
           MAX(CASE WHEN rn = 61 THEN close END) AS close_60d_ago
    FROM (
        SELECT instrument_id, close,
               ROW_NUMBER() OVER (PARTITION BY instrument_id ORDER BY trade_date DESC) AS rn
        FROM dwd_stock_bar_daily
    ) x
    WHERE rn <= 61
    GROUP BY instrument_id
)
SELECT
    d.instrument_id,
    i.name AS instrument_name,
    i.exchange,
    d.trade_date AS quote_trade_date,
    d.close,
    d.volume,
    d.amount,
    d.prev_close,
    CASE WHEN d.prev_close > 0 THEN (d.close - d.prev_close) / d.prev_close * 100 END AS pct_change_pct,
    db.turnover_rate_pct,
    db.free_float_turnover_rate_pct,
    db.volume_ratio,
    db.pe, db.pe_ttm, db.pb, db.ps_ttm,
    db.dividend_yield_ttm_pct,
    db.total_market_value,
    db.circulating_market_value,
    db.limit_status,
    -- 技术面派生
    CASE WHEN d5.close_5d_ago > 0 THEN (d.close - d5.close_5d_ago) / d5.close_5d_ago * 100 END AS close_5d_pct,
    CASE WHEN d20.close_20d_ago > 0 THEN (d.close - d20.close_20d_ago) / d20.close_20d_ago * 100 END AS close_20d_pct,
    CASE WHEN d60.close_60d_ago > 0 THEN (d.close - d60.close_60d_ago) / d60.close_60d_ago * 100 END AS close_60d_pct,
    d20.ma20,
    d20.amount_5d_avg,
    -- 盈利 / 成长 / 杠杆
    f.grossprofit_margin, f.netprofit_margin, f.roe, f.roa, f.roic, f.profit_dedt,
    f.or_yoy_pct, f.netprofit_yoy_pct, f.assets_yoy_pct, f.eqt_yoy_pct,
    f.debt_to_assets, f.current_ratio, f.quick_ratio, f.q_sales_qoq_pct,
    f.report_end_date AS fina_report_end_date,
    -- 资金
    mf.net_inflow_amount, mf.xl_net, mf.l_net, mf.m_net, mf.s_net,
    lhb.lhb_net_amount,
    -- 股东
    hk.holding_ratio_pct,
    h.holder_number,
    h.avg_market_value,
    -- 质押比例 = pledged / total_shares
    CASE WHEN p.total_shares_pledged IS NOT NULL AND db.total_market_value IS NOT NULL
         THEN p.total_shares_pledged END AS pledged_shares,
    -- 振幅（用 high/low 未取，先省略，后续接 dwd_stock_bar_daily 全表补）
    -- as_of
    GREATEST(
        d.as_of,
        COALESCE(db.as_of, d.as_of),
        COALESCE(f.as_of, d.as_of),
        COALESCE(mf.as_of, d.as_of)
    ) AS as_of,
    GREATEST(0, EXTRACT(EPOCH FROM (now() - GREATEST(
        d.as_of,
        COALESCE(db.as_of, d.as_of),
        COALESCE(f.as_of, d.as_of)
    ))) * 1000)::bigint AS staleness_ms
FROM latest_daily d
LEFT JOIN dim_instrument i USING (instrument_id)
LEFT JOIN latest_daily_basic db USING (instrument_id)
LEFT JOIN latest_fina f USING (instrument_id)
LEFT JOIN latest_moneyflow mf USING (instrument_id)
LEFT JOIN latest_lhb lhb USING (instrument_id)
LEFT JOIN latest_hk_hold hk USING (instrument_id)
LEFT JOIN latest_holder h USING (instrument_id)
LEFT JOIN latest_pledge p USING (instrument_id)
LEFT JOIN daily_5d d5 USING (instrument_id)
LEFT JOIN daily_20d d20 USING (instrument_id)
LEFT JOIN daily_60d d60 USING (instrument_id);

COMMENT ON VIEW serving.v_cend_stock_metrics IS
  'C 端个股全维度（估值/盈利/成长/杠杆/流动性/股东/资金/技术面），每行 = 一个 instrument 最新快照';

-- ============================================================
-- V2: v_cend_market_overview —— 首页 5 tab 聚合（全市场）
-- 每行 = 单指标快照，列名 metric_key，值字符串 precision-safe
-- ============================================================
CREATE OR REPLACE VIEW serving.v_cend_market_overview AS
SELECT 'quote.last_close_avg'::text AS metric_key,
       (SELECT AVG(close) FROM dwd_stock_bar_daily WHERE trade_date = (SELECT MAX(trade_date) FROM dwd_stock_bar_daily))::text AS value_text,
       '元'::text AS unit,
       'daily'::text AS dataset,
       -- L215b：全市场 AVG 是跨行聚合，不是单行直取（口径见 c-end-metrics-catalog §1.4）。
       '派生'::text AS derivation
UNION ALL
-- L215（2026-12-14）口径统一：C 端「涨停/跌停家数」一律排除 ST / *ST 并显式披露排除数
-- （BRD MKT-04「ST 排除并显式列 excluded_st」；docs/design/c-end-h5-v2.md:76「不静默过滤」）。
-- 同一交易日在首页概览、涨跌停页（v_cend_limit_ladder_market）必须给出同一个数字，
-- 否则 61 vs 57 这种跨页差异会被当成 bug。
SELECT 'quote.limit_up_count',
       (SELECT count(*)
          FROM dwd_daily_basic b
          LEFT JOIN dim_instrument i USING (instrument_id)
         WHERE b.trade_date = (SELECT MAX(trade_date) FROM dwd_daily_basic)
           AND b.limit_status::numeric IN (2, 3)
           AND NOT COALESCE(i.name ~ '(^|\*)ST', false))::text,
       '家', 'daily_basic', '派生'
UNION ALL
SELECT 'quote.limit_down_count',
       (SELECT count(*)
          FROM dwd_daily_basic b
          LEFT JOIN dim_instrument i USING (instrument_id)
         WHERE b.trade_date = (SELECT MAX(trade_date) FROM dwd_daily_basic)
           AND b.limit_status::numeric IN (5, 6)
           AND NOT COALESCE(i.name ~ '(^|\*)ST', false))::text,
       '家', 'daily_basic', '派生'
UNION ALL
SELECT 'quote.limit_st_excluded_count',
       (SELECT count(*)
          FROM dwd_daily_basic b
          LEFT JOIN dim_instrument i USING (instrument_id)
         WHERE b.trade_date = (SELECT MAX(trade_date) FROM dwd_daily_basic)
           AND b.limit_status::numeric IN (2, 3, 5, 6)
           AND COALESCE(i.name ~ '(^|\*)ST', false))::text,
       '家', 'daily_basic', '派生'
UNION ALL
SELECT 'flow.net_inflow_total',
       (SELECT SUM(net_inflow_amount) FROM dwd_moneyflow WHERE trade_date = (SELECT MAX(trade_date) FROM dwd_moneyflow))::text,
       -- L215b：全市场 SUM 聚合 → 派生（原先误标 '直取'）。
       '元', 'moneyflow', '派生'
UNION ALL
SELECT 'flow.margin_financing_balance',
       -- L215（2026-12-14）覆盖完整性守卫：dwd_margin 按交易所（SSE/SZSE/BSE，见
       -- warehouse/dwd/schema.sql 的 CHECK 约束）逐日披露。生产实测 2026-12-11 的 ODS 原始
       -- 响应只有 SSE 一行（源端未出 SZSE/BSE），SUM 只加一个所 → 1.15 万亿，比前一日三所
       -- 合计（2.21 万亿）凭空少 1.05 万亿。宁可 NULL（未知不表态，同 H4 口径）也不出失真值。
       (SELECT CASE WHEN COUNT(DISTINCT exchange) < 3 THEN NULL
                    ELSE SUM(financing_balance) END
          FROM dwd_margin
         WHERE trade_date = (SELECT MAX(trade_date) FROM dwd_margin))::text,
       -- L215b：本指标是跨交易所 SUM + 覆盖守卫的派生值，不是单行直取；
       -- 原先标 '直取' 会让「数据来源/派生标记」失真（页面显示「margin · 直取」）。
       '元', 'margin', '派生'
UNION ALL
SELECT 'flow.lhb_net_total',
       (SELECT SUM(lhb_net_amount) FROM dwd_top_list WHERE trade_date = (SELECT MAX(trade_date) FROM dwd_top_list))::text,
       -- L215b：全市场 SUM 聚合 → 派生（原先误标 '直取'）。
       '元', 'top_list', '派生'
UNION ALL
SELECT 'fundamental.pe_ttm_median',
       (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY pe_ttm) FROM dwd_daily_basic WHERE trade_date = (SELECT MAX(trade_date) FROM dwd_daily_basic) AND pe_ttm > 0)::text,
       '倍', 'daily_basic', '派生'
UNION ALL
SELECT 'fundamental.pb_median',
       (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY pb) FROM dwd_daily_basic WHERE trade_date = (SELECT MAX(trade_date) FROM dwd_daily_basic) AND pb > 0)::text,
       '倍', 'daily_basic', '派生'
UNION ALL
SELECT 'fundamental.dividend_yield_ttm_avg',
       (SELECT AVG(dividend_yield_ttm_pct) FROM dwd_daily_basic WHERE trade_date = (SELECT MAX(trade_date) FROM dwd_daily_basic))::text,
       '%', 'daily_basic', '派生'
UNION ALL
SELECT 'fundamental.total_mv_sum',
       (SELECT SUM(total_market_value) FROM dwd_daily_basic WHERE trade_date = (SELECT MAX(trade_date) FROM dwd_daily_basic))::text,
       '元', 'daily_basic', '派生'
UNION ALL
-- L215d（2026-12-14）空源守卫：dwd_dc_index 无数据时不能把 count(*) 的 0 当结论。
-- 「上涨板块 0 家」与「没有板块数据」在读数上是相反的含义（前者说全跌，后者说不表态），
-- 与 margin 覆盖守卫同一条口径（H4：NULL=未知不表态）。
SELECT 'sector.board_up_count',
       (SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM dwd_dc_index) THEN NULL
                    ELSE count(*) FILTER (WHERE pct_change > 0) END
          FROM dwd_dc_index
         WHERE trade_date = (SELECT MAX(trade_date) FROM dwd_dc_index))::text,
       '家', 'dc_index', '派生'
UNION ALL
SELECT 'sector.board_down_count',
       (SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM dwd_dc_index) THEN NULL
                    ELSE count(*) FILTER (WHERE pct_change < 0) END
          FROM dwd_dc_index
         WHERE trade_date = (SELECT MAX(trade_date) FROM dwd_dc_index))::text,
       '家', 'dc_index', '派生'
UNION ALL
SELECT 'sector.board_turnover_avg',
       (SELECT AVG(turnover_rate) FROM dwd_dc_index WHERE trade_date = (SELECT MAX(trade_date) FROM dwd_dc_index))::text,
       '%', 'dc_index', '派生'
UNION ALL
SELECT 'index.shcomp_pct_change',
       (SELECT pct_change_pct FROM dwd_index_daily WHERE instrument_id = 'SSE:000001' ORDER BY trade_date DESC LIMIT 1)::text,
       '%', 'index_daily', '直取'
UNION ALL
SELECT 'index.szcomp_pct_change',
       (SELECT pct_change_pct FROM dwd_index_daily WHERE instrument_id = 'SZSE:399001' ORDER BY trade_date DESC LIMIT 1)::text,
       '%', 'index_daily', '直取'
UNION ALL
SELECT 'index.chinext_pct_change',
       (SELECT pct_change_pct FROM dwd_index_daily WHERE instrument_id = 'SZSE:399006' ORDER BY trade_date DESC LIMIT 1)::text,
       '%', 'index_daily', '直取'
UNION ALL
SELECT 'research.fund_nav_count',
       -- L215d：空表 → NULL（「0 只基金」是结论，「没有基金数据」是未知，两者不能混）。
       (SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM dwd_research_fund_nav) THEN NULL
                    ELSE count(DISTINCT fund_code) END
          FROM dwd_research_fund_nav)::text,
       '只', 'fund_nav', '派生'
UNION ALL
-- L219（2026-12-14）空源守卫 + latest 语义修正：
--   1) 空源/全 NULL 时必须 NULL（未知不表态，同 L215d）。原标量子查询空表虽也返回 NULL，
--      但没有任何守卫锚，无法与「0 元」区分；显式 NOT EXISTS 让空源语义可测可审。
--   2) 原 ORDER BY ingested_at DESC 取的是「最后写入行」，回补旧交易日时会用旧结算价
--      覆盖最新结算价（ingest 时间 ≠ 业务时点）。改为按 trade_date DESC 取最新交易日，
--      再以 ingested_at DESC + futures_code 决胜，保证同批多行结果稳定。
--   3) WHERE settlement_price IS NOT NULL：最新交易日若结算价缺失，不得返回 NULL 行占位，
--      跳过该行取最近一个有值的交易日（空值不补 0，C10）。
SELECT 'research.fut_settle_latest',
       (SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM dwd_research_fut_settle) THEN NULL
                    ELSE settlement_price END
          FROM dwd_research_fut_settle
         WHERE settlement_price IS NOT NULL
         ORDER BY trade_date DESC, ingested_at DESC, futures_code
         LIMIT 1)::text,
       '元', 'fut_settle', '直取'
UNION ALL
SELECT 'research.hk_hold_total_ratio',
       (SELECT SUM(holding_ratio_pct) FROM dwd_hk_hold WHERE trade_date = (SELECT MAX(trade_date) FROM dwd_hk_hold))::text,
       '%', 'hk_hold', '派生';

COMMENT ON VIEW serving.v_cend_market_overview IS
  '首页多维度聚合（quote/flow/fundamental/sector/index/research 6 类指标，每行 = 一条 metric_key）';

-- ============================================================
-- V3: v_cend_limit_ladder —— 涨跌停梯队
-- 每行 = 一个涨跌停股的当日快照（含板块归属）
-- ============================================================
-- L213（2026-12-14）性能重写：原实现用 3 个 `DISTINCT ON (instrument_id) ... ORDER BY
-- instrument_id, trade_date DESC` 扫全历史（dwd_stk_limit 11.8 万行 + dwd_daily_basic 11.7 万行
-- + dwd_moneyflow 11.7 万行），生产实测 665ms，撞 services/market/src/plugin.ts 的
-- query_timeout=1000ms → /v1/c-end/limits 500。梯队语义只需要**最近一个有 daily_basic 的交易日**
-- 的快照，所以先用 market_day CTE 把扫描面收敛到单日（约 5600 行），再 join。
-- 实测：665ms → 22ms（LIMIT 100 排序）、59ms（count）。语义不变（同一交易日、同一映射）。
CREATE OR REPLACE VIEW serving.v_cend_limit_ladder AS
WITH market_day AS (
    -- 交易日基准取 dwd_daily_basic：它是梯队判定的唯一数据源（limit_status + 估值 + 市值），
    -- 且与 dwd_stk_limit 同源同步；用 stk_limit 的 MAX 会在两表错位时多出「有价无状态」的空行。
    SELECT MAX(trade_date) AS trade_date FROM dwd_daily_basic
),
today_limit AS (
    SELECT l.instrument_id, l.trade_date, l.previous_close, l.up_limit, l.down_limit,
           l.limit_pct, l.asset_type, l.exchange, l.as_of
    FROM dwd_stk_limit l JOIN market_day d ON l.trade_date = d.trade_date
    WHERE l.limit_pct IS NOT NULL
),
today_basic AS (
    SELECT b.instrument_id, b.trade_date, b.close, b.turnover_rate_pct, b.pe_ttm,
           b.total_market_value, 
           -- L212（2026-12-14）更正：limit_status 语义按 tushare 官方文档
           -- https://tushare.pro/document/2?doc_id=32
           --   0-平盘，1-上涨(不含涨停)，2-涨停(不含一字涨停)，3-一字涨停，
           --   4-下跌(不含跌停)，5-跌停(不含一字跌停)，6-一字跌停
           -- L202 旧注释「1=涨停 2=跌停 3=触及未封 4=正常 5=ST涨停 6=ST跌停」是臆造语义，已作废。
           -- 生产 PG 21 个交易日 117087 行交叉验证（join dwd_stk_limit + dwd_stock_bar_daily）：
           --   2.0/3.0 全部 close = up_limit（涨停，其中 3.0 为一字板 low=up_limit）；
           --   5.0/6.0 全部 close = down_limit（跌停，其中 6.0 为一字板 high=down_limit）；
           --   0/1/4 无一例 close 落在限价上 → 非涨跌停，不入梯队。
           -- 列是 text 但值形如 "1.0"（浮点字符串），必须走 numeric 再比。
           CASE
               WHEN limit_status IS NULL THEN NULL
               WHEN limit_status::numeric IN (2, 3) THEN 'U'
               WHEN limit_status::numeric IN (5, 6) THEN 'D'
               ELSE NULL
           END AS limit_status,
           b.as_of
    FROM dwd_daily_basic b JOIN market_day d ON b.trade_date = d.trade_date
    -- 只有 2/3/5/6 才可能进梯队，先过滤把 join 面从 5583 缩到 73 行。
    WHERE b.limit_status::numeric IN (2, 3, 5, 6)
),
today_mf AS (
    SELECT m.instrument_id, m.trade_date, m.net_inflow_amount, m.as_of
    FROM dwd_moneyflow m JOIN market_day d ON m.trade_date = d.trade_date
),
sector_of AS (
    SELECT DISTINCT ON (instrument_id)
           instrument_id, l1_name, l2_name, as_of
    FROM dwd_index_member_all
    WHERE out_date IS NULL
    ORDER BY instrument_id, snapshot_date DESC
)
SELECT
    l.instrument_id,
    i.name AS instrument_name,
    l.trade_date,
    l.up_limit,
    l.down_limit,
    l.limit_pct,
    l.exchange,
    b.close,
    b.turnover_rate_pct,
    b.pe_ttm,
    b.total_market_value,
    b.limit_status,
    CASE WHEN b.limit_status IN ('U','D') AND b.total_market_value > 0
         THEN b.close / b.total_market_value * 1e8 END AS seal_ratio_pct_hint,
    mf.net_inflow_amount,
    s.l1_name,
    s.l2_name,
    GREATEST(l.as_of, COALESCE(b.as_of, l.as_of)) AS as_of,
    GREATEST(0, EXTRACT(EPOCH FROM (now() - GREATEST(l.as_of, COALESCE(b.as_of, l.as_of)))) * 1000)::bigint AS staleness_ms
FROM today_limit l
-- INNER JOIN：只有当日 daily_basic 明确判为涨/跌停（2/3/5/6）的股票才进梯队；
-- LEFT JOIN + WHERE 语义等价，但 INNER 让优化器不必保留 5583 行再过滤。
JOIN today_basic b USING (instrument_id)
LEFT JOIN dim_instrument i USING (instrument_id)
LEFT JOIN today_mf mf USING (instrument_id)
LEFT JOIN sector_of s USING (instrument_id);

COMMENT ON VIEW serving.v_cend_limit_ladder IS
  '涨跌停梯队（每行 = 一只当前涨跌停股，含板块归属 + 主力资金）';

-- ============================================================
-- V3b: v_cend_limit_ladder_market —— 涨跌停梯队市场级汇总（H3 m02407 唯一允许形态）
-- 每行 = 一个交易日的一行汇总（本视图只产出最新交易日一行）
-- ============================================================
-- L215（2026-12-14）：C 端只允许市场级计数（H3 m02407），但最高连板与连板分布需要
-- 跨日 island 窗口、ST 排除需要 dim_instrument.name 判定 —— 这些前端聚合器都做不到，
-- 于是 /review/limits 长期显示「最高连板 —」「连板分布 当前无可统计样本」「已排除 0 家」。
-- 改法：把聚合下推到 serving 层，一次算完 5 个数：up/down 家数、ST 排除家数、
-- 最高连板、连板分布（jsonb 数组）。个股行仍由 v_cend_limit_ladder 提供（内部评测用），
-- C 端页面只读本视图。
--
-- 口径：
--  - 涨停 = limit_status::numeric IN (2, 3)（2=涨停 3=一字涨停，tushare 官方文档 doc_id=32，L212 更正）；
--  - 跌停 = IN (5, 6)；
--  - ST / *ST 按 dim_instrument.name 正则排除，且排除数显式输出（stExcludedCount，不静默过滤）；
--  - 连板 = 交易日历相邻（day_idx+1）的连续涨停天数（island 技法，与
--    v_cend_theme_sentiment_market 的 max_limit_streak 同算法，L214 先过滤后开窗）；
--  - 最高连板只统计未被 ST 排除的标的（ST 连板不进 C 端展示）。
-- 性能：limit_up_base 先 WHERE 过滤再开窗（~1900 行），不扫 11.7 万行全历史（同 L214）。
CREATE OR REPLACE VIEW serving.v_cend_limit_ladder_market AS
WITH market_day AS (
    SELECT MAX(trade_date) AS trade_date FROM dwd_daily_basic
),
calendar AS (
    SELECT trade_date,
           ROW_NUMBER() OVER (ORDER BY trade_date) AS day_idx
    FROM (SELECT DISTINCT trade_date FROM dwd_daily_basic) d
),
limit_up_base AS (
    SELECT b.instrument_id,
           c.trade_date,
           c.day_idx,
           LAG(c.day_idx) OVER w AS prev_idx
    FROM dwd_daily_basic b
    JOIN calendar c ON c.trade_date = b.trade_date
    WHERE b.limit_status::numeric IN (2, 3)
    WINDOW w AS (PARTITION BY b.instrument_id ORDER BY c.day_idx)
),
runs AS (
    SELECT instrument_id,
           trade_date,
           SUM(CASE WHEN day_idx = prev_idx + 1 THEN 0 ELSE 1 END)
               OVER (PARTITION BY instrument_id ORDER BY day_idx
                     ROWS UNBOUNDED PRECEDING) AS run_id
    FROM limit_up_base
),
streak AS (
    SELECT instrument_id,
           trade_date,
           COUNT(*) OVER (PARTITION BY instrument_id, run_id) AS streak_days
    FROM runs
),
today AS (
    SELECT b.instrument_id,
           b.trade_date,
           b.limit_status::numeric AS limit_code,
           b.as_of,
           COALESCE(i.name ~ '(^|\*)ST', false) AS is_st
    FROM dwd_daily_basic b
    JOIN market_day d ON b.trade_date = d.trade_date
    LEFT JOIN dim_instrument i USING (instrument_id)
    WHERE b.limit_status::numeric IN (2, 3, 5, 6)
),
buckets AS (
    SELECT d.trade_date,
           jsonb_agg(jsonb_build_object('streak_days', t.streak_days,
                                        'instrument_count', t.instrument_count)
                     ORDER BY t.streak_days) AS streak_buckets
    FROM market_day d
    JOIN (
        SELECT s.trade_date, s.streak_days, COUNT(*)::int AS instrument_count
        FROM streak s
        JOIN today tt ON tt.instrument_id = s.instrument_id AND tt.trade_date = s.trade_date
        WHERE tt.limit_code IN (2, 3) AND NOT tt.is_st
        GROUP BY s.trade_date, s.streak_days
    ) t ON t.trade_date = d.trade_date
    GROUP BY d.trade_date
)
SELECT d.trade_date,
       (COUNT(*) FILTER (WHERE t.limit_code IN (2, 3) AND NOT t.is_st))::int AS up_count,
       (COUNT(*) FILTER (WHERE t.limit_code IN (5, 6) AND NOT t.is_st))::int AS down_count,
       (COUNT(*) FILTER (WHERE t.is_st))::int AS st_excluded_count,
       (MAX(s.streak_days) FILTER (WHERE t.limit_code IN (2, 3) AND NOT t.is_st))::int AS max_streak_days,
       COALESCE(b.streak_buckets, '[]'::jsonb) AS streak_buckets,
       MAX(t.as_of) AS as_of,
       GREATEST(0, EXTRACT(EPOCH FROM (now() - MAX(t.as_of))) * 1000)::bigint AS staleness_ms
FROM market_day d
JOIN today t ON true
LEFT JOIN streak s ON s.instrument_id = t.instrument_id AND s.trade_date = d.trade_date
LEFT JOIN buckets b ON b.trade_date = d.trade_date
GROUP BY d.trade_date, b.streak_buckets;

COMMENT ON VIEW serving.v_cend_limit_ladder_market IS
  '涨跌停梯队市场级汇总（单交易日一行）：涨停/跌停家数（已排除 ST）+ ST 排除家数 + 最高连板 + 连板分布（H3 m02407 C 端唯一允许形态）';

-- ============================================================
-- V4: v_cend_portfolio_metrics —— 自选组合复盘（占位：等 watchlist API）
-- 设计：消费方 join watchlist.instrument_id 与 v_cend_stock_metrics
-- 本视图先导出 instrument_id -> watchlist_metrics 一行；实际组合 = join watchlist 表
-- ============================================================
CREATE OR REPLACE VIEW serving.v_cend_portfolio_metrics AS
SELECT * FROM serving.v_cend_stock_metrics;

COMMENT ON VIEW serving.v_cend_portfolio_metrics IS
  '组合复盘基础（= v_cend_stock_metrics 的别名，消费方 join watchlist.instrument_id 后聚合）';
