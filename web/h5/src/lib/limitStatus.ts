/**
 * 涨跌状态编码归一（L212）。
 *
 * 源：dwd_daily_basic.limit_status（tushare daily_basic），PG 里是 text 列，
 * 值形如 "1.0"（浮点字符串），必须先 Number() 再取整，禁止字符串相等比较。
 *
 * 官方语义 https://tushare.pro/document/2?doc_id=32：
 *   0-平盘，1-上涨(不含涨停)，2-涨停(不含一字涨停)，3-一字涨停，
 *   4-下跌(不含跌停)，5-跌停(不含一字跌停)，6-一字跌停。
 *
 * 本模块只做「编码 → 文案键」的纯映射，不含任何用户可见文案（文案在 copy.ts，
 * compliance.test 单一来源门禁）；NULL / 空 / 无法解析 / 越界编码 → 'unknown'，
 * 展示层不表态，绝不猜成「非涨跌停」（warehouse/serving/ports.yaml:56 L135.6 同口径）。
 *
 * 无 import：node --test 的 type-stripping 不做扩展名补全，保持零依赖才能被直接单测。
 */

export type LimitStatusKey =
  | 'flat'
  | 'up'
  | 'limitUp'
  | 'limitUpOneWord'
  | 'down'
  | 'limitDown'
  | 'limitDownOneWord'
  | 'unknown';

const KEY_BY_CODE: Readonly<Record<number, LimitStatusKey>> = {
  0: 'flat',
  1: 'up',
  2: 'limitUp',
  3: 'limitUpOneWord',
  4: 'down',
  5: 'limitDown',
  6: 'limitDownOneWord',
};

export function limitStatusKey(value: string | null | undefined): LimitStatusKey {
  if (value === null || value === undefined || String(value).trim() === '') return 'unknown';
  const n = Number(value);
  if (!Number.isFinite(n)) return 'unknown';
  return KEY_BY_CODE[Math.round(n)] ?? 'unknown';
}
