/**
 * 数据中台/多维度概览的「派生 · 直取」标记测试（L215 修复）。
 *
 * 缺陷背景：serving.v_cend_market_overview 的 derivation 列存的就是展示文案本身
 * （'直取' / '派生'，见 warehouse/serving/c-end-metrics.sql），前端此前却拿英文
 * 'derived' 做比较 → **所有派生指标都被标成「直取」**。派生标记失真违反
 * 「不隐藏数据链路 / 每处行情都标注来源」的口径要求，且属于静默错误（页面不报错）。
 *
 * 这里钉死两点：直取/英文别名 → 直取；其余（含 null、未知值）→ 派生（宁可多标派生，
 * 不可把派生说成直取）。
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { copy, derivationLabel } from '../src/lib/copy.ts';

test('derivation=直取 → 直取', () => {
  assert.equal(derivationLabel(copy.metrics.direct), copy.metrics.direct);
});

test('derivation=direct（英文别名）→ 直取', () => {
  assert.equal(derivationLabel('direct'), copy.metrics.direct);
});

test('derivation=派生 → 派生（不得退化为直取）', () => {
  assert.equal(derivationLabel(copy.metrics.derived), copy.metrics.derived);
});

test('derivation=derived（英文别名）→ 派生', () => {
  assert.equal(derivationLabel('derived'), copy.metrics.derived);
});

test('derivation 缺失或未知 → 派生（fail-closed，不把未知说成直取）', () => {
  assert.equal(derivationLabel(null), copy.metrics.derived);
  assert.equal(derivationLabel(''), copy.metrics.derived);
  assert.equal(derivationLabel('something-else'), copy.metrics.derived);
});
