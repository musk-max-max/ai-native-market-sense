#!/usr/bin/env node
/**
 * infra/ci/check-seed-job.mjs —— ADR-003 守卫（P0 只允许一次性 seed Job，不允许常驻 worker）
 *
 * WHY：ADR-003 原文的守卫用 `rg` + 正则 `worker.*replicas`，而本机与 CI 都没有 rg，且模板里写的是
 * `{{ .Values.worker.replicaCount }}`（与 `worker.*replicas` 反序）——旧守卫实测 GUARD=PASS 是空转，
 * 而 chart 里长期躺着一个常驻 `Deployment`（`node dist/worker.js`，该入口全仓不存在）。
 * 本脚本把「P0 不出现常驻 worker」变成可执行断言，并正向断言 seed Job 的形态。
 *
 * 断言：
 *   1. infra/helm/** 模板不得出现 `kind: CronJob`；
 *   2. 不得出现常驻 worker 部署：任何模板含 `dist/worker.js` 即失败；
 *   3. values*.yaml 不得含 worker 段（`replicaCount`/`image.worker`/`seed` 之外的 worker 键）；
 *   4. helm 可用时：默认渲染不得出现 `kind: Job`（seed 默认关闭 = 显式触发）；
 *   5. helm 可用时：`seed.enabled=true` 渲染必须含 `kind: Job`、`restartPolicy: Never`、
 *      数字型 `backoffLimit`/`activeDeadlineSeconds`、secretRef、PVC 卷（审计证据不得落 emptyDir）；
 *   6. helm 可用时：`seed.enabled=true` 但缺 `seed.secretName` 或关掉 persistence 必须渲染失败（fail-closed）。
 *
 * 用法：node infra/ci/check-seed-job.mjs [--json]
 */

import { execFileSync } from 'node:child_process';
import { readFileSync, readdirSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const HELM_DIR = join(ROOT, 'infra', 'helm');
const CHART = join(HELM_DIR, 'market-sense');
const HELM = process.env.HELM_BIN || 'helm';

const passes = [];
const failures = [];
function check(name, ok, detail = '') {
  if (ok) passes.push(name);
  else failures.push(detail ? `${name} —— ${detail}` : name);
}

function walk(dir) {
  const out = [];
  let entries = [];
  try {
    entries = readdirSync(dir, { withFileTypes: true });
  } catch {
    return out;
  }
  for (const entry of entries) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walk(full));
    else if (entry.isFile()) out.push(full);
  }
  return out;
}

const helmFiles = walk(HELM_DIR);
const templates = helmFiles.filter((f) => f.includes(`${join('market-sense', 'templates')}`));
const valuesFiles = helmFiles.filter((f) => /values[^/]*\.ya?ml$/.test(f));

check(
  'infra/helm 下存在 chart（templates/ + values.yaml）',
  templates.length > 0 && valuesFiles.length > 0,
);

// 1 + 2. 模板层：不得有 CronJob / 常驻 worker 入口
const cronHits = templates.filter((f) => /^\s*kind:\s*CronJob\s*$/m.test(readFileSync(f, 'utf8')));
check(
  'P0 模板不含 CronJob（ADR-003「不引入 CronJob」）',
  cronHits.length === 0,
  cronHits.map((f) => relative(ROOT, f)).join(', '),
);

const workerEntryHits = templates.filter((f) => /dist\/worker\.js/.test(readFileSync(f, 'utf8')));
check(
  'P0 模板不含常驻 worker 入口（dist/worker.js 全仓不存在，指向它就是死配置）',
  workerEntryHits.length === 0,
  workerEntryHits.map((f) => relative(ROOT, f)).join(', '),
);

// 3. values 层：不得有 worker 段（历史 image.worker / worker.replicaCount）
const workerValueHits = [];
for (const file of valuesFiles) {
  const text = readFileSync(file, 'utf8');
  for (const [index, line] of text.split('\n').entries()) {
    // 只看非注释行；`seed:` 段的键不是 worker 段。
    if (/^\s*#/.test(line)) continue;
    if (
      /^\s*worker:\s*$/.test(line) ||
      /^\s*image\.worker\b/.test(line) ||
      /^\s{2}worker:\s*$/.test(line)
    ) {
      workerValueHits.push(`${relative(ROOT, file)}:${index + 1}`);
    }
  }
}
check(
  'values 不含常驻 worker 段（worker: / image.worker）',
  workerValueHits.length === 0,
  workerValueHits.join(', '),
);

// 4-6. 渲染层（helm 不可用时降级为静态，只告警不失败；CI 内 helm 固定 3.16.2）
const helmAvailable = (() => {
  try {
    execFileSync(HELM, ['version', '--short'], { stdio: 'ignore' });
    return true;
  } catch {
    return false;
  }
})();

function render(args) {
  return execFileSync(HELM, ['template', 'seed-verify', CHART, ...args], {
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
  });
}

if (!helmAvailable) {
  console.log('⏭ helm 不可用：渲染断言跳过（静态断言已跑；CI 内 helm 固定 3.16.2）');
} else {
  const devValues = join(CHART, 'values-dev.yaml');

  let defaultRender = '';
  try {
    defaultRender = render(['-f', devValues]);
    check('默认 values 渲染成功', true);
  } catch (error) {
    check('默认 values 渲染成功', false, String(error.stderr || error.message).slice(0, 300));
  }
  check(
    'seed 默认关闭：默认渲染不含 kind: Job（触发是显式动作）',
    !/^\s*kind:\s*Job\s*$/m.test(defaultRender),
  );

  let seedRender = '';
  try {
    seedRender = render([
      '-f',
      devValues,
      '--set',
      'seed.enabled=true',
      '--set',
      'seed.secretName=market-sense-ingest',
    ]);
    check('seed.enabled=true 渲染成功', true);
  } catch (error) {
    check('seed.enabled=true 渲染成功', false, String(error.stderr || error.message).slice(0, 300));
  }
  const seedDoc = seedRender
    .split(/^---$/m)
    .filter((doc) => /^\s*kind:\s*Job\s*$/m.test(doc))
    .join('\n');
  check('seed.enabled=true 渲染出 kind: Job', seedDoc.length > 0);
  check(
    'seed Job restartPolicy: Never（ADR-003 一次性 Job）',
    /^\s*restartPolicy:\s*Never\s*$/m.test(seedDoc),
  );
  check(
    'seed Job backoffLimit 是有界数字（不自动重试/有界重试）',
    /^\s*backoffLimit:\s*\d+\s*$/m.test(seedDoc),
  );
  check(
    'seed Job activeDeadlineSeconds 有界（不会无限挂住）',
    /^\s*activeDeadlineSeconds:\s*\d+\s*$/m.test(seedDoc),
  );
  check(
    'seed Job 从 Secret 注入凭据（PG_DSN/TUSHARE_TOKEN 不写进 values）',
    /^\s*-\s*secretRef:/m.test(seedDoc),
  );
  check(
    'seed Job 挂 PVC 落审计 manifest（禁止 emptyDir）',
    /^\s*claimName:\s*\S+-seed-data\s*$/m.test(seedDoc),
  );
  check('seed Job 跑真实存在的入口（production-sync.sh）', /production-sync\.sh/.test(seedDoc));
  check(
    'seed Job 有操作人（production-sync.sh 缺 DATA_IMPORT_OPERATOR 直接失败，H4 m00801）',
    /- name:\s*DATA_IMPORT_OPERATOR\s*\n\s+value:\s*\S+/.test(seedDoc),
  );
  check(
    'seed Job Pod 有 fsGroup（PVC 默认 root 拥有，否则 10001 写不进 /data/audit）',
    /fsGroup:\s*10001/.test(seedDoc),
  );
  // egress：seed 必须联网拉上游，但集群默认拒绝出站。断言「有独立的 seed egress 策略」且
  // 「api 的 allow-egress 不选中 seed」（并集关系：选中即漏）。
  const seedNpDocs = seedRender.split(/^---$/m).filter((d) => /kind:\s*NetworkPolicy\b/.test(d));
  const seedEgressDoc = seedNpDocs.find((d) => /-seed-egress\b/.test(d)) || '';
  check('seed.enabled=true 渲染出独立的 seed egress NetworkPolicy', seedEgressDoc.length > 0);
  check(
    'seed egress 只放行 DNS/PG + 显式 externalEgress（不得 0.0.0.0/0）',
    seedEgressDoc.length > 0 && !/cidr:\s*"?0\.0\.0\.0\/0"?/.test(seedEgressDoc),
  );
  const apiEgressDoc = seedNpDocs.find((d) => /-allow-egress\b/.test(d)) || '';
  check(
    'api 的 allow-egress 只选中 component=api（NetworkPolicy 是并集：选中 seed 会把 api 白名单漏给 seed）',
    apiEgressDoc.length > 0 &&
      /podSelector:[\s\S]*?component:\s*api/.test(apiEgressDoc) &&
      !/podSelector:[\s\S]*?component:\s*seed/.test(apiEgressDoc),
  );

  // fail-closed 负例：缺 secretName / 关掉 persistence 必须渲染失败
  const mustFail = (label, args) => {
    try {
      render(['-f', devValues, ...args]);
      check(label, false, '渲染意外成功（fail-closed 被绕过）');
    } catch {
      check(label, true);
    }
  };
  mustFail('缺 seed.secretName 时渲染失败（凭据不许写进 values）', ['--set', 'seed.enabled=true']);
  mustFail('关掉 seed.persistence 时渲染失败（审计证据必须落持久卷）', [
    '--set',
    'seed.enabled=true',
    '--set',
    'seed.secretName=x',
    '--set',
    'seed.persistence.enabled=false',
  ]);
}

if (process.argv.includes('--json')) {
  console.log(JSON.stringify({ ok: failures.length === 0, passes, failures }, null, 2));
} else {
  for (const p of passes) console.log(`  ✓ ${p}`);
  if (failures.length > 0) {
    console.error('');
    for (const f of failures) console.error(`  ✗ ${f}`);
    console.error(`\nADR-003 seed Job 守卫失败：${failures.length} 项`);
  } else {
    console.log(
      `\nADR-003 seed Job 守卫通过：${passes.length} 项（P0 无常驻 worker；seed 为一次性 Job）`,
    );
  }
}
process.exit(failures.length === 0 ? 0 : 1);
