/**
 * limitStatus 编码归一单测（L212）。
 *
 * 背景：StockMetricsPage 原先把 dwd_daily_basic.limit_status 原样渲染，
 * 用户会看到 "1.0" 这种 tushare 数字编码。
 *
 * 官方语义（tushare daily_basic）：0-平盘 1-上涨 2-涨停 3-一字涨停 4-下跌 5-跌停 6-一字跌停。
 * PG 里是 text 列、值形如 "1.0"，所以必须走 Number() 而非字符串相等。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { limitStatusKey, type LimitStatusKey } from '../src/lib/limitStatus.ts';
import { copy } from '../src/lib/copy.ts';

test('maps every documented code to its key', () => {
  const expected: ReadonlyArray<readonly [string, LimitStatusKey]> = [
    ['0', 'flat'],
    ['1', 'up'],
    ['2', 'limitUp'],
    ['3', 'limitUpOneWord'],
    ['4', 'down'],
    ['5', 'limitDown'],
    ['6', 'limitDownOneWord'],
  ];
  for (const [code, key] of expected) {
    assert.equal(limitStatusKey(code), key, `code=${code}`);
  }
});

test('handles the float-string form produced by the text column', () => {
  assert.equal(limitStatusKey('1.0'), 'up');
  assert.equal(limitStatusKey('3.0'), 'limitUpOneWord');
  assert.equal(limitStatusKey('6.0'), 'limitDownOneWord');
  assert.equal(limitStatusKey('2.000'), 'limitUp');
});

test('every key resolves to a non-empty copy label that is not a raw number', () => {
  const labels = copy.metrics.limitStatus;
  for (const code of ['0', '1', '2', '3', '4', '5', '6']) {
    const label = labels[limitStatusKey(code)];
    assert.ok(typeof label === 'string' && label.length > 0, `code=${code} 文案为空`);
    assert.ok(!/^-?\d+(\.\d+)?$/.test(label), `code=${code} 文案仍是裸数字：${label}`);
  }
  // 七个正常态文案互不相同（不得把跌停映射成涨停或平盘）
  const normal = ['0', '1', '2', '3', '4', '5', '6'].map((c) => labels[limitStatusKey(c)]);
  assert.equal(new Set(normal).size, 7);
});

test('null / empty / unparsable / out-of-range fall back to unknown', () => {
  for (const value of [null, undefined, '', '   ', 'abc', 'NaN', '7', '9', '-1']) {
    assert.equal(limitStatusKey(value), 'unknown', `value=${String(value)}`);
  }
  assert.ok(copy.metrics.limitStatus.unknown.length > 0);
});
