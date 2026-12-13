/**
 * limitLadderAggregate unit tests (C-end limit-ladder wiring).
 *
 * L215 起前端不再聚合个股行：直接消费 /v1/c-end/limits/summary 的市场级汇总
 * （serving.v_cend_limit_ladder_market 单行：ST 已排除 + 连板 island 窗口已算好）。
 *
 * Covers fail-closed on unknown time / unknown counts, ST excluded count pass-through,
 * streak buckets mapping + ordering, and provisional caliber pinning.
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import type { LimitLadderSummary } from '../src/data/cEndMetricsGateway.ts';
import {
  LIMIT_LADDER_CALIBER_VERSION,
  ladderFromSummary,
} from '../src/data/limitLadderAggregate.ts';

function summary(overrides: Partial<LimitLadderSummary> = {}): LimitLadderSummary {
  return {
    trade_date: '2026-12-11',
    up_count: 57,
    down_count: 6,
    st_excluded_count: 10,
    max_streak_days: 5,
    streak_buckets: [
      { streak_days: 1, instrument_count: 42 },
      { streak_days: 2, instrument_count: 11 },
      { streak_days: 3, instrument_count: 3 },
      { streak_days: 5, instrument_count: 1 },
    ],
    as_of: '2026-12-11T07:00:00+00:00',
    ...overrides,
  };
}

test('ladderFromSummary returns null for a missing summary (no 0-substitute)', () => {
  assert.equal(ladderFromSummary(null), null);
});

test('ladderFromSummary returns null when as_of is unknown (no unnamed-time render)', () => {
  assert.equal(ladderFromSummary(summary({ as_of: null })), null);
  assert.equal(ladderFromSummary(summary({ as_of: '' })), null);
});

test('ladderFromSummary returns null when a core count is unknown', () => {
  assert.equal(ladderFromSummary(summary({ up_count: null })), null);
  assert.equal(ladderFromSummary(summary({ down_count: null })), null);
  assert.equal(ladderFromSummary(summary({ st_excluded_count: null })), null);
});

test('maps ST-excluded counts and streak buckets straight from serving layer', () => {
  const ladder = ladderFromSummary(summary());
  assert.ok(ladder);
  // up/down 已是排除 ST 后的家数（serving 层算好，前端不得再减）
  assert.equal(ladder?.upCount, 57);
  assert.equal(ladder?.downCount, 6);
  // ST 排除数显式披露（BRD MKT-04：不静默过滤）
  assert.equal(ladder?.stExcludedCount, 10);
  assert.equal(ladder?.maxStreakDays, 5);
  assert.deepEqual(ladder?.streakBuckets, [
    { streakDays: 1, count: 42 },
    { streakDays: 2, count: 11 },
    { streakDays: 3, count: 3 },
    { streakDays: 5, count: 1 },
  ]);
  assert.equal(ladder?.source.asOf, '2026-12-11T07:00:00+00:00');
  assert.equal(ladder?.demo, false);
});

test('sorts streak buckets ascending and drops malformed entries', () => {
  const ladder = ladderFromSummary(
    summary({
      streak_buckets: [
        { streak_days: 3, instrument_count: 3 },
        { streak_days: 1, instrument_count: 42 },
        // 0 板不是连板档位；计数 0 不渲染
        { streak_days: 0, instrument_count: 9 },
        { streak_days: 2, instrument_count: 0 },
      ],
    }),
  );
  assert.deepEqual(ladder?.streakBuckets, [
    { streakDays: 1, count: 42 },
    { streakDays: 3, count: 3 },
  ]);
});

test('null max_streak / missing buckets degrade to no-streak, not 0', () => {
  const ladder = ladderFromSummary(
    summary({ max_streak_days: null, streak_buckets: null }),
  );
  assert.equal(ladder?.maxStreakDays, null);
  assert.deepEqual(ladder?.streakBuckets, []);
});

test('is provisional: caliber version pinned', () => {
  const ladder = ladderFromSummary(summary());
  assert.equal(ladder?.provisional, true);
  assert.equal(ladder?.caliberVersion, LIMIT_LADDER_CALIBER_VERSION);
  assert.equal(LIMIT_LADDER_CALIBER_VERSION, 'c-end-limits-v2.provisional');
});
