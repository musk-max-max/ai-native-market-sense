/**
 * P1a 主题视图（M1a T1/T2/T3，A3 2026-11-18）。
 *
 * 与 warehouse/serving/c-end-metrics.sql（P0 五视图）分离：本文件只放 v_cend_theme_*
 * 系列视图（约束：不混入 c-end-metrics.sql）。
 *
 * 红线：
 *  ① 财报可见时点 = announced_at，禁按 report_end_date 做 as-of join（H4 防未来函数，
 *    warehouse/dwd/schema.sql 的 dwd_fina_indicator 表注释同口径）；
 *  ② 只读 DWD canonical 列，不暴露上游非 canonical 源字段（红线①守门见
 *    services/market/test/c-end-themes.test.ts 的静态 SQL 断言）；
 *  ③ 个股级不暴露涨跌停梯队明细表（dwd_stk_limit 不进主题视图；市场级家数由 T3 视图
 *    按 dwd_daily_basic.limit_status 聚合，底座 L202b/L203 口径）。
 * 幂等：CREATE SCHEMA IF NOT EXISTS serving + CREATE OR REPLACE VIEW。
 * 应用点：与 c-end-metrics.sql 相同（infra/ops/ecs-deploy-c-end.sh、
 * services/ingest/scripts/production-sync.sh —— 非 A3 owns 域，完工报告交 L0 补）。
 */

CREATE SCHEMA IF NOT EXISTS serving;

-- ============================================================
-- T1 fin-health：个股财务健康（近 8 季，季频）
-- 每行 = 一个已披露季度；窗口按 announced_at DESC 取最新 8 条（视图内 rn<=8 截断，
-- 消费方仍按 as_of DESC 读取）。
-- 数据源：dwd_fina_indicator（主）+ dwd_research_income（营收/利润/basic_eps，期对期
-- LEFT JOIN，带 H4 可见时点守卫：income 行只有不晚于本行可见时点披露才并入）。
-- ============================================================
CREATE OR REPLACE VIEW serving.v_cend_theme_fin_health AS
WITH fina AS (
    SELECT instrument_id,
           report_end_date,
           announced_at,
           roe,
           or_yoy_pct,
           debt_to_assets,
           netprofit_yoy_pct,
           grossprofit_margin,
           netprofit_margin,
           current_ratio,
           ROW_NUMBER() OVER (
               PARTITION BY instrument_id
               ORDER BY announced_at DESC NULLS LAST, report_end_date DESC
           ) AS rn
    FROM dwd_fina_indicator
),
income AS (
    SELECT instrument_id,
           report_end_date,
           announced_at AS income_announced_at,
           total_revenue,
           net_profit,
           net_profit_parent,
           basic_eps
    FROM dwd_research_income
)
SELECT f.instrument_id,
       -- 可见时点：财报公告日（date → +08:00 零点的 timestamptz）；as-of 判断只用 announced_at（H4）
       ((f.announced_at)::timestamp AT TIME ZONE 'Asia/Shanghai') AS as_of,
       f.report_end_date AS period,
       f.roe,
       f.or_yoy_pct,
       f.debt_to_assets,
       f.netprofit_yoy_pct,
       f.grossprofit_margin,
       f.netprofit_margin,
       f.current_ratio,
       i.total_revenue,
       i.net_profit,
       i.net_profit_parent,
       i.basic_eps,
       GREATEST(
           0,
           EXTRACT(EPOCH FROM (now() - ((f.announced_at)::timestamp AT TIME ZONE 'Asia/Shanghai'))) * 1000
       )::bigint AS staleness_ms
FROM fina f
LEFT JOIN income i
       ON i.instrument_id = f.instrument_id
      AND i.report_end_date = f.report_end_date
      -- H4 防未来函数：income 行晚于本行可见时点（fina.announced_at）披露的一律不并入 → NULL
      AND i.income_announced_at IS NOT NULL
      AND i.income_announced_at <= f.announced_at
WHERE f.rn <= 8;

COMMENT ON VIEW serving.v_cend_theme_fin_health IS
  'P1a T1 个股财务健康近 8 季（可见时点=announced_at，H4 禁 report_end_date as-of join；收入侧 income 并入带 announced_at <= fina.announced_at 守卫）';

-- ============================================================
-- T2 valuation-price：个股估值行情（近 1 年 / 近 3 年，日频）
-- 行 = 一个交易日：close 以 dwd_stock_bar_daily 为价格真源，pe_ttm / pb /
-- turnover_rate_pct 来自 dwd_daily_basic（LEFT JOIN，缺估值行时留 NULL 不丢价格行）。
-- 窗口（1y=250、3y=750 交易日）与分位在消费方（services/market 仓储 SQL）按 range
-- 参数执行；视图只出该标的全序列（与其它 v_cend_* 视图一致，不做行数截断）。
-- ============================================================
CREATE OR REPLACE VIEW serving.v_cend_theme_valuation_price AS
SELECT bar.instrument_id,
       bar.trade_date,
       basic.pe_ttm,
       basic.pb,
       bar.close,
       basic.turnover_rate_pct
FROM dwd_stock_bar_daily bar
LEFT JOIN dwd_daily_basic basic
       ON basic.instrument_id = bar.instrument_id
      AND basic.trade_date = bar.trade_date;

COMMENT ON VIEW serving.v_cend_theme_valuation_price IS
  'P1a T2 个股估值行情日序列（价格真源 dwd_stock_bar_daily，估值/换手 dwd_daily_basic；窗口与分位按 range 在消费方 SQL 计算）';

-- ============================================================
-- T3 money-sentiment（市场级）：情绪四件套 + 资金面（日粒度，近 30 日窗口在消费方）
-- 每行 = 一个交易日；最终输出只按 trade_date 聚合、无个股行（H3 m02407 红线：
-- 市场级汇总计数，禁个股梯队明细）。
-- 四件套底座 = dwd_daily_basic.limit_status（L212 更正口径：2/3=涨停[含一字]、5/6=跌停[含一字]；
-- 语义按 tushare 官方文档 https://tushare.pro/document/2?doc_id=32：0-平盘 1-上涨 2-涨停 3-一字涨停
-- 4-下跌 5-跌停 6-一字跌停。L202b/L203 的「1/5=涨停、2/6=跌停」是臆造语义，已作废），
-- 最高连板数 = 窗口函数按交易日相邻算 streak：全局交易日历 day_idx 相邻（+1）且
-- limit-up 连续才延续 run，停牌/断档即新开 run（island 技法：SUM(new_run) 累积分组）。
-- 涨跌家数 = dwd_stock_bar_daily close vs prev_close（prev_close NULL 首日不计入）；
-- 资金面 = dwd_moneyflow 全市场净流入合计 + dwd_margin 三交易所（SSE/SZSE/BSE）融资余额合计
-- （与 c-end-metrics.sql L203 同口径；L215 起三所未齐当日置 NULL，不用部分合计冒充全市场）。
-- L214（2026-12-14）性能：连板窗口原先对全历史 11.7 万行开窗（external merge sort
-- 4832kB，实测 2028ms，撞 query_timeout=1000ms → 端点间歇 500）。改为 limit_up_base
-- 先 WHERE limit_status IN (2,3) 再开窗（~1900 行），实测 190-252ms；输出经生产
-- 21 个交易日逐行 diff 验证与旧实现完全一致。
-- L221（2026-12-15）性能：day_limits 改为只扫涨跌停行（2/3/5/6）再按 calendar 保底，
-- 消除对 11.7 万行 daily_basic 的全表聚合；day_bars / day_flow 走覆盖索引
-- （trade_date, prev_close, close）/（trade_date, net_inflow_amount）index-only scan。
-- 输出仍以生产 21 个交易日基线逐行 diff 验证与旧实现完全一致。
-- ============================================================
CREATE OR REPLACE VIEW serving.v_cend_theme_sentiment_market AS
WITH calendar AS (
    SELECT trade_date,
           ROW_NUMBER() OVER (ORDER BY trade_date) AS day_idx
    FROM (SELECT DISTINCT trade_date FROM dwd_daily_basic) d
),
limit_up_base AS (
    -- L214：只保留涨停行再开窗口。streak 只由「涨停日是否连续」决定——非涨停行在
    -- 旧实现里唯一作用是打断 run（is_up=false → run_id+1），本身不产出 run_len，
    -- 所以先过滤再把 117083 行降到 ~1900 行，结果集逐行等价。
    -- L215：ST / *ST 不进入 C 端连板统计（与 day_limits 同口径，ST 连板不展示）。
    SELECT b.instrument_id,
           c.trade_date,
           c.day_idx,
           LAG(c.day_idx) OVER w AS prev_idx
    FROM dwd_daily_basic b
    JOIN calendar c ON c.trade_date = b.trade_date
    LEFT JOIN dim_instrument i USING (instrument_id)
    WHERE b.limit_status::numeric IN (2, 3)
      AND NOT COALESCE(i.name ~ '(^|\*)ST', false)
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
streaks AS (
    SELECT trade_date,
           MAX(run_len) AS max_limit_streak
    FROM (
        SELECT trade_date,
               COUNT(*) OVER (PARTITION BY instrument_id, run_id) AS run_len
        FROM runs
    ) s
    GROUP BY trade_date
),
day_limits AS (
    -- L215（2026-12-14）口径统一：市场级涨停/跌停家数与首页概览（c-end-metrics.sql 的
    -- quote.limit_up_count / quote.limit_down_count）以及涨跌停页（v_cend_limit_ladder_market）
    -- 一律排除 ST / *ST。同一交易日三页必须同数字（61 vs 57 的跨页差异会被当 bug）。
    -- 排除数由概览的 quote.limit_st_excluded_count 显式披露，此处不静默过滤。
    -- L221（2026-12-15）性能：只对涨跌停行（limit_status::numeric IN (2,3,5,6)，约 2.5k 行）
    -- 过滤+计数，再用 calendar LEFT JOIN 保底补 0/0；旧实现对全量 11.7 万行 daily_basic 聚合
    -- （实测 128ms / 全表扫 57MB）。非 2/3/5/6 行对两个 FILTER 计数贡献恒为 0，逐日结果等价
    -- （仅当某交易日全市场每一行都是 ST 时旧版无该日、新版 0/0；生产不可能出现）。
    SELECT c.trade_date,
           COALESCE(l.limit_up_count, 0) AS limit_up_count,
           COALESCE(l.limit_down_count, 0) AS limit_down_count
    FROM calendar c
    LEFT JOIN (
        SELECT b.trade_date,
               COUNT(*) FILTER (WHERE b.limit_status::numeric IN (2, 3)) AS limit_up_count,
               COUNT(*) FILTER (WHERE b.limit_status::numeric IN (5, 6)) AS limit_down_count
        FROM dwd_daily_basic b
        LEFT JOIN dim_instrument i USING (instrument_id)
        WHERE b.limit_status::numeric IN (2, 3, 5, 6)
          AND NOT COALESCE(i.name ~ '(^|\*)ST', false)
        GROUP BY b.trade_date
    ) l ON l.trade_date = c.trade_date
),
day_bars AS (
    SELECT trade_date,
           COUNT(*) FILTER (WHERE prev_close IS NOT NULL AND close > prev_close) AS advancers,
           COUNT(*) FILTER (WHERE prev_close IS NOT NULL AND close < prev_close) AS decliners
    FROM dwd_stock_bar_daily
    GROUP BY trade_date
),
day_flow AS (
    SELECT trade_date,
           SUM(net_inflow_amount) AS moneyflow_net_inflow_total
    FROM dwd_moneyflow
    GROUP BY trade_date
),
day_margin AS (
    -- L215（2026-12-14）覆盖完整性守卫：dwd_margin 按交易所（SSE/SZSE/BSE）逐日披露，
    -- 三所齐全才算当日全市场融资余额。生产实测 2026-12-11 源端只回了 SSE 一行，
    -- 直接 SUM 会让当日序列凭空掉 1.05 万亿（1.15 vs 2.21 万亿）→ 前端「最新融资余额」失真。
    -- 覆盖不足 3 所 → NULL（未知不表态，同 H4 口径），不用部分合计冒充全市场。
    SELECT trade_date,
           CASE WHEN COUNT(DISTINCT exchange) < 3 THEN NULL
                ELSE SUM(financing_balance) END AS margin_financing_balance
    FROM dwd_margin
    GROUP BY trade_date
)
SELECT l.trade_date,
       l.limit_up_count,
       l.limit_down_count,
       b.advancers,
       b.decliners,
       CASE WHEN COALESCE(b.decliners, 0) = 0 THEN NULL
            ELSE ROUND(b.advancers::numeric / b.decliners, 4)
       END AS adv_dec_ratio,
       s.max_limit_streak,
       f.moneyflow_net_inflow_total,
       m.margin_financing_balance
FROM day_limits l
LEFT JOIN day_bars b USING (trade_date)
LEFT JOIN streaks s USING (trade_date)
LEFT JOIN day_flow f USING (trade_date)
LEFT JOIN day_margin m USING (trade_date);

COMMENT ON VIEW serving.v_cend_theme_sentiment_market IS
  'P1a T3 市场级资金与情绪日序列（涨停/跌停家数+涨跌家数比+最高连板数[limit_status streak 按交易日相邻]+全市场净流入+两融融资余额；只市场级汇总，H3 m02407；limit_status 口径 L212：2/3=涨停 5/6=跌停）';

-- ============================================================
-- T3 money-sentiment（个股级，近 30 日窗口在消费方）
-- 每行 = 该股一个有数据的交易日（moneyflow / top_list / top_inst / 个股融资 任一）。
-- H3 m02407 红线：本视图不含任何涨跌停/梯队列（limit_status、dwd_stk_limit 禁入，
-- 静态守门见 services/market/test/c-end-themes.test.ts）。
-- 数据源：dwd_moneyflow 主力净流入（可负，NULL 不补 0）+ dwd_top_list 上榜净额
-- （同股同日多 reason 重复行，MAX 去重）+ dwd_top_inst 机构席位净买入合计 + 
-- dwd_research_margin_detail 个股融资余额（dwd_margin 是交易所级 PK(exchange,trade_date)，
-- 个股级不可用——口径更正见 A3 完工报告）。
-- ============================================================
CREATE OR REPLACE VIEW serving.v_cend_theme_sentiment_stock AS
WITH days AS (
    SELECT instrument_id, trade_date FROM dwd_moneyflow
    UNION
    SELECT instrument_id, trade_date FROM dwd_top_list
    UNION
    SELECT instrument_id, trade_date FROM dwd_top_inst
    UNION
    SELECT instrument_id, trade_date FROM dwd_research_margin_detail
),
lhb AS (
    SELECT instrument_id, trade_date, MAX(lhb_net_amount) AS lhb_net_amount
    FROM dwd_top_list
    GROUP BY instrument_id, trade_date
),
inst AS (
    SELECT instrument_id, trade_date, SUM(net_buy_amount) AS inst_net_buy_amount
    FROM dwd_top_inst
    GROUP BY instrument_id, trade_date
)
SELECT d.instrument_id,
       d.trade_date,
       mf.net_inflow_amount,
       lhb.lhb_net_amount,
       inst.inst_net_buy_amount,
       md.financing_balance
FROM days d
LEFT JOIN dwd_moneyflow mf
       ON mf.instrument_id = d.instrument_id AND mf.trade_date = d.trade_date
LEFT JOIN lhb
       ON lhb.instrument_id = d.instrument_id AND lhb.trade_date = d.trade_date
LEFT JOIN inst
       ON inst.instrument_id = d.instrument_id AND inst.trade_date = d.trade_date
LEFT JOIN dwd_research_margin_detail md
       ON md.instrument_id = d.instrument_id AND md.trade_date = d.trade_date;

COMMENT ON VIEW serving.v_cend_theme_sentiment_stock IS
  'P1a T3 个股资金与情绪日序列（主力净流入+龙虎榜净额+机构席位净买+个股融资余额；无涨跌停列，H3 m02407；窗口与汇总在消费方 SQL）';

