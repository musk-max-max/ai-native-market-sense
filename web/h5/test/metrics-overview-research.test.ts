/**
 * 多维度市场概览页 research 维度展示测试（L220-H5）。
 *
 * 背景：/v1/c-end/overview 返回 research.fund_nav_count / research.fut_settle_latest /
 * research.hk_hold_total_ratio 三个指标（serving.v_cend_market_overview，metric_key 以
 * `research.` 为前缀）。页面按 metric_key 前缀分组，若 DOMAIN_TABS / tabLabel 未登记
 * research，这三个指标会被静默丢弃、用户看不到。
 *
 * 测试策略：本仓库 H5 无 DOM 测试库，且 node --test 的 type-stripping 不能直接 import
 * .tsx；因此对页面源码做结构断言（tab 目录、label 映射、前缀分组、渲染接线），并用真实
 * copy.metrics 对象校验每个 tab 的文案键都存在且非空、互不重复，防止「加了 tab 忘加文案」
 * 或「文案键指向不存在字段」的漂移。
 */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';

import { copy } from '../src/lib/copy.ts';

const PAGE_SOURCE = readFileSync(
  fileURLToPath(new URL('../src/pages/MetricsOverviewPage.tsx', import.meta.url)),
  'utf8',
);

function extractBlock(source: string, startMarker: string, endMarker: string): string {
  const start = source.indexOf(startMarker);
  assert.notEqual(start, -1, `页面源码缺少起始标记：${startMarker}`);
  const end = source.indexOf(endMarker, start + startMarker.length);
  assert.notEqual(end, -1, `页面源码缺少结束标记：${endMarker}`);
  return source.slice(start + startMarker.length, end);
}

function parseDomainTabs(): { key: string; testid: string }[] {
  const block = extractBlock(PAGE_SOURCE, 'const DOMAIN_TABS', '];');
  return [...block.matchAll(/\{\s*key:\s*'([^']+)'\s*,\s*testid:\s*'([^']+)'\s*\}/g)].map(
    (m) => ({ key: m[1] ?? '', testid: m[2] ?? '' }),
  );
}

function parseTabLabelMap(): Record<string, string> {
  const block = extractBlock(
    PAGE_SOURCE,
    'const map: Record<string, string> = {',
    '};',
  );
  const out: Record<string, string> = {};
  for (const m of block.matchAll(/(\w+):\s*copy\.metrics\.(\w+)/g)) {
    out[m[1] ?? ''] = m[2] ?? '';
  }
  return out;
}

test('DOMAIN_TABS 末尾登记 research tab（testid=tab-research）', () => {
  const tabs = parseDomainTabs();
  assert.deepEqual(
    tabs.map((tab) => tab.key),
    ['quote', 'flow', 'fundamental', 'sector', 'index', 'research'],
    'research 应是最后一个维度 tab',
  );
  assert.deepEqual(tabs.at(-1), { key: 'research', testid: 'tab-research' });
  for (const tab of tabs) {
    assert.equal(tab.testid, `tab-${tab.key}`, `testid 与 key 不一致：${tab.key}`);
  }
});

test('每个 tab 都有独立且非空的 copy.metrics label，research 指向 tabResearch=研究', () => {
  const tabs = parseDomainTabs();
  const labelMap = parseTabLabelMap();
  assert.deepEqual(
    Object.keys(labelMap).sort(),
    tabs.map((tab) => tab.key).sort(),
    'DOMAIN_TABS 与 tabLabel map 的维度集合必须一致（加 tab 必须同时加 label）',
  );
  const labels = copy.metrics as unknown as Record<string, unknown>;
  const resolved: string[] = [];
  for (const tab of tabs) {
    const copyKey = labelMap[tab.key] ?? '';
    assert.ok(copyKey.startsWith('tab'), `${tab.key} 的文案键应位于 metrics.tab*：${copyKey}`);
    const label = labels[copyKey];
    assert.ok(
      typeof label === 'string' && label.length > 0,
      `${tab.key} 指向的 copy.metrics.${copyKey} 不存在或为空`,
    );
    assert.notEqual(label, tab.key, `${tab.key} 不应回退成裸英文 key`);
    resolved.push(label);
  }
  assert.equal(new Set(resolved).size, tabs.length, '各 tab 文案不得重复');
  assert.equal(labelMap.research, 'tabResearch');
  assert.equal(copy.metrics.tabResearch, '研究');
});

test('research.* 指标会进入 research 分组并挂到 tab-research 列表渲染', () => {
  // 分组键 = metric_key 第一个 '.' 之前的前缀；research.fund_nav_count 等 → research。
  assert.ok(
    PAGE_SOURCE.includes("m.metric_key.split('.')[0]"),
    'groupByDomain 必须按 metric_key 前缀分组，research.* 才会落到 research 桶',
  );
  // 渲染键 = tab.key（research），列表 testid 由 tab.testid 派生（tab-research-list）。
  assert.ok(
    PAGE_SOURCE.includes('const rows = grouped[tab.key] ?? []'),
    'Tabs 渲染必须以 tab.key 取分组，research tab 才取得到 research 桶',
  );
  assert.ok(
    PAGE_SOURCE.includes('data-testid={`${tab.testid}-list`}'),
    '列表 testid 由 tab.testid 派生，research 列表应为 tab-research-list',
  );
  const researchMetrics = [
    'research.fund_nav_count',
    'research.fut_settle_latest',
    'research.hk_hold_total_ratio',
  ];
  // 与页面相同的分组规则（split('.')[0]）验证三个 research 指标同桶、且不会落入其他 tab。
  const buckets: Record<string, string[]> = {};
  for (const key of researchMetrics) {
    const domain = (key.split('.')[0] ?? 'other').trim();
    (buckets[domain] = buckets[domain] ?? []).push(key);
  }
  assert.deepEqual(Object.keys(buckets), ['research']);
  assert.equal(buckets.research?.length, 3);
});
