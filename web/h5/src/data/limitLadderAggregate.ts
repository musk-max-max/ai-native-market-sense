/**
 * C 端涨跌停市场级汇总（H3 m02407 唯一允许形态）。
 *
 * L215（2026-12-14）改口径：市场级计数不再由前端对个股行聚合，而是直接消费
 * /v1/c-end/limits/summary（serving.v_cend_limit_ladder_market 单行汇总）。
 *
 * WHY 下推：旧实现在前端聚合 per-instrument 行，三件事在前端结构上做不到 ——
 *  - maxStreakDays 需要跨日连板 island 窗口（行集只有单日）；
 *  - streakBuckets 同上；
 *  - ST / *ST 排除需要 instrument name，C 端行契约刻意不带 name（H3 排序榜禁区）。
 * 结果页面长期显示「最高连板 —」「连板分布 当前无可统计样本」「已排除 0 家」。
 *
 * 口径边界：
 *  - up/down 已由 serving 层排除 ST / *ST，stExcludedCount 为显式排除数（BRD MKT-04）；
 *  - as_of 缺失（数据时点不明）→ 返回 null，页面转 empty，禁渲染无名时点数据；
 *  - 关键计数为 null（服务端未知）→ 返回 null，不用 0 冒充。
 */
import type { LimitLadder, LimitStreakBucket } from './ai/types';
import type { LimitLadderSummary } from './cEndMetricsGateway';

/** 当前聚合器口径版本（provisional）；调整口径必须 bump。 */
export const LIMIT_LADDER_CALIBER_VERSION = 'c-end-limits-v2.provisional';

function toBuckets(summary: LimitLadderSummary): readonly LimitStreakBucket[] {
  const raw = summary.streak_buckets;
  if (!Array.isArray(raw)) return [];
  const buckets: LimitStreakBucket[] = [];
  for (const bucket of raw) {
    const streakDays = bucket.streak_days;
    const count = bucket.instrument_count;
    if (typeof streakDays !== 'number' || typeof count !== 'number') continue;
    if (streakDays < 1 || count < 1) continue;
    buckets.push({ streakDays, count });
  }
  return buckets.sort((a, b) => a.streakDays - b.streakDays);
}

export function ladderFromSummary(summary: LimitLadderSummary | null): LimitLadder | null {
  if (summary === null) return null;
  const { up_count: upCount, down_count: downCount, st_excluded_count: stExcludedCount } = summary;
  const asOf = summary.as_of;
  // 数据时点不明 / 计数未知 → 不渲染（H3：不用 0 冒充、不给无名时点数据）。
  if (typeof asOf !== 'string' || asOf === '') return null;
  if (typeof upCount !== 'number' || typeof downCount !== 'number') return null;
  if (typeof stExcludedCount !== 'number') return null;
  return {
    upCount,
    downCount,
    maxStreakDays: typeof summary.max_streak_days === 'number' ? summary.max_streak_days : null,
    streakBuckets: toBuckets(summary),
    stExcludedCount,
    caliberVersion: LIMIT_LADDER_CALIBER_VERSION,
    provisional: true,
    source: {
      source: 'platform_eod',
      asOf,
      stalenessMs: 0,
    },
    demo: false,
  };
}
