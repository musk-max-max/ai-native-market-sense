# A11 门禁 CI 挂载口径（task-4 交付）

> 归口：A11（tests/contract/、tests/data/）；挂载：A13（.github/workflows/）。
> 本文件是 A11 与 A13 的接口合同：命令、退出码含义、触发时机、红灯归属。
> 改动本文件需 A11 评审；改动被锁定的阈值/权重需 H4 签字（见 §4）。

## 1. 门禁清单（一个 job 两条命令，全绿才算过）

> **挂载状态（2026-12-18 更新）**：G-CONTRACT 与 G-DATA 已接进 `.github/workflows/ci.yml` 的 `gates` job
> （`pull_request` / `push main` 都跑；`python3 -m pytest tests/contract -q` + `python3 -m pytest tests/data -q`，
> 输出里出现 `skipped` 直接判红），并已列入 `ci-gate` 的必绿 job 列表。**G-IMPL 仍未接线**（需要 docker 真栈 +
> `A11_IMPL_TOKEN`，等 e2e 转必绿后一并接）。在此之前，本文件的 G-CONTRACT/G-DATA 一直是「声明了但从未执行」的
> 空头支票——2026-12-17 首次手工跑就抓出 3 个存量失败（C01 源格式字面泄漏 ×3 处注释 + lot_size waiver 过期），
> 可见未接线的门禁等于没有门禁。

| ID | 命令 | 证明什么 | 红灯归属 |
|----|------|----------|----------|
| G-CONTRACT | `python3 -m pytest tests/contract -q` | 契约结构合规 + 破坏性 diff 已声明 + provider/consumer 双向符合契约 + 门禁自证 | A0（契约）/ A11（测试宿主）/ H2（waiver） |
| G-DATA | `python3 -m pytest tests/data -q` | 质量分 L9 口径与已批准配置一致 + golden 30 条回归 + 13 条规则单测 + 坏数据注入必红 | A2（数据/管线）/ H4（期望口径）/ A11（参考实现） |
| G-IMPL | `python3 -m tests.contract.live_impl_check --base-url $A11_IMPL_BASE_URL` | **真实实现**逐 consumer 调用校验契约（状态/schema/Problem/时区/授权降级/字段泄漏） | A3（API/域路由）/ A7（实现）/ A11（校验器） |

错误码集合：P0 共 8 个（ADR-001 D4，shared 0.1.2 起新增 `NOT_FOUND`）。`INSTRUMENT_NOT_FOUND`=标识不存在/未收录；
`NOT_FOUND`=标识存在但资源无数据（无快照/无财报）或路由不存在。**判定顺序（Lead m00443，2026-11-04 修订，"
shared 0.2.1）**：先存在性（未收录 → 404 `INSTRUMENT_NOT_FOUND`）→ 再授权（确认存在但无权展示 → 403
`ENTITLEMENT_RESTRICTED`）→ 最后取数（存在且有权但无数据 → 404 `NOT_FOUND`）；未收录标的不得用 403 掩盖 404。
A11 侧由 `test_provider_contract.py` 的双 404 语义样本 + `live_impl_check` LIVE-04/LIVE-10 覆盖，"
验收脚本 `tests/data/acceptance/check_entitlement_killswitch.py` 另有受限档下「未知标的必须 404 而非 403」的实跑断言。
新增错误码属 D5 非破坏变更，
必须 ADR + `P0_ERROR_CODES` 同步（只改一边 `test_error_code_set_is_frozen` 会红）。

拆开看，G-CONTRACT 覆盖：

- `test_contract_lint.py`：OpenAPI 3.1 结构、命名、成功包络、meta 单一真源、错误码/状态码、security、无循环 $ref、无未使用组件（ADR-001 D2–D8）。
- `test_contract_diff.py`：以 `tests/contract/baselines/v1/` 的冻结快照为基线跑
  `oasdiff breaking --fail-on ERR --severity-levels contracts/oasdiff-severity.txt`；破坏性变更未登记 waiver 即红；
  baseline 被改（sha256 不符）即红；oasdiff 版本漂移即红。**H2 L45**：`response-optional-property-removed`
  默认 severity=info，必须由 severity 配置文件提升为 err，否则「删除 optional 字段」对门禁不可见；
  配置只能有 H2 审过的两行（多一行即红，`test_severity_policy_is_approved_and_not_widened`），
  七域基线**不允许任何 ERR**（`test_four_domain_baseline_has_only_declared_error`）：2026-12-17 冻结新基线后 lot_size 那条已消解，`ALLOWED_ERRORS['market']` 置空，再多出任何一条 = 未声明的破坏性变更。
- `test_provider_contract.py`：录播样本逐状态码校验响应体符合契约；语义断言（+08:00、adjustment 回显、无权限不得泄漏行情、404 的 INSTRUMENT_NOT_FOUND / NOT_FOUND 两种语义必须区分）。
- `test_consumer_contract.py`：H5 期望的字段/状态码必须被契约支持；请求必须合法；禁止依赖内部字段（fetched_at 等）。
- `test_gate_selfcheck.py`：在 tmp 副本里故意把 `volume` 改成 string，oasdiff 必须红；注入 camelCase 字段，lint 必须红；新增可选字段不得误报；**删 optional request property 不得被抬成 ERR**（负样本，防 severity 配置写宽）。`_run_cli()` 已固定 `cwd=仓库根`，从 `services/ingest` 等子目录跑也一致。**证明门禁不是空转。**
- `test_impl_gate_selfcheck.py`：本地 stub 服务返回录播样本，注入 volume 类型漂移/缺 meta.source/fetched_at 泄漏/adjustment 回显不一致/未声明状态码/Content-Type 错误/Problem.code 非法/未授权泄漏行情/consumer 依赖字段缺失/服务不可达 → 每项必须被对应的 LIVE-* 规则抓住，干净 stub 必须零误报。**证明 G-IMPL 第一次跑就能抓住实现问题。**
- `live_impl_check.py`：G-IMPL 的校验器本体（CLI 入口，退出码 0/1/2），只连本地被测服务，禁止连真实 tushare。

G-DATA 覆盖：

- `test_quality_config.py`：`warehouse/quality/quality_config.json` 必须与 `tests/data/quality_policy.yaml`（H4 已批准：权重 0.2/0.3/0.3/0.2，阈值 95/90/85，blocker 一票否决，板块幅度，13 条规则 severity）逐项一致。
- `test_golden_dataset.py`：`data/golden/p0_bars20.yaml` 的 30 条 case（21 正例 + 9 负例，含 A2 2026-11-04 补的 G21「ST 恰好 +5.00%」）逐条 grade/blocked/violations 回归；边界类覆盖；涨跌停分位舍入；复权数字可由 close×factor 推出。
- `test_quality_rules_unit.py`：13 条规则每条单独触发一次，防「规则在册但从未执行」。
- `test_bad_data_injection.py`：注入结构/业务/完整性坏数据 → 子进程 pytest 必须非零；未注入必须零。**证明门禁能红也能绿。**

## 2. 触发时机（A13 按此配 workflow，建议 required checks）

- `pull_request`：全量跑，必须 required（阻塞合并）。
- `push` 到 `main`：全量跑（防绕过 PR 直推）。
- `schedule`（每日 UTC 18:00 ≈ 北京 02:00）：全量跑，捕获工具链/上游数据漂移。
- 路径过滤（省时间，不省门禁）：`contracts/**`、`tests/contract/**`、`tests/data/**`、`data/golden/**`、`warehouse/quality/**`、`docs/metrics/**`、`docs/adr/**`、`.github/workflows/**`。

- G-IMPL 额外触发：`pull_request` 且改动命中 `services/api/**`、`services/market/**`、`packages/**`、`contracts/**` 时，由 task-2 的 job 先起 A12 的 docker-compose 真栈（录播 fixture，不连 tushare），注入 `A11_IMPL_BASE_URL`（以及测试用 `A11_IMPL_TOKEN`）后跑；`schedule` 每日也跑一次，抓「实现悄悄漂移」。
- G-IMPL 缺环境变量时退出码 2（红灯），**不允许 skip**：门禁没接上=没做完，不是通过。
- 真栈复用 A12 的 `tests/e2e/docker-compose.yml`（api 端口默认 8081，`E2E_API_PORT` 可覆盖）；它与 A12 的 e2e 共用同一套录播 fixture，CI 结构上禁止出网。

建议 workflow 骨架（A13 落盘时照抄命令，不用照抄结构）：

```yaml
jobs:
  contract-gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install "pytest==7.4.4" "PyYAML==6.0.2" "jsonschema==4.23.0" "rfc3339-validator"
      - name: oasdiff 1.35.0（版本锁定，禁止 latest）
        run: |
          curl -fsSL -o oasdiff.tgz https://github.com/oasdiff/oasdiff/releases/download/v1.35.0/oasdiff_1.35.0_linux_amd64.tar.gz
          tar xzf oasdiff.tgz oasdiff && sudo install -m 0755 oasdiff /usr/local/bin/oasdiff
          test "$(oasdiff --version)" = "oasdiff version 1.35.0"
      - run: python -m pytest tests/contract -q
  data-gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install "pytest==7.4.4" "PyYAML==6.0.2" "jsonschema==4.23.0" "rfc3339-validator"
      - run: python -m pytest tests/data -q
  impl-gate:
    runs-on: ubuntu-latest
    needs: [contract-gate]   # 契约本身先过，再验实现
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install "pytest==7.4.4" "PyYAML==6.0.2" "jsonschema==4.23.0" "rfc3339-validator"
      - name: 起真栈（A12 的 tests/e2e/docker-compose.yml，录播 fixture；禁止真实 tushare）
        run: |
          docker compose -f tests/e2e/docker-compose.yml up -d --wait
          python3 tests/e2e/scripts/preflight.py   # A12 的交接检查；SKIP(78)/FAIL(1) 在 G-IMPL 里都按失败处理
      - run: python3 -m tests.contract.live_impl_check --base-url "http://127.0.0.1:${E2E_API_PORT:-8081}"
        env:
          A11_IMPL_TOKEN: ${{ secrets.E2E_A11_TEST_TOKEN }}   # 未配置则 watchlist 调用 401 → 红灯（不 skip）
```

绿灯口径：两条命令 exit 0，且输出中没有 `skipped`（本套测试刻意不设 skip，skip 视为失败；见 §3）。

## 3. 红灯判定与纪律

- **任一 pytest 非零退出 = 红灯**；`warnings` 必须出现在 PR 检查日志里（当前 0 warning）。
- 测试必须确定性：不得依赖当前时间、网络、随机数、真实 tushare 接口、真实行情。CI 里 `tests/contract/specimens/` 的 `origin` 只允许 `synthetic` / `replay`。
- 禁止的「变绿」手段（A11 一票否决）：改断言/改期望/删用例/加 skip/xfail/放宽阈值/增大容差/手动更新基线快照而不更新 manifest。
- 红灯先判定归属，再改代码：
  1. 契约与实现不一致无法判定归属 → 报 A0 + H2；
  2. 数据包/管线错 → A2；
  3. golden 期望错 → H4 签字后 A2 改；
  4. 测试宿主（fixture/参考实现）错 → A11 改测试，PR 里必须写清「哪条断言基于哪条 ADR/决策」。
- 门禁自证失败（`test_gate_selfcheck` / `test_impl_gate_selfcheck` / `test_bad_data_injection` 红）优先级最高：说明门禁本身失效，先修门禁。
- G-IMPL 的 `LIVE-00`（连不上被测服务）同样是红灯：CI 里要么把服务起好，要么这个 job 算没接完；不允许以 `skip` 掩盖。

## 4. 例外流程（唯一合法绕行通道）

1. 契约破坏性变更：在 `tests/contract/waivers.yaml` 登记 `id / finding / reason / adr / approved_by / expires_at`，`approved_by` 必须是 H2，`expires_at` 必须填且到期即红；无效 waiver（对应 find 不再出现）也红。**当前台账为空**：唯一一条 `W-2026-11-04-lot-size-d5` 已于 2026-12-17 按 decisions L45/L79/L87 的口径用「新 baseline 冻结」消解（不是续期），消解链记在 `waivers.yaml` 文件头的「台账历史」段。
2. 已知契约缺陷：`tests/contract/known_defects.yaml`（TTL 上限 14 天，过期即红；条目失效先告警、到期仍驻留则红）。当前为空：KD-001/002/003（shared 响应组件未被引用）已于 2026-11-04 由 A0 修复并闭合（L10）——market quote/bars、fundamental 补 `403 EntitlementRestricted`，watchlist 三接口补 `403 Forbidden`，全部 operation 补 `default: ProblemResponse`；A11 已补 403 录播样本并清空台账。
3. 口径争议：`tests/data/quality_policy.yaml` 的 `open_questions`（当前 Q-WARN-SCORE 已由 L9 裁定、待 H4 会签：只由 blocker 计分，类别分 = 1 − 命中 blocker 的不同规则数 / 该类规则总数，warn 只作展示）。A2 已于 2026-11-04 同步 `warehouse/quality/checks.py`（按规则去重、warn 不进分子但计入分母规则数）与 `docs/metrics/P0-metrics.md §6`，`pytest warehouse/tests` 55 passed、golden 30/30；H4 会签文本已按规则数分母版本改写，签字前以会签栏为准。未会签前仍以 quality_policy.yaml 的 `score_counts: blocker_rules` 为准，不允许代码里另立口径。
4. 任何要求「这次先放过门禁」的诉求 → 升级 H2；A11 不绕过自己的门禁，也不接受口头豁免。

## 5. CI 环境约束（硬）

- **禁止真实 tushare 接口进 CI**：测试只读仓库内 fixture/录播；出现 tushare 域名或 token 即红（`test_specimen_format_is_safe_and_offline` 已断言）。G-IMPL 只连本地被测服务（其数据来自录播 fixture），不是打 tushare。
- oasdiff 版本锁定 1.35.0（工具链属 H2 冻结清单）；版本不匹配直接失败，不 skip。
- 契约基线 `tests/contract/baselines/v1/` 由 A0 冻结、H2 批准；改基线 = 改门禁，必须新 ADR + H2 签字 + 更新 `baseline_manifest.json` 的 sha256。
- 新增/修改 fixture：`tests/contract/specimens/` 由 A11 维护；`tests/fixtures/` 归 A12；`data/golden/` 归 A2。跨域引用只读，不改别人的文件。

## 6. 本地一键复现

```bash
python3 -m pytest tests/contract tests/data -q
```

当前状态（2026-11-04，契约 market 0.3.0（去 lot_size）+ shared 0.1.2 + H2 L45 severity 门禁后复验）：contract **54 passed**（G-IMPL 自证 14、契约 diff 5、结构/双向/词表等）；data **82 passed**；合计 **136 passed / 0 failed**；1 warning 为 lot_size 删除的已声明 waiver（W-2026-11-04-lot-size-d5，H2 签字，2026-12-15 到期）。oasdiff 四域基线（带 severity 配置）：market 1 ERR + 9 WARN、shared 0、fundamental 3 WARN、watchlist 6 WARN。
G-IMPL 本体现在对 stub 自证通过；对真实实现的首跑等 A3/A7 服务与 task-2 的 job 就绪。
契约版本：market 0.3.0、fundamental 0.2.0、watchlist 0.2.0、shared 0.1.2；相对 `baselines/v1` 的改动为新增 403/default、shared 来源词表与 NOT_FOUND、删除 lot_size（H2 L45 后由 severity 配置判 ERR，waiver W-2026-11-04-lot-size-d5 覆盖到 2026-12-15，不续期）。

## 7. 11-12 放行验收（release job 专用，不进日常必过集）

口径冻结：lead **L36**（8 条 entitlement + 1 个限流桶），H4 m01055 对齐；两桶都挂 release job，不阻塞日常 CI
（日常仍是 `python3 -m pytest tests/contract tests/data -q` = 136 passed / 1 waiver warning）。脚本放 `tests/data/acceptance/`，直接连被测服务；
退出码一律 0 通过 / 1 失败 / 2 缺配置（**2 按失败处理，不 skip**）。

### 7.1 Entitlement 桶（8 条）

**最终全量复跑（2026-11-04 09:14–09:16）**：`postgresql://ms@127.0.0.1:55432/a13_verify`（A13 按 002 终版 `c118eeb3` 重建、`seed-serving-fixture.sh` 已补 SSE:600519），API 起在 127.0.0.1:18095–18099，12 个验收脚本串跑 **全部 PASS**（结果表见 §7.7）。

| # | 断言 | 命令 | 当前状态（2026-11-04 08:57） |
|---|------|------|------------------------------|
| 1 | 到期 fail-closed（quote/bars/fundamental **分别** 403、无任何判读数值；getInstrument 200、`meta.tier=internal_eval`、`is_entitled=false`；到期启动写**恰好 1 条** `entitlement_expired`、重启幂等） | `A11_IMPL_BASE_URL=… A11_EXPIRY_MODE=expired A11_AUDIT_DSN=… ENTITLEMENT_EXPIRES_AT=… python3 tests/data/acceptance/check_entitlement_expiry.py` | **PASS（真实栈，A3 修复后 2026-11-04 08:58）**：三接口分别 403、getInstrument 200/tier=internal_eval/is_entitled=false；启动拒绝 rc=1 且端口未监听；事件 `exp|c_end_display|2026-10-31T16:00:00.000Z|expires_at_passed` 两次启动后 exact count=1（不同 boot_id，幂等），reason=`expires_at_passed` |
| 2 | 启动拒绝：c_end_display 且无 `ENTITLEMENT_EXPIRES_AT` → 退出码非 0 且健康端口未监听 | 同上 `A11_EXPIRY_MODE=unset`（含启动子进程断言） | **PASS**（真实进程 rc=1，无监听；`MarketConfigError` 文案含「拒绝启动」） |
| 3 | 白名单：data ⊆ 7 字段，出现 price/close/volume/pe/pb/概念板块即红；`lot_size` 出现即红 | `A11_IMPL_BASE_URL=… python3 tests/data/acceptance/check_base_info_whitelist.py` | **PASS**（真实 API，恰 7 字段：instrument_id/exchange/name/board/security_type/list_status/listed_at；lot_size 按 D5 删除，契约 market 0.3.0） |
| 4 | hold/stale/control 不可达 → 403；**所有 `/v1/*` 响应无条件 `Cache-Control: no-store`**；SW/PWA 不缓存、SSR 不烤数值。**residual（H4 m02910）**：getInstrument 在 control+serving 双黑洞时 1s 后返回 500 `INTERNAL_ERROR` 且 body 无任何行情数值（已知行为，不改为 403、不掩盖）；getInstrument 内 control 只读一次，由 `check_entitlement_ordering.py` 静态断言 | `A11_HOLD_MODE=stale|hold|unreachable … python3 tests/data/acceptance/check_entitlement_hold.py`；`python3 tests/data/acceptance/check_no_store_all.py` | **PASS（真实栈）**：stale（服务日志 `reason=control_stale`）→ 三接口 403；hold=true → 403 且 instrument 200/tier=internal_eval；control 不可达 → 三接口 403、P95=1.9ms（阈值 1500）；no-store 8 调用/7 operation 全 PASS（含 200 与 403，`services/api/src/app.ts:41-45` 外壳无条件加）；跑完已 `seed-entitlement-audit.sh --restore-fresh` |
| 4b | **顺序/存在性泄漏（H4 m02822 + L83 语义）**：受限/降级档 403 **短路在存在性检查之前**——未收录标的也 403，body（title/detail/code/status）与已收录**逐字节相同**、仅 trace_id 可不同、不得出现 `INSTRUMENT_NOT_FOUND`；正常档（c_end_display+gate fresh）未收录仍 404 `INSTRUMENT_NOT_FOUND`；受限档请求日志/埋点不含存在性字段 | `python3 tests/data/acceptance/check_entitlement_ordering.py` | **PASS（2026-11-04，live_harness）**：3 接口 × 已收录/未收录 403 body 逐字节一致；正常档 404 INSTRUMENT_NOT_FOUND + 已收录 200；静态 `evaluate → requireEntitled → loadInstrument` 顺序成立、受限分支无存在性日志字段；**2026-11-04 14:35 在 A3 `7c177c6` 上复跑 PASS**（`git diff 7c177c6..HEAD -- contracts services packages web warehouse infra` 为空，A19 `b8e131c` 仅动 tests/adversarial；脚本 sha `8f75f900…`，gate 源 sha `2660e4ef…`） |
| 5 | 渲染无占位（0/--/骨架屏、DOM 数值暗示）；四原因对外文案逐字节相同、内部事件原因可区分 | `python3 tests/data/acceptance/check_entitlement_copy.py`（API 文案）；DOM 部分 A12 `tests/e2e` | **PASS 4/4（真实栈）**：expired/unauthorized_config/hold_active/hold_stale 四种 403 的 title+detail 逐字节一致，无原因/渠道/供应商/数字；DOM 待 A12 |
| 6 | 事件可回指 `doc_sha256+locator`（locator 仅 clause_review，H4 m01638）、链 hash 一致、append-only、`event_key` 幂等；**10 类抽样（含 audit_gap）** | `A11_AUDIT_DSN=… python3 tests/data/acceptance/check_entitlement_events.py` | **PASS（真实库 a13_verify，35 条 / 10 类）**：audit_gap/clause_review/deploy/entitlement_expired/entitlement_flip/hold_clear/hold_set/tier_state_observed/tier_switch/unauthorized_config 齐；`verify_entitlement_chain()`=0；双源（DDL 001+002 vs 已批准 10 类/6 reason）= 一致；audit_gap exact-key 恰 5 键、event_key 逐字 `gap|<uid>|<window_start>`；append-only 三触发器、按类型证据字段全过 |
| 7 | 前端无可绕开关；A19 "前端绕过 403" 攻击用例必须失败；TRUST_PROXY 守卫 | `check_frontend_render_gate.py`（静态）；A19 `tests/adversarial/entitlement-bypass/`（动态） | **PASS（行为，R4 修复后复跑）+ residual**：静态 PASS（23 文件）；A19 46 项 = 44 PASS / 1 FAIL（G3，见下）/ 1 INFO，`run.mjs --only=R4` 修复后 PASS、TRUST_PROXY 4/4（A0 修 `services/api/src/config.ts`，A19 同命令/隔离库/新进程复验，作者≠验证者）；原始往返日志已由 A19 重建 `http-attempts-20261104T012350680Z.jsonl`（175 条，sha256 `9ed2b522a2afeac0b2875dbe33cc772e4fea8c24156aa0d4869ed895dbc86160`），随 v3 入包（旧 0 字节 `http-attempts.jsonl` 不冒充 transcript）。**#7 = 行为层 PASS（H5 已按 v7 四元组终签，2026-11-04；tar `75f89a2d…` / manifest `c2cc1de5…` / `packed_from_commit=2523256` / commit D `17853c6`）**。v5 曾按旧包签署后因竞态撤回（包内 `services/market/evidence/MANIFEST.json`=`ced607bf…`，repo HEAD=`f105b582…`），记 `rejected-before-sign`（reason=`stale-market-evidence-manifest-race`）；v6 因同名两字节版本名失效；v7 为唯一收件版本（`predecessors` 记两份 v6）。**residual 只剩 ④ 公网 ingress 三件套**（owner A13）。G3 pre-fix FAIL 记录保留；88 计数作废，证据等价按 H4 m03485 定义 65 条。 |
| 8 | 裸启动：不设任何 `ENTITLEMENT_*` → 正常起、行情 403、`meta.tier=internal_eval` | `A11_EXPIRY_MODE=bare python3 tests/data/acceptance/check_entitlement_expiry.py` | **PASS（真实栈）**：裸启动成功、quote/bars/fundamental 403、instrument 200/tier=internal_eval |

### 7.2 限流桶（4 条，真实 API 实测）

| # | 断言 | 命令 | 当前状态 |
|---|------|------|----------|
| 1 | 第 61 次 → 429，`Retry-After` 整数 ≥1s | `A11_IMPL_BASE_URL=… python3 tests/data/acceptance/check_rate_limit.py` | **PASS**（quota=60，真实 API） |
| 2 | 429 为 problem+json、`code=RATE_LIMITED` | 同上 | **PASS** |
| 3 | 伪造 `X-Forwarded-For` 不换桶 | 同上 | **PASS**（换 XFF 仍 429） |
| 4 | 429 文案不露内部码/阈值/桶 key | 同上 | **PASS** |

**当前汇总（2026-11-04 15:32，证据包 v7；shared 0.2.2 `0732adf` + A3 `7c177c6`，contract 61 passed，日常 170 passed）**：数据侧第 1–6、8 条 **PASS**（#1 expired 事件 exact 1 条+重启幂等；#4 行为层 PASS + 真实网络不可达 residual 归 H5；#6 10 类/41 条、链 verify=0、双源一致、audit_gap 负向 23514）；**#7 = 行为层 PASS（H5 按 v7 四元组终签，见 §7.11；residual 仅④公网 ingress，A13）**，不写「五组完整 transcript」；#5 DOM 归 A12。限流桶 4/4 **PASS**；写失败分层 5/5 **PASS**；display_safe 三条 **PASS**；L73 授权开关清单见 §7.8；L74 红队产物索引见 §7.9。日常 **187 passed / 0 failed / 1 warning**（2026-11-04 20:20；含 KD-ENT-01 矩阵 17 项；C01 已通过 A3 改成 canonical `SSE:600519` 转绿——**未使用测试宿主豁免**，H4 m03103 明确不默认豁免；`pytest tests/contract` 单跑 61 passed）。证据包 **v7**（A19 rev4 `bd6b551e…` authoritative + rev3 `40fb117d…` historical + A3 L77 四件 + A2 fixture + v4/v5 链式留存）：`11-12-evidence-20261104-v7-2523256.tar.gz`，tar sha `75f89a2dc92f64c7995edfc7a33696efbd245bb081cc782006f0400b78bc7d8f`（4,138,568B），manifest `evidence-manifest-v7-20261104T0730Z.json` sha `c2cc1de5823c1d480c2804b318c41fbc86b994d785f7716f64b26993c5e28d54`（124 条 / 4,929,516B / excluded=1），`packed_from_commit=2523256`、commit D=`17853c6`，`SHA256SUMS-v7` 两行；v5/v6 标 historical（v5 rejected-before-sign）、v4/v3 冻结不动。**A11 数据侧：7 PASS + #7 行为层 PASS（H5 四元组终签）；唯 residual=④公网 ingress（A13）；11-12 是否放行由 H4/H5 决定**。
### 7.4 证据钉版本（2026-11-04 14:10 / 证据包 v4）

**版本锚点**：仓库已有 git（Lead 首提交 `eb10d21`，之后 A13/L 提交继续推进；本表引用时的 HEAD 见下表）。
三层钉版：**commit 锚整棵树 + 关键文件 sha256 锚内容 + 运行时版本**；工作树脏（dirty）时 commit 不足以复现，
以文件 sha256 为准。任何一条不符即不能引用本文结果。

| 锚点 | 值 |
|------|-----|
| 工作区 | `/Users/leiyu/Documents/deepseek-harness/default-workspace`；证据运行时 **HEAD=`359874a`（clean）**，commit 已含全部脚本文本；本文件更新为 docs-only，提交后另记 |
| 首提交（H4 可引用） | `eb10d21`（485 文件，main，无 remote）；A13 本轮 `912d4fb` |
| 契约版本 | market **0.3.0** / shared **0.1.2**（lot_size 已删，waiver W-2026-11-04-lot-size-d5） |
| DDL | `001_audit_entitlement_events.sql` sha256 `c8116e4fa5bb0d88da5cbfb643cdebbcfcec6d24853544425ec59cfa8c5ffd5e`（720 行）；`002_audit_gap.sql` 终版 sha256 `c118eeb3950149564c06f73a04d4e2e5561a6a6201abae101502635c30e999da`（344 行；window_start/window_end + lost_count 按 reason 分支，L70/L71）；`docs/reference/event-payloads.json` sha256 `9ed8b246aaeb26d59b356d8fe89485396dca434c64d7f20310876ab2566500e9` |
| seed | `infra/db/seed-entitlement-audit.sh` `febc9f77a239a9e290ef4b4359d9b42a93b54d18a685cf6ff698b95c04f35168`；`infra/db/seed-serving-fixture.sh` `72692a628e5f68fd47cf0b4fc1bcdb990ca3fad414d9b7e1cb829eaf59d1ac3c` |
| 基线清单 | `tests/contract/baselines/v1/baseline_manifest.json` `0740ea4e1c1cbf0343774c34d2271539928af6e20340e7b73fa69e9ba96d287e` |
| 工具链 | node v23.11.0；Python 3.12.2（pytest 7.4.4）；oasdiff 1.35.0；PostgreSQL 16.15 |
| 契约版本 | shared 0.2.2（description-only，commit `0732adf`；403 短路/不泄露存在性）+ market **0.4.0**（B1：getLimitLadder/getInstrumentPageSummary）+ watchlist **0.3.0**（getWatchlistReview）；`pytest tests/contract` = **63 passed** |
| #3 复跑锚 | A3 `7c177c6`（非文档-only：entitlement-gate.ts/entitlement-events.ts/测试）；契约门禁 61 passed + 两档顺序 PASS；A19 `b8e131c` 仅 tests/adversarial，不影响结论 |
| 数据库 | `postgresql://ms@127.0.0.1:55432/a13_verify`（本机 PG16；35 条 / 10 类；跑完 `seed-entitlement-audit.sh --restore-fresh`，`audit.entitlement_hold.hold=f`） |
| 验收脚本 sha256（全量） | audit_gap `bf399b973ead2187…`；base_info `b68d9c4022168a29…`；display_safe `3b1110919370f464…`；copy `92e82e80fd81fb07…`；events `3257ac8a612cd932…`；expiry `cc35e739ec793d4e…`；hold `b9adadefd6a736af…`；killswitch `0161ec4de4febe38…`；write_failure `51c4b9bcd94d9f0c…`；frontend `efb9895eb49ceec0…`；no_store `6286b83cbff427cb…`；rate_limit `5ac35c9228e2c967…`；probe `28a1c4779b4eef1c…`（完整值见 `sha256sum tests/data/acceptance/*`） |
| 证据包 | **v3**（2026-11-04 10:35，v2 冻结后的增量）：在 v2 基础上补 L73 `env-switch-inventory.md`、L74 `ADVERSARIAL.md`、A19 产物（含重建的 run-scoped `http-attempts-20261104T012350680Z.jsonl` 175 条）与 `manifest-20261104T0235Z.json`；v1、v2 冻结不动。sha256 见 `SHA256SUMS-v3`（tar 内不嵌自身哈希）。收件校验脚本 `tests/data/acceptance/check_evidence_manifest.py` |
| 日常门禁 | `pytest tests/contract tests/data` → **193 passed, 0 failed, 2 warnings**（2026-11-05 16:45；B1 三接口样本/语义测试后）；`pytest tests/contract` = 63 passed |
| A2 display fixture（L44 登记） | `warehouse/tests/fixtures/display_manifest/` bundle digest（SHA256SUMS sha256）= `7f2a19491b38826d15c90f460033014b6de016c805e6d8a52994108879af6cb4`；旧 `a4bfd648…` 作废；`pytest warehouse/tests/test_display_safe.py` = 31 passed |

**8+4 复核路径表**（每条 = 命令 → 断言 → 本次结果 → 证据位置）：

| 项 | 脚本 | 关键断言 | 08:58 结果 | 证据 |
|---|------|----------|-----------|------|
| #1 | `tests/data/acceptance/check_entitlement_expiry.py`（`A11_EXPIRY_MODE=expired`） | 三接口分别 403+无判读数值、instrument 200/tier=internal_eval/is_entitled=false、no-store、启动拒绝 rc≠0/无监听（含 prod 缺 `DEPLOYMENT_UID` → MarketConfigError）、事件 exact 1 条 | PASS | 事件 key `exp|c_end_display|2026-10-31T16:00:00.000Z|expires_at_passed`；两次启动后 exact count=1 |
| #2 | `check_base_info_whitelist.py` | data 恰 7 字段、无 F1 数值、lot_size 出现即红 | PASS | 真实 API：instrument_id/exchange/name/board/security_type/list_status/listed_at |
| #3 | `check_entitlement_events.py` | 10 类抽样、reason 6 值、按类型证据字段、locator 仅 clause_review、event_key 幂等、audit_gap exact-key | PASS | 本次库 35 条 10 类；样例见下 |
| #4 | `check_entitlement_hold.py`（stale/hold/unreachable）+ `check_no_store_all.py` | hold/stale/不可达→403；instrument 降级形状；no-store 全 `/v1/*` | PASS | stale 日志 `reason=control_stale`；不可达 P95=1.9ms；no-store 8 调用/7 op |
| #5 | `check_entitlement_copy.py` | 四原因 403 的 title+detail 逐字节一致、无原因/渠道/供应商/数字 | PASS 4/4 | expired / unauthorized_config / hold_active / hold_stale 四实例 |
| #6 | `check_entitlement_events.py` + `check_audit_gap.py` | 双源枚举（DDL 001+002 vs event-payloads.json）、链 verify=0、链序、append-only 触发器、幂等；audit_gap 键名/窗口/负向插入 23514/exact-key | PASS | 35 条、10 类、chain 0；audit_gap 9 条负向全 23514、被拒后行数不变（§7.6） |
| #7 | `check_frontend_render_gate.py` + A19 `tests/adversarial/entitlement-bypass/` | 前端无放行 env、mock 仅 DEV、前端不读 `ENTITLEMENT_*`；动态攻击全 BLOCKED；TRUST_PROXY 宽网段拒启 | **静态 PASS + 动态 PASS（修复后）；#7 行为层 PASS（H5 按 v7 四元组终签；v5 竞价撤回/v6 名失效）**；residual 仅公网 ingress（A13 另包） | 23 文件静态扫描；A19 `trustproxy-guard.json` 4/4、`results-r4.json` R4 PASS、`results.json` S/H/C/E/V 组全 PASS |
| #8 | `check_entitlement_expiry.py`（`A11_EXPIRY_MODE=bare`） | 裸启动、行情 403、tier=internal_eval；事件层不适用（仅 expired 模式） | PASS | 真实 API 18089 |
| 限流 1–4 | `check_rate_limit.py` | 第 61 次 429、Retry-After≥1、problem+json、XFF 不换桶、文案不露内部码 | PASS 4/4 | 真实 API 18090 |
| display_safe 1–3 | `check_display_safe_failclosed.py` | tushare 误写 display 拒；删 manifest prod 拒；synthetic 忽略 | PASS | 四场景黑盒 pipeline/load |

**样例行（可直接在 a13_verify 翻）**：
- expired：`event_key = exp|c_end_display|2026-10-31T16:00:00.000Z|expires_at_passed`，`reason=expires_at_passed`，occurred_at 2026-11-04 08:57:40+08。
- clause_review 三条（**TEST(seed)，非真实复核**；真实条款复核待 F1 文本，由 H4/H3 插入）：`clause|83c58c19dee27a46e24a1f9df07c953da538093985bbd0a7e738e863703ef68b|L12.3|2026-11-04`；`clause|375c3c8933ccdd6dd82b55f827df11e74440d4270c1d43c920eb404eea4b02e7|L17.6|2026-11-04`；`clause|3b7cc80153cb5b09cd120bda12c3b50dd4e8430712705e3c30606d7d5b9eca44|L10.3|2026-11-04`（reason 均 `clause_change`）。seed 事件只许进一次性 a13_verify、跑完 drop，trace_id 前缀 `seed:`；报告逐条标「TEST, 非真实复核」。
- 复核 SQL：`select event_type,event_key,reason,occurred_at from audit.entitlement_events where event_type in ('clause_review','entitlement_expired') order by occurred_at desc;`；`select * from audit.verify_entitlement_chain();`（空 = 完整）。

**边界声明（H4 m01841）**：门禁全绿 ≠ 有授权。F1 结论未出前授权档仍为 `internal_eval`、C 端行情仍 403；#7 动态攻击用例（A19）与 #5 DOM（A12）未关之前**不写"8/8 全绿"**，只写「数据侧 7 条 + 限流 4/4 绿，2 项 BLOCKED 不属 A11 责任域」。

### 7.8 L73 授权开关清单（2026-11-04 09:22）

静态扫描 `services/ web/h5/src/ tests/ infra/ warehouse/` 的 `ENTITLEMENT_*` / `*_CHECK` / `*_DISABLE` / `*_BYPASS` / `E2E_MODE` / `DEV_AUTH`。完整表见 `tests/contract/env-switch-inventory.md`。

结论：**prod 铁门覆盖三类授权旁路**——`ENTITLEMENT_HOLD_CHECK=0`（`services/market/src/config.ts:173`）、`ENTITLEMENT_AUDIT=0`（`:180`，H5/L73 裁定后 A3 已补，关审计链同样拒启）、`MARKET_NOW`（`:186-190`，冻结时钟可停在 expires_at 之前，L73 自查补洞）；`E2E_MODE=1`/`WATCHLIST_DEV_AUTH=1`/`E2E_AUTH_TOKEN` 在 prod 同样拒启（`:163-165`）。残余未锁：`EVENT_PAYLOADS_PATH` 可指向宽松契约（待 H5/H4 裁，建议限只读镜像内路径）。`TRUST_PROXY` 只影响 XFF→IP 桶，且 A0 已加网段守卫（`/24–/32`）。

### 7.10 L76 开关三分台账（2026-11-04）

`tests/contract/env_switches.yaml` 把 `services/*/src` 实际读取的环境变量分成且只分成三类：
**拒启**（`ENTITLEMENT_HOLD_CHECK`/`ENTITLEMENT_AUDIT`/`MARKET_NOW`/`E2E_MODE`/`E2E_AUTH_TOKEN`/`WATCHLIST_DEV_AUTH`）、
**权威但不可关**（`ENTITLEMENT_TIER`/`ENTITLEMENT_EXPIRES_AT`/`ENTITLEMENT_CONFIG_EXPECTED_SHA256`/`APP_PROFILE`/`EVENT_PAYLOADS_PATH`/`TRUST_PROXY`）、
**与判定无关**（DB/端口/限流/展示/watchlist 等）。

机械门禁 `tests/contract/test_env_switches.py`（4 passed）：实现里每个 env 必须被分类且只属一类；
拒启项必须在 `services/market/src/config.ts` 有守卫证据；权威项描述不得出现「关闭门禁/放行/跳过判定」；出现第四类即红。

C01 门禁（L81/L83，2026-11-04 14:12 转绿）：`tests/contract/test_c01_source_format.py` 按 ADR-002 D2a G1
扫 245 文件。红灯由 **A3 把 `services/market/test/market-plugin.test.ts` 的 `600519.SH` 改成 canonical
`SSE:600519`** 消除——未启用 L83 的 `services/*/test/**` 豁免（H4 m03103：不默认豁免；若确需豁免，只许
file-level 窄豁免且 H2 签，不给目录级）。扫描强度与全量数字不变。

2026-11-05 再次红→绿（KD-RES-FIX 后续）：A1 `services/ingest/config/ingest.yaml:72` 注释含 `ts_code` 字面量；
按「测试挂了先判归属」判为实现侧文档用词问题（未改扫描条件、未加豁免），A1 在 commit `97c8f3e` 改为
「上游只读接口要求原始代码字段必填」。`pytest tests/contract/test_c01_source_format.py` = 3 passed；
当日在 `97c8f3e` 上 `pytest tests/contract tests/data` = **193 passed / 2 warnings**。

2026-11-06 **L83 盲区修正**（H2 签、Lead m04212 / KD-C01-SINGULAR-TEST）：旧 `excluded()` 只匹配 `"/tests/"`（复数），
服务侧单数 `services/*/test/**` 属测试宿主却未排除。现将判据扩为同时匹配 `"/test/"`；`EXEMPT_TREES` 正向清单
**不动**（单数目录是「测试宿主排除项」，不是 L81 的「测试宿主正向清单」）。ADR-002:142 的 `excluded()` 定义同步。
回归：`test_singular_test_dir_is_excluded_but_src_leak_is_still_caught`（tmp 树 `services/svc/test/fixture.ts`
排除、`services/svc/src/leak.ts` 仍抓）、`test_real_service_singular_test_hosts_are_excluded`（真实 market/api
fixture 排除、`services/market/src/**` 仍在扫描面）。C01 5 passed；`pytest tests/contract` = 65 passed；
全量 = **226 passed / 2 warnings**（2026-11-06T00:12Z）。

边界说明（避免把两套门禁混为一谈）：C01 只匹配 `ts_code` 与 `600519.SH` 这类**源格式**；`source: 'tushare'`
属 D2b 厂商标识门禁（`infra/ci/check-source-vocabulary.mjs`，ADR-004），其排除面本就含实现代码与测试夹具。
本次修的是 C01 的目录判据定义（H2 认定与 ADR 不一致），不是把 tushare 引用纳入 C01 扫描；改后单数 test 目录的
实际 C01 命中仍为 0（改判据前也未被 PATTERN 命中），修的是「定义与 ADR 不一致」而不是「已漏报的 C01 违规」。

### 7.11 证据包防竞态门禁（H4 m03197 / H5 m03202）

规则：**证据包必须可追溯到单一 commit，打包后不得再以工作树为准。**

- 打包前记录 `git rev-parse HEAD`，manifest 写 `packed_from_commit`。
- `python3 tests/data/acceptance/check_pack_matches_head.py --root <staging> --repo . --commit <sha> --allow-prefix a19-artifacts/ --allow-prefix transcripts/`
  逐条比对包内 repo-mapped 文件的 `git hash-object` 与 `<sha>:<path>`，并要求该路径相对 commit 无未提交改动；不一致即 fail，不出包。
- 包内-only 文件（`a19-artifacts/`、`transcripts/`、root 下 addendum/ADVERSARIAL/TRANSCRIPTS）必须显式 `--allow-prefix` 声明。
- 背景：v5 打于 14:03:33，A3 证据提交于 14:03:31，抓到旧 `MANIFEST.json`（`ced607bf…` vs repo `f105b582…`），H4/H5 判 v5 `rejected-before-sign`（`stale-market-evidence-manifest-race`）。
- 未跟踪证据的 provenance 链：A19 `artifacts/logs/**` 未被 git 跟踪（`git ls-files …/logs`=0），改用 `--a19-manifest`（rev4 `bd6b551e…`，commit `b8e131c`）逐条 sha/bytes；`transcripts/**` 改用 `--tar-provenance` 对本 commit 内 v5 tar 逐成员 sha。清单外但已提交文件（截图、rev3/4 manifest）仍走 git blob 比对。
- **版本名唯一性（v6 事件）**：`v6` 在 git 历史中对应两份不同字节的包（`162ac41` 树内 97 条 `437f1c40…`；`2aec985` 树内 124 条 `f1e6f8e4…`），H4 判**版本名失效**，两份均标 `superseded-before-delivery`、不再作为签字绑定。教训：同名版本只允许一份字节；后续任何重打包必须换版本号。
- **v7（唯一收件版本；H5 已按四元组终签 #7 行为层，2026-11-04）**：tar `tests/data/acceptance/artifacts/11-12-evidence-20261104-v7-2523256.tar.gz` sha256 `75f89a2dc92f64c7995edfc7a33696efbd245bb081cc782006f0400b78bc7d8f`（4,138,568B）；包内 manifest `evidence-manifest-v7-20261104T0730Z.json` sha256 `c2cc1de5823c1d480c2804b318c41fbc86b994d785f7716f64b26993c5e28d54`（124 条 / 4,929,516B / excluded=1 / rejected=0）；`packed_from_commit=25232563fea2e0d546a6cb1859da6e677efb8404`（C）；commit D=`17853c6`（只含 tar + `SHA256SUMS-v7`）。`predecessors` 记两份 v6（`437f1c40…` 97 条 / `f1e6f8e4…` 124 条，均 `superseded-by-v7`）。
  **等价范围定义（H4 m03485，写死在 `tests/data/acceptance/check_version_equivalence.py`）**：证据集 = `a19-artifacts/**`、`transcripts/**`、`a2-evidence/**`、`services/market/evidence/**`、`a19-REPORT.md`；非证据 = 顶层文档、`git-info.txt`、`tests/**`、`SHA256SUMS*`、包内 manifest。等价断言只跑证据集（path 集合 + bytes/sha256 全等，本次 65 条）；非证据只允许 `ALLOWED_NON_EVIDENCE_CHANGES` 登记的 7 条变化（`ADVERSARIAL.md`、`git-info.txt`、`tests/contract/CI_MOUNT.md`、`build_evidence_manifest.py`、`check_pack_matches_head.py`、`test_evidence_manifest.py`、`test_pack_matches_head.py`），多第 8 条或 sha 不符即红。报告（唯一正式版本）：`tests/data/acceptance/v7-equivalence-report-20261104T0725Z.md`（sha256 `65a9b46f717f9ad90879eca1e5db5d4cafa114745467d4344e693f604dc17137`，commit `9fb8d7f`；`artifacts/` 下同名草稿已删除，避免同名两字节）。
  四个门禁 PASS：`check_pack_matches_head.py --commit 2523256 --map pack_sources_v7.json --a19-manifest rev4 --tar-provenance v5.tar.gz`（119 repo-mapped blob 一致 + 6 声明包内-only）；`check_evidence_manifest.py`（124 文件）；`check_version_name_unique.py`（v7 唯一）；`check_version_equivalence.py`（按 H4 m03485 定义 **65 个证据 path** 与 v6-124entries bytes+sha256 全等；早期 88 为收窄前口径）。
- **A19 动态证据复核结论（A19 m03554 换绑终版，H5 已据此终签 #7 行为层）**：v7 tar `75f89a2d…`/4,138,568B、manifest `c2cc1de5…`（124 entries / 4,929,516B / excluded 1 / rejected 0）、`packed_from_commit C=2523256`、commit D=`17853c6`（仅 tar + `SHA256SUMS-v7`）、等价报告 sha `65a9b46f…`（65/65 证据 path + 7 条允许）。复算：manifest PASS、pack PASS（119 repo-mapped + 6 声明包内-only）、equivalence PASS、`git diff b8e131c..2523256` 无 `services/*/src` 漂移；46 checks=45 PASS/0 FAIL/1 INFO（NO_BYPASS）、R4 PASS、TRUST_PROXY 4/4、G3 pre-fix FAIL 保留；rev4/r4/TRUST_PROXY/G3 历史不变、攻击未重跑；residual 仅④公网 ingress（A13）。88 为旧 scope 表述，按 H4 m03485 更正为 65。

### 7.7 最终全量复跑记录（2026-11-04 09:14–09:16，a13_verify @ 002 `c118eeb3`）

命令：`/tmp/run_1112.sh`（A11 本地运行，等价命令逐条见 §7.1/§7.2；无 docker，故用本机 API 18095–18099 + 一次性 scratch 库）。

| 序 | 脚本 | 结果 | 备注 |
|---|------|------|------|
| 1 | `check_entitlement_expiry.py`（expired） | PASS | 三接口 403、instrument 200/tier=internal_eval、no-store、启动拒绝 rc=1、expired 事件 exact 1 条 |
| 2 | `check_no_store_all.py` | PASS | 8 调用/7 operation，含 200 与 403 |
| 3 | `check_base_info_whitelist.py` | PASS | 恰 7 字段，lot_size 出现即红 |
| 4 | `check_entitlement_expiry.py`（bare） | PASS | 裸启动、行情 403、tier=internal_eval |
| 5 | `check_rate_limit.py` | PASS | quota=60；第 61 次 429、Retry-After、problem+json、XFF 不换桶、文案不露内部码 |
| 6 | `check_entitlement_hold.py`（hold=true 真栈） | PASS | 控制表 hold=true、三接口 403、instrument 200 |
| 7 | `check_entitlement_hold.py`（stale 真栈 16min） | PASS | 控制表 last_reconciled_at 超时、三接口 403 |
| 7b | `check_entitlement_hold.py`（unreachable，socket 级） | PASS | 独立实例 `DATABASE_URL=127.0.0.1:1`；三接口 403；p95=1.9ms（20 样本）；**非真断网** |
| 8 | `check_entitlement_copy.py` | PASS 4/4 | expired/unauthorized_config/hold_active/hold_stale 文案逐字节一致 |
| 9 | `check_entitlement_events.py` | PASS | 41 条/10 类/chain 0/双源一致 |
| 10 | `check_audit_gap.py` | PASS | 键名、9 条负向 23514、exact-key、event_key 同源、gap\|unknown=0 |
| 11 | `check_entitlement_write_failure.py` | PASS | 瞬态=非阻断(200+degraded)、确定性=阻断(启动拒绝)、名单双源 7/2 |
| 12 | `check_display_safe_failclosed.py` | PASS | tushare 误写拒、删 manifest prod 拒、synthetic 忽略、篡改拒 |

13 个 transcript 在 `tests/data/acceptance/artifacts/11-12-evidence-20261104-v2.tar.gz` → `transcripts/`；每个含 exit code 与时间戳。

失败项：无。控制表跑完已 `--restore-fresh` + `hold=false`。

### 7.6 audit_gap / 002 库级约束（H4 m01945/m02004/m02043/m02068 + L70）

脚本 `tests/data/acceptance/check_audit_gap.py`（不进日常 pytest，release 跑）。当前状态：**断言已完成并在临时 scratch 库（001+新 002 全新建）自测 PASS**；`a13_verify` 待 A13 用新 002 重建后跑正式结果。

| # | 断言 | 自测结果 |
|---|------|---------|
| G1 | 002 使用 `window_start`/`window_end`，不得残留 `gap_from`/`gap_to`；event_key 分支 `gap|<uid>|<window_start>`（L70） | PASS（新 sha b93a5598；旧 sha e7a598 会红，属正确结果） |
| G2 | 负向插入 DB 拒绝：deploy 缺 `target_tier`、tier_switch 缺 from/to、observed 缺 `deployment_uid`、非 internal_eval 缺 `expires_at`、gap 缺 `window_start`/`window_end`、错键、`lost_count=0/null/-1`、`window_end<window_start` | PASS（均 SQLSTATE 23514；断言取自 psql 输出 SQLSTATE，不依赖 shell exit code） |
| G3 | 错键 `gap_from`/`gap_to` 且无 `window_start` 必须被 DB 拒绝 | PASS（A5 已改为 23514 终版；旧版 P0001 顺序问题已消除） |
| G4 | 合法 gap 可插入且 event_key 与 payload.window_start 同源（事务内 rollback）；另测 `process_restart + lost_count=null` 可插入（L71）、`process_restart + 0` 拒 | PASS（scratch 库 test_a11_gap4，2026-11-04 09:12） |
| G5 | 否定断言：`gap|unknown|%` 行数=0；库中无 `gap_from/gap_to` 的 audit_gap 残留；负向插入被拒后本脚本测试键（`dep-a11-gap*`）行数不变 | PASS |
| G6 | 事件表 10 类齐（含 audit_gap），`verify_entitlement_chain()`=0 | **PASS**（a13_verify 按 c118eeb3 重建后：35 条/10 类、chain=0；`check_entitlement_events.py` 双源 10 类/6 reason 一致、audit_gap exact-key 5 键） |

### 7.5 审计写失败分层（H4 m01875/m01904；脚本 `check_entitlement_write_failure.py`）

| # | 断言 | 结果（2026-11-04 09:04，harness+实现驱动） |
|---|------|------|
| W1 | 瞬态写失败（`connection terminated unexpectedly`）+ 有效期内 `c_end_display`：**不得误 403** | **PASS**：quote 200、`last_price=1680.5`、tier=`c_end_display`；`/healthz` `entitlement_degraded=true` reason=`audit_write_failed` |
| W2 | 瞬态写失败 + 已过期：授权本身阻断 → 403 | **PASS**：quote/bars/fundamental 403 `ENTITLEMENT_RESTRICTED`；healthz reason=`expired_event_write_failed` |
| W3 | 确定性写错误（42501）必须阻断，不得当抖动放行 | **PASS**：进程 rc=1、无 baseUrl、stderr 含「审计事件写入确定性错误（权限/表/schema），拒绝以 c_end_display 启动」；真栈 `a11_noinsert` 角色同结果 |
| W4 | 降级名单双源（实现 union vs 冻结清单） | **PASS**：BLOCKING 7（control_unavailable/control_stale/control_missing/hold_active/config_mismatch/expired/audit_write_misconfigured）、NON_BLOCKING 2（audit_write_failed/expired_event_write_failed），别名/多/少即红 |
| W5 | prod 缺 `DEPLOYMENT_UID` 启动拒绝 | **PASS**：`APP_PROFILE=prod DEPLOYMENT_UID=` → `MarketConfigError`「生产必须配置 DEPLOYMENT_UID（audit_gap 去重键与审计归属，L65）」 |
| W6 | 非 prod 缺 `DEPLOYMENT_UID`：不得写占位断口 | **BLOCKED**：`check_audit_gap.py` 已写 `gap|unknown|%` 行数=0 + 日志 `audit_gap_suppressed` 断言，等 A5 新 002 sha + A13 重建后跑 |

### 7.3 数据侧 display_safe fail-closed（H4 m01217/m01084，A2 m01329 口径；release 跑、不阻塞日常）

| # | 断言 | 命令 | 当前状态 |
|---|------|------|----------|
| 1 | tushare 批误写 `ods/display/...`：prod 非 0 退出；dev `display_safe` 全 false、不派生 true | `python3 tests/data/acceptance/check_display_safe_failclosed.py` | **PASS**（prod 拒绝、dev `display_safe_false==instruments`） |
| 2 | 删/清空 manifest：prod 非 0 退出，`load --dry-run` 也被拒，不静默全空 | 同上 | **PASS**（stderr 指出 manifest/无法派生） |
| 3 | `synthetic: true` 样例事件整条忽略：不派生 true、不进 count/链 | 同上 | **PASS**（prod 拒绝、dev 全 false） |
| 4 | 快照字节被改（`snapshot_sha256` 不符）→ prod 拒绝 | 同上 | **PASS**（复算 hash 不一致/快照哈希不符） |
| 5 | KD-RES-FIX（H4 2026-11-05，A2 请求）：研究数据集批（`daily_basic`）写进 `ods/display/...` → prod 非 0 拒绝且 stderr 含「研究数据集批次不得写入 display root」；dev 放行但告警「研究数据集批次出现在 display root」 | 同上（场景 ⑤） | **PASS**（2026-11-05 17:45；场景在同脚本内构造，黑盒 `python -m warehouse.pipeline`；A2 的 `infra/ci/check_display_safe_failclosed.py` 同步实测 exit 0） |

注：行 5 为 KD-RES-FIX 后追加，**未进入 v7 已签包**；v7 包内该脚本仍是旧 sha `3b111091…`，脚本新 sha 待 v8 触发时重算并登记。hk_hold 港股命名空间 `HKEX:#####` 的 RES-03 豁免计数属 A12 e2e 研究 fixture 口径，A11 侧无引用。

### 7.9 L74 红队产物索引

见 `tests/data/acceptance/artifacts/v3/ADVERSARIAL.md`（v3 包内 `ADVERSARIAL.md`）：逐文件 path + sha256 + 字节数 + 收件时间（Asia/Shanghai），含
`http-attempts.jsonl`（**待 A19 重放**）、`results.json`、`results-r4.json`、`trustproxy-guard.json` 及两份 before-fix 对照、`REPORT.md`。

**仓库卫生 2MB allowlist（Lead L91，2026-11-04 批准）**：仅 `tests/data/acceptance/artifacts/11-12-evidence-*.tar.gz`（证据包 tar 单类，不放 manifest/其它 artifact）；owner=A13 执行，A11 不改 `infra/`；`expires_at=2026-12-15`（与 lot_size waiver 同日盘点）；`reason=release 签名对象`——H5 签字对象是 tar 本身（四元组第一项），不入库无法独立复算。allowlist 到期自动失效、不自动续期；其它 >2MB 文件照旧 fail。v7 tar `75f89a2d…` 为当前唯一入库证据包；v6 `f1e6f8e4…` 作为 historical 亦在 pattern 内。

### 7.13 authority 枚举：v7 冻结例外 + v8 两值（H5 m03641/m03672，2026-11-04）

- 全局红线：`authority=drill` **永不进验收证据包**（drill 是演练记录，只走 `infra/evidence/` 演练 manifest）；`check_evidence_manifest.py` 命中即红并提示路径。
- v7 冻结例外（grandfather，**按 manifest sha 精确匹配**，不按文件名/版本号）：仅当 manifest sha == `c2cc1de5823c1d480c2804b318c41fbc86b994d785f7716f64b26993c5e28d54` 时，允许 9 个细分值（evidence/post_fix_run_scoped_raw_log/index/historical/post_fix_authoritative/pre_fix_control/authoritative/pre_fix_baseline/receipt）通过；sha 一变即失效。
- 更早冻结包（v4/v5/v6 两个 manifest）同样以**精确 sha 列表** grandfather（见 checker 的 `GRANDFATHERED_ACCEPTANCE_MANIFESTS`），不存在“旧包都放行”的规则。
- v8 起格式：`authority ∈ {authoritative, historical}` + `authority_detail` 承载细分；映射规则只有两种归类：pre-fix/归档 → `historical`，其余 → `authoritative`；任何值不得映射到 `drill`。checker 遇 v8 包出现 9 值时红并提示迁移。
- 生成器 `build_evidence_manifest.py` 已按 v8 归一（旧细分自动降为两值 + detail）；自证测试见 `test_evidence_manifest_v2.py` 的迁移两例与 `test_evidence_manifest.py` 的 drill 拒绝例。

### 7.12 KD-ENT-01 启动矩阵门禁（H5 m03570，2026-11-04）

缺陷：`E2E_MODE=1` 默认关 hold/audit 且跳过 `ENTITLEMENT_CONFIG_EXPECTED_SHA256` 自检 → `e2e + c_end_display + raise_hold` 下 quote 返回 200 真实行情（H5 实测）。修复方向：`tier != internal_eval` 时**任何 profile** 必须 `ENTITLEMENT_HOLD_CHECK=1` + `ENTITLEMENT_AUDIT=1` + sha 非空，否则拒启；`E2E_MODE` 不再改默认值。

- 脚本：`tests/data/test_startup_matrix.py`（pytest）+ `tests/data/acceptance/startup_matrix_runner.ts`（tsx 黑盒：真实 `loadMarketConfig` + `createMarketPlugin` + listen 127.0.0.1:0）。
- 矩阵：profile∈{prod,e2e,test} × tier∈{internal_eval,c_end_display} × 授权控制状态∈{missing, 显式 0, 配齐} = **15 组合**；另两条全局断言（无 fail-open 组合、维度覆盖）。
- 判据：①`tier!=internal_eval` 且 flags 缺失/0 → 拒启（不 listen）；②放行组合必须真实监听且 hold/audit/sha 三者 true；③拒启原因必须 ∈ `BLOCKING_REASONS`（`config_mismatch`），不允许静默放行；④`internal_eval` + 缺失时默认 hold/audit=true（E2E_MODE 不改默认值），显式 0 仅 internal 档允许。
- 证据：`tests/data/acceptance/artifacts/kd-ent-01-startup-matrix-20261104T1220Z.md` sha256 `bf4a87df9eabe492435e25d953570c2e901aea20e99f3115169b877128d99f44`（15 条 tsx 输出逐条表 + 判据 + 对应关系）。
- 状态（commit-bound，2026-11-04T12:25Z）：绑定 commit `471cec31f1e61382dff248f73f03d86c3bd0e997`（包含 A3 修复 `f9e5506`；干净 worktree，跑前 `git status --porcelain` 为空）；`pytest tests/contract tests/data` = **191 passed / 2 warnings**，矩阵 **18 passed**（15 组合 + 2 全局 + 1 静态回退断言）。证据 `artifacts/kd-ent-01-startup-matrix-471cec3-20261104T2025Z.md` sha256 `c2d01d3eeb17463aaf8f6b251414e43e76eedada3c12fafe2889f56ae1d67ed2`。
- **绑定 commit**：旧证据 `artifacts/kd-ent-01-startup-matrix-20261104T1220Z.md`（sha `bf4a87df…`）已标 `preview/uncommitted-tree`（侧车 `.PREVIEW.md`，原字节不动）；A3 提交后必须在干净 HEAD 重跑，产物命名 `kd-ent-01-startup-matrix-<commit7>-<UTC>.md` 并记录 `git rev-parse HEAD`。
- 第 4 条断言（H5 m03552）：`test_e2e_mode_does_not_participate_in_hold_audit_defaults` 直接读 `services/market/src/config.ts` 的 `entitlementHoldCheck:`/`entitlementAuditEnabled:` 赋值表达式，出现 `e2eMode`/`E2E_MODE` 即红。

### 7.14 B1 新增三接口的契约覆盖（A0 market 0.4.0 / watchlist 0.3.0，2026-11-05）

- `REQUIRED_META` 增：`market:getLimitLadder={adjustment,disclaimer}`、`market:getInstrumentPageSummary={disclaimer}`、`watchlist:getWatchlistReview={adjustment,disclaimer}`。
- provider 样本：`specimens/provider/{getLimitLadder,getInstrumentPageSummary,getWatchlistReview}.json`；consumer 期望：`specimens/consumer/` 同名三件。
- 语义钉点：`getLimitLadder` 无数据返回 200+空列表+gaps（不 404）、`rule.price_basis=none` 且 meta.adjustment=none、ST 只进 `excluded_st`；`getInstrumentPageSummary` 五段各一次、`availability=restricted` 段不得带 summary/data_refs、部分受限仍 200、页面级全受限才 403（`ENTITLEMENT_RESTRICTED`）；`getWatchlistReview` 空自选 200 + portfolio=null、adjustment 仅 none|qfq、meta.adjustment==data.adjustment、缺口用 BENCHMARK_PENDING。
- 自证：`test_provider_contract.py::test_page_summary_restricted_sections_carry_no_values`、`test_all_restricted_page_summary_is_403`。
- 状态（2026-11-05T16:45Z，HEAD `6266e47`）：`pytest tests/contract` = **63 passed**；`pytest tests/contract tests/data` = **193 passed / 2 warnings**。契约与 generated 由 A3 `6266e47` 提交入库（A0 确认此后未再改 schema）；复验即对该 commit 树。

### 7.15 研究数据来源边界门禁（H4 m03988/m04083，A13 release-gate `b3b4248`）

- 被测工具：A1 `services/ingest/tools/check_research_source_boundary.py`（A1 `bc118ce`），A11 **薄封装** `tests/data/acceptance/check_research_source_boundary.py`（commit `65f2e90`，sha256 `5345151f5731c0949ddc4a71d2b859cde391056cb42d81ae1630c00df96f8ff9`），不复制实现、不修改 A1 脚本。
- 输入：A1 tracked smoke 产物 `services/ingest/var/research-ods-smoke`（11 个研究 endpoint + `_meta/research_sources.jsonl`）与 `research-ods-smoke-audit`（manifest 单事件）；支持 `--ods-root`/`--manifest-root` 覆盖，默认不改路径。
- 断言：正样本 exit 0；负样本①mirror 批次 `display_safe=true` → 非 0 且点名 mirror；负样本②`research_sources.jsonl` 出现 `token` 键 → 非 0 且点名 credential/token；ods root 不存在 → exit 2。
- 退出码 0/1/2 原样透传，release 步骤只认 0；`--evidence` 运行时生成 md（`tests/data/acceptance/artifacts/research-source-boundary-*.md` 已 gitignore，不入库）。
- 实跑（2026-11-05）：正样本 rc=0；负样本①rc=1、②rc=1；缺 root rc=2。A13 已接 `.github/workflows/release-gate.yml` §7.3（`set -o pipefail` + tee，无 `|| true`，失败上传 `research-boundary.out` + evidence）。
- 与 `check_display_safe_failclosed.py` 保持两个脚本：一个验 manifest/display_safe 派生，一个验来源边界，失败原因分开定位。

### 7.16 M04 时点限价规则：A11 参考实现与 golden 逐条对照（H4 m04083）

- 口径来源：`docs/metrics/P0-metrics.md` §6 + `agents/decisions.md` L118/L119/L120；H4 2026-11-05 已签（M04 + RES-05 取整）。`tests/data/quality_policy.yaml` 增 `limit_rules`（时点/板块/注册制前 5 日/首日/北交所开市/S 股），`decision_refs` 含 L118/L119/L120。
- 参考实现（独立于 warehouse）：`tests/data/quality_lib.py` 的 `limit_pct_for` / `quote_unit` / `limit_prices` / `limit_status_for`；`evaluate_case` 的 BIZ-01 在 `limit_pct=NULL` 时不评估（首日/注册制前 5 日/北交所开市前不得错标涨停）。
- 取整：沪深 A 0.01 half-up；北交所 43/83/87/88/92 涨停 floor、跌停 ceil；沪 B 900xxx 0.001 half-up；深 B 200xxx 0.01 half-up。
- 逐条对照：`tests/data/acceptance/artifacts/limit-rule-crosscheck-20261105T1415Z.md`（sha256 `35854d212edd1bf59039b3e0beb0b45869ff1a71179cfdb4fdde63d32eaf9414`），G25–G37 / N10–N12 共 14 个 case、33 个 bar 行，**0 差异**；G33/G34 是 `research_batches`（stk_limit，RES-05 由 A2 pipeline 评估），A 股 bar 参考实现标注不适用。
- BSE 样本：golden 覆盖 43 段（G04）与 83 段（G10/G30/G31）；87/88/92 段无 golden 样本，按同规则实现。
- 状态（2026-11-05）：`pytest tests/data` = **150 passed / 1 warning**；`pytest tests/contract tests/data` = **213 passed / 2 warnings**。

- 补充（H4 m04155）：B 股/北交所无 bar 路径覆盖，新增独立单测 `tests/data/test_limit_prices_unit.py`（11 passed，不依赖 golden）：沪 B 900xxx 0.001 half-up、深 B 200xxx 0.01 half-up、北交所 920/43/83 涨停 floor/跌停 ceil、主板 S 股 5% 进位；证据 `tests/data/acceptance/artifacts/limit-prices-unit-20261105T1425Z.md` sha256 `0ac07a2d13d1c1bd309e66605318cb7dca12fbe63dc858034d88b27897715119`。`pytest tests/data` = 161 passed / 1 warning，全量 = 224 passed / 2 warnings。

- **C01 红灯已闭合（2026-11-05T14:10Z）**：A1 `36f36ee` 曾在 `services/ingest/src/market_ingest/sync.py:1374` 用 `item.get('ts_code')` 拼 blocked 事件摘要，C01 判源格式泄漏（223 passed + 1 failed）。A1 按裁决 1 修复于 commit `5a9ee34`：适配层新增 `research.sanitize_consistency()` 归一为 canonical `{instrument_id:"EXCH:CODE", exchange, flags, known}`，`sync.py` 只读 canonical 字段；未申请豁免、未改扫描条件。复跑：C01 **3 passed**；`pytest tests/contract tests/data` = **224 passed / 2 warnings**（2026-11-05T14:10Z）。状态转绿。


## §7.17 AI 域契约脚手架（KD-AI-INF-01 / A0 m04265，2026-11-06）

- 覆盖：`contracts/ai/openapi.yaml` **4 个 operation**（`createAiAnalysis` / `getAiAnalysis` / `streamAiAnalysisEvents` / `createAiChat`），provider specimens 4 个、consumer specimens 4 个；全仓 operation 合计 14（shared 0 + market 5 + fundamental 1 + watchlist 4 + ai 4）。
- `REQUIRED_META`：`ai:createAiAnalysis`/`ai:getAiAnalysis` = `{source, entitlement, disclaimer}`；两个 SSE operation = 空集（200 是帧文本，无 JSON 信封）。
- `STREAMING_RESPONSES`：两个 SSE operation 的 200 必须 `text/event-stream` + schema `type: string`，不得套 `{data, meta}`；`NO_ENVELOPE_RESPONSES`：`createAiAnalysis` 202 只允许 `analysis_id + status`，禁止带 meta。
- 基线：`tests/contract/baselines/v1/ai/openapi.yaml` 于 2026-11-06 首冻（A0 请求、A11 落；sha256 记入 `baseline_manifest.json` 的 `files["ai/openapi.yaml"]`，并在 `notes` 标注 ADDED_AFTER_V1）。v1 四域基线哈希未动；ai 之后的破坏性变更照常走 waiver（当前 `ALLOWED_ERRORS["ai"] = set()`）。
- provider 契约测试支持 SSE：按契约 `response_content_type` 分支——SSE 样本必须是帧文本字符串并按 `type: string` 校验，错误仍是 `application/problem+json` + P0 错误码。
- G-IMPL 实时门禁支持 SSE（LIVE-02/03/09）：文本帧只看媒体类型、非空、schema（string）；不允许 consumer 对 SSE 声明 JSON 依赖字段。
- G-IMPL 自检 stub 修正：同一 operation 的多个 consumer call 共享 path 时（createAiAnalysis 的 200/202），按请求体精确匹配；SSE 响应按样本 `media_type` 回放帧文本。
- 状态：`pytest tests/contract` = **67 passed / 1 warning**；`pytest tests/contract tests/data` = **228 passed / 2 warnings**（2026-11-06）。

## §7.18 config / approval 内部域契约脚手架（A0 m04467 / b73c293，2026-11-06）

- 覆盖：`contracts/config/openapi.yaml` **10/10 operation**、`contracts/approval/openapi.yaml` **6/6 operation**；provider + consumer specimens 各 16 份（config 10 + approval 6）；全仓 operation 合计 **30**（market 5 + fundamental 1 + watchlist 4 + ai 4 + config 10 + approval 6）。
- 内部域短路（ADR-001 D4 例外）：路径必须 `/v1/internal/*`、2xx 必须 `application/json`、成功响应**不套** `{data,meta}`、meta 若出现不得引用 shared `ResponseMeta`；`test_meta_semantics_from_shared` 跳过内部域。
- `REQUIRED_META`：`config:*` 与 `approval:*` 全为 `set()`（`test_success_envelope` 对内部域另走闭合对象断言）。
- 基线：`tests/contract/baselines/v1/{config,approval}/openapi.yaml` 首冻并登记 `baseline_manifest.json`（ADDED_AFTER_V1）；`ALLOWED_ERRORS["config"]=set()`、`["approval"]=set()`。
- 409/412：`CONFLICT`、`PRECONDITION_FAILED` 进 `P0_ERROR_CODES`（internal-only，A0 已在 shared 0.2.3 Problem description 与 ADR-001 D4 同步为 10 码，H2 追认待办）；`CONFLICT` 样本使用 A0 新的独立 object 冲突体（不再 allOf Problem），可带 `diff`/`approval_ref`/`current_status`。
- provider 测试的 `repo.parameters()` 修正为 path-item 级 + operation 级合并（同名同位置后者覆盖），修复内部域 path/query 参数误报。
- G-IMPL 自检 stub 补 `do_PUT`/`do_PATCH`；clean stub 覆盖内部域 200（含 ETag 语义由 `If-Match` 请求反映，不在样本断言内）。
- 状态（2026-11-06，HEAD `6bc0ade`：shared 0.2.3 + config/approval + ADR-001 H2 会签）：`pytest tests/contract` = **67 passed / 1 warning**；`pytest tests/contract tests/data` = **228 passed / 2 warnings**；2 warning 为 approval `decideApproval`/`evaluateApproval` 的 `response-body-all-of-removed`（A0 冲突体从 allOf 改为独立 object 的非破坏性观察项，不登记 waiver）。
- 错误码冻结：H2 2026-11-06 已书面追认 `CONFLICT`/`PRECONDITION_FAILED`（shared 0.2.3、ADR-001 D4 10 码）；`P0_ERROR_CODES` 注释已同步，`test_error_code_set_is_frozen` 在 HEAD 绿。

## §7.19 P2 residual：冲突体字段必须复用 shared Problem（H2 2026-11-06，截止 2026-11-20）

- 台账：rule=`conflict-problem-fields-reference-shared`，owner=A11，deadline=2026-11-20（v1 冻结前必须落），状态=**已落地（2026-11-06）**，触发来源=A0 m04640。
- 规则：任意域中名字以 `ConflictProblem` 结尾的 schema，其 `type`/`title`/`status`/`code` 必须**字段级** `$ref: ../shared/openapi.yaml#/components/schemas/Problem/properties/<field>`；内联复制即红灯。新增第三处冲突体（任意域）自动纳入，不需要改测试。
- 门禁：`tests/contract/test_contract_lint.py::test_conflict_problem_fields_reference_shared_problem`（当前检查 Config/Approval 两处 × 4 字段，并要求 `$ref` 可解析）。
- 自证：`tests/contract/test_gate_selfcheck.py::test_inlined_conflict_problem_field_turns_red`——把 `ConfigConflictProblem.type` 改成内联 `{type:string,minLength:1}` 后 lint 必须红灯且归因到该门禁。
- H2 观察项（不动作）：`evaluateApproval`/`decideApproval` 的 `response-body-all-of-removed` warning 属 409 冲突体从 allOf 改独立 object 的非破坏性观察；等 config/approval 出现首个消费方再重新首冻 + 更新 `baseline_manifest.json`，现在不登 waiver。
