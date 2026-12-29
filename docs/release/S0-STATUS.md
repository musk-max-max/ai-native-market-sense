# S0 状态快照（2026-11-04 08:45，Lead 亲验）

> 本文件只写**我本人执行过命令验证过**的事实。agent 自报未复核的，标注「自报」。

> **2026-12-18 增补**：正文是 2026-11-04 的历史快照，**原样保留不改写**（它是当时的事实）。
> 其中已被后续工作推翻的判断（「仓无 git remote」「CI 从未在真实 runner 跑过」「E2E 11 passed」等）
> 一律在文末「§2026-12 状态增补」中按「旧结论 → 当前事实 → 证据」三列更正。
> **读当前状态请直接跳到文末，不要只读正文。**

## 一、当前可运行的东西

| 层 | 状态 | 证据 |
|---|---|---|
| 数据链路 | ODS → DWD → 质量门禁 → serving → API → H5 | 坏数据 quality 80/black，`load` 退出 3 且**不连库**；好数据 100/green |
| 真栈 | 本机 Postgres 16 + API 8081 + Web 3000 | `/healthz` 200，`/v1/instruments/SSE:600519/quote` 200 |
| E2E | **11 passed / 1 skipped**（P0-10 已转绿） | 真栈 19 条合成录制；唯一 skip=P0-11 hold；详见 `tests/e2e/E2E-RUN-2026-11-04-native.md`（path+sha256 为准） |
| 单测 | `258 passed, 1 skipped`（根，Lead 2026-11-04 亲跑 13.7s）+ `133 passed`（ingest） | `pytest tests/contract tests/data warehouse/tests` |
| 类型 | `pnpm -r typecheck` 5/5 Done | api / market / web-h5 / ingest / api-client |
| 契约 | 4 域 OpenAPI + 生成客户端 | oasdiff 无破坏性变更，redocly 0 error |

## 二、必须说清的三条限制（别读成"完成了"）

1. **M2 演示用的是合成数据。** 截图里 `SSE:600519` 收盘 10.30，来自 `data/golden/p0_bars20.yaml:32`；真实 2024-01-04 收盘约 1685。M2 证明的是**链路通 / 契约一致 / 护栏生效**，不证明数据正确。
2. **F1 数据授权未取得**（时间盒 2026-11-12）。当前 `entitlement.tier=internal_eval`，C 端不渲染行情。11-12 后仍未取得 → 服务端拒答，不是降级。
3. ~~**CI 从未在真实 runner 跑过**（仓无 git remote）。5 个 workflow 只过 actionlint；`helm` 渲染与 oasdiff 破坏性 diff 两处 skip 属环境缺件。~~ **已过时（2026-12-18 更正）**：仓已有 `origin`（github.com:musk-max-max/ai-native-market-sense）与 `ecs` 两个 remote，origin/main = `b0499ef`（2026-11-24）；本地 main 领先 origin 32 个提交。workflow 从 5 个增至 7 个 job 组，见文末 §2026-12 增补。

## 三、11-12 门禁（8 + 4 条，H5 按此签）

**entitlement**：①到期 fail-closed（quote/bars/fundamental 三路径分别断言）②配置非法→启动失败（退出码≠0 且端口未监听）③`(c)` 白名单 7 字段 ④hold/stale 生效 + 403 不可复用 + 凡含 `meta.entitlement` 的响应 `no-store` ⑤渲染无占位、四原因文案一致 ⑥事件可回指且幂等（含 hold set/clear 与 deploy）⑦前端无可绕开关（A19 攻击必须失败）⑧裸启动 → 403 + `internal_eval`

**限流**：①第 61 次 429 + `Retry-After` 整数 ≥1s ②problem+json `RATE_LIMITED` ③伪造 XFF 不换桶 ④文案不露内部码

当前：PASS 4.5 条；FAIL 1（no-store）；BLOCKED 3（hold/stale、事件、限流）。

## 四、唯一硬依赖

| 依赖 | owner | 卡住什么 |
|---|---|---|
| `audit.entitlement_events` / `control` 迁移 | A13（A5/H3 review） | A3 写事件、A11 三条断言、H5 签字 |
| api 出口层两件套（no-store + 限流） | A0 | 门禁 #4 与限流桶 |

## 五、等用户决定

1. **11-12 授权主体**：以哪个主体签、有没有资质。→ **已决（L245，2026-12-29 owner 接任裁定）**：官方协议（doc_id=405）明文排除商业/转让/第三方（二.5/二.6/二.3/二.4），**三件①/②「补齐」目标不成立**（结构性事实，非待办缺口）；现有 token 实测为 mirror 发放（官方端点 40101 无效），三件③（权限表）须向 mirror 索取。**G1=接受现状 + 不关闭 + 风险受限**；取数半 residual（SEC-011）保留未闭环、不阻塞 go-live（L242）；数据授权半发布签字=不签（永久性约束）。
2. **是否接 git remote**：不接则 CI 永远「未验证」，H5 不签发布。→ **已决（接）**：`origin` 与 `ecs` 均已配置，origin/main 已推到 `b0499ef`；但**本地 main 领先 32 个提交未推**，见文末 §2026-12 增补。

## 五、今天新增的裁定（`agents/decisions.md`）

| 编号 | 一句话 |
|---|---|
| L41 | `ioredis` 批准（限流须跨副本共享）；oasdiff 报不出"删 optional response property"是门禁的洞 |
| L42 | `display_safe` 不许路径信任，改证据式合取派生，默认 false |
| L43 | manifest 完整性由**读取方**验证（`prev_hash`/`head` 链），不由写入方声明 |
| L44 | hash 只能脚本重算；`E2E_MODE` 生产拒启；清单不得代人签字 |
| L45 | 不自写 differ，用 oasdiff `--severity-levels`；两处门禁口径必须同一个文件 |
| L46 | `APP_PROFILE` 缺省 prod，开发必须显式声明；`NODE_ENV` 退出安全判定 |
| L47→L48→L49 | `reason` 最终单列 6 值；我改判两次，教训写在 L49 末尾 |
| L65 | 降级原因唯一真源 = `docs/reference/entitlement-reasons.json`，代码从文件读，散文里并列两个真源谁先被读到谁赢 |
| L68 | `002_audit_gap.sql` 补库级 CHECK（jsonb 漏字段不报错 = 检测侧 fail-open） |
| L74 | 状态词表唯一 PASS/PARTIAL/FAIL/PENDING-H5；PASS 只由 A11 事实 + H5 签字产生 |
| L75 | 引用文件前必须亲验（存在/size>0/sha256）；裁定材料不得出现未经亲验的量化数字 |
| L76 | `MARKET_NOW` 冻结时钟 = 等价绕过时间盒 → prod 拒启；`ENTITLEMENT_AUDIT=0`/`EVENT_PAYLOADS_PATH` 同罪 |
| L77 | #4 真实缺口是「没有超时」不是「造不出环境」——`plugin.ts:97` Pool 无超时，黑洞下 403 都到不了 |
| L78 | H1 成本裁定：A 路直接过 / B 路 8–30 万要重签 / C 路范围降级须留痕；**git remote 缺失 = P0 记未发布** |
| L79 | H2 纠正：L6 第三条不变式**已在**（非待办）；ci-gate 不得无条件打印「CI 通过」；P0-10 已转绿 |

## 六、唯一硬依赖（等决策）

`entitlement.tier` 停在 `internal_eval` ⇒ 恒 403 ⇒ **C 端页面为空**（连证券名称都取不到，基础信息还须来源解耦）。
时间盒 2026-11-12。三条路：A 拿 tushare 商用+再分发授权 / B 找持牌数据商转授权（8–30 万/年）/ C 降级为非行情工具。

## 门禁 #7 红队（2026-11-04）

- 结果：46 checks → 44 BLOCKED / 1 LEAK（R4，条件性）/ 1 INFO；**无 BYPASS**。
- **状态：#7 = `PARTIAL`（`L74` 四列清单）**
  - 已证：A19 动态攻击 46 项机器结果（44 BLOCKED / 1 LEAK→R4 已修 / 1 INFO，每项含 observed 响应）+ 5 张截图 + REPORT §3 样例；R4 修复后 `TRUST_PROXY` 启动拒绝 4/4、R4 FAIL→PASS。
  - 缺① 原始 HTTP 日志：`artifacts/http-attempts.jsonl` 现为 0 字节（`cases/api.mjs:17-20` 每次 run truncate；且被删前仅 2 行）→ **需 A19 全量重跑重建，owner A19，证据入 v3 后记 path+sha256**。
  - 缺② 公网 ingress（`/v1` 之外外部 404）→ owner A13，需 staging。
  - **release note 措辞**：「46 项机器结果 + 截图；原始日志重建中（residual, owner A19）」。**不得写「100+ 条原始往返」——那是我未经核实给出的数字，已作废。**
- **仍未覆盖**：条件 2（ingress 覆写而非追加 XFF）需 staging；条件 3（helm 静态守卫）不在攻击环境，已由 A0/A13 单测+helm 4.3.1 交叉验证替代，**不记为攻击侧证据**。
- 证据口径：受限态判定只认隔离栈（18182–18187/3200–3201）+ 独立库 `market_sense_a19`；本机 8081 为有效态 demo，不得作未授权证据。

## 11-12 门禁回执（2026-11-04 09:16，A11）

**entitlement 8 + 限流 4 = 12/12 有证据**（a13_verify @ 002 `c118eeb3`，API :18095–18099）。证据包 `tests/data/acceptance/artifacts/11-12-evidence-20261104.tar.gz` sha256 `feda377a0d31ce6076241b2153618033560a9c6b79c13b3db924a6ce928391d0`（同目录 `SHA256SUMS`；原 `ea10e5fc…` 作废——tar 先建、后改 CI_MOUNT），明细 `tests/contract/CI_MOUNT.md §7.7`。日常门禁 `pytest tests/contract tests/data` = **136 passed / 1 warning**。

**本次未取证 3 条（不得计入 PASS）：**
1. #5 的 DOM/渲染层数值泄漏断言 —— 属 A12 `tests/e2e` 域，A11 未执行。
2. #7 公网 ingress（`/v1` 之外外部 404）—— A13 未配 `PUBLIC_BASE_URL`；H5 对 R4 的书面风险接受未落（R4 已修复，引用 A19 修复后 PASS）。
3. #4 的 control「真实网络不可达」P95 —— 最终复跑未含，仅早前记录与 fake-control harness。

**仍未闭合（非 A11 域）**：真实 GitHub runner 首跑（仓无 remote）；`docker compose build` / 镜像构建未验证；H4 授权三件（11-12 到期）。

| **L78** | H1：授权主体代价（A=1万/年在预算内直接过；B=8-30万/年需 H1 重签+再分发条款；C=个股页降基本面+自选+免责）；合成数据三条（明写合成/不进 release note/不作 DA 组证据）；**git remote 缺失=P0 记未发布，不接受「本地全绿」顶替** | 2026-11-04 |
| **L79** | H2：L6 第三条不变式已在（path-guard owns 解析）；ci-gate 否决「CI 通过」必须带例外标注；`lot_size` waiver 截止 2026-12-15 到期不续 | 2026-11-04 |
| **L80** | M04 ST 时点性 P0 用当前名称快照（无历史名称源）；未知 board fail-closed=limit_status NULL；namechange 记 P1 数据依赖 | 2026-11-04 |
| **L81** | C01 正向清单扩 `services/ingest/tests/**` + 渠道标识 `tushare`（H4 强制名）豁免；`samples/h4-audit/` 清除 | 2026-11-04 |
| **L82** | ① L52 哈希范围句：事件表按 001，JSONL 按 L52（不推翻已交证据）② 11-12 compliance 纯 DDL（clause_review 走运维角色 psql，apr_uuidv7 属 P1/A4）③ 外部校验哈希 DB canonical 文本不用 Python 重排 float ④ copy 版本裁 b：死常量不触发门禁，受限页时效显示是 bug 现在删，其余记 2026.11.5 文案清单（f56 保持）⑤ 自指哈希=坏模式，CI 只校验 manifest 覆盖率+独立复算，不扫内容十六进制串 ⑥ M04 维持 L80 ②（A1 纠偏：上游下游均无历史名称源）⑦ C01 扩 ingest/tests | 2026-11-04 |

---

## 暂停快照（2026-11-04 10:44，用户指令「暂停任务。记住当前状态。」）

**激活名单（用户 m04171/m04174）**：在岗 = H1/H2/H4/H5 + A0/A1/A2/A3/A5/A7/A11/A12/A13/A19（14 个）；休眠 = H3/H6 + A4/A6/A8/A9/A10/A14–A18。

**已发未回的请求（暂停时挂起）**：
- **H4**：A3 的 403/404 顺序变更裁决（受限档 gate-blocked 时 403 先于 404，正常档仍 404 先于 403）。A3 为修 #3 熔断（P95 1011ms→3ms）已实现方案 a，等 H4 认可或要求回退。
- **H2**：L83 C01 测试宿主排除签字（`services/*/test/**` 单数 test/ 与 `/tests/` 同等，`src/**` 强度不变）。A11 门禁保持红待签。
- **A13**：#3 封版复跑（A3 已修，本地 P95~3ms；四证 #1/#2/#4 已 PASS）。
- **A11**：v4 证据包整合（A19 G3 已重跑 45 PASS/0 FAIL/1 INFO；待 logs/ 入包 + 指针命中断言）。
- **A12**：P0-06/P0-12 + `restricted-malformed-403` 三场独立复跑（#5）。

**未决（等用户）**：11-12 授权主体 A/B/C（不说按 C 推进）；git remote（无则 H1 判 P0「未发布」）；docker 装不装（m00604/m00697）；子 agent 模型改 sense/glm（m04157，无直接接口）。

**本机真栈**：PG16@55432（`.state/pgdata`，db `market_sense`，002 迁移已跑完）；API/Web 已停；磁盘 228Gi 剩 ~10Gi。

---

## 2026-12 状态增补（2026-12-18，Lead 亲验）

> 本节是 2026-11-04 快照的更正与补充。格式：**旧结论 → 当前事实 → 证据**。
> 未标注「自报」的都是本节作者在本工作区（`/Volumes/SHANSHENG/ainative`，HEAD `5c85c06`）亲跑命令得到的结果。

### 1. 正文已被推翻的判断

| 旧结论（2026-11-04） | 当前事实（2026-12-18） | 证据 |
|---|---|---|
| 仓无 git remote，P0 记「未发布」（L78） | 已配 `origin`（`git@github.com:musk-max-max/ai-native-market-sense.git`）与 `ecs`（`lyuddu@47.120.16.239:/opt/market-sense`）；`origin/main` = `b0499ef`（2026-11-24 14:50） | `git remote -v`、`git ls-remote --heads origin` |
| CI 从未在真实 runner 跑过 | ~~无法核验~~ → **已可核验（2026-12-21）**：仓库是 **public**，`GET /repos/musk-max-max/ai-native-market-sense/actions/runs` 免 token 可读（job 级日志仍需 admin，但 run/job/step 的 conclusion 与失败 step 名可读）。当前 **run 50658896491（head `522ea0c`）= success**：lint+format / typecheck / unit / contracts / gates(G-CONTRACT+G-DATA) / path-guard / runbooks / web-quality / db-schema / iac / e2e-static / ci-gate 全绿；`e2e`（docker 真栈）仍 `continue-on-error` 且失败，按 S0 政策记 PARTIAL、不算通过。历史：workflow 406470919 在 `b0499ef` 及之前 181 次 run **0 次 success**（全部红在 `pnpm install --frozen-lockfile`：node 22.11 < vite 7.3.7 的 `engines: ^20.19.0 \|\| >=22.12.0`，见 decisions L224） | `curl -s https://api.github.com/repos/musk-max-max/ai-native-market-sense/actions/runs` → `conclusion: success`；逐 job：`…/runs/50658896491/jobs` |
| 本地 main = 唯一分支且未推送 | 本地 main 领先 `origin/main` **32 个提交**（`b0499ef` 是 `main` 的祖先）；即 2026-11-24 之后 32 个提交从未推到 origin | `git rev-list --left-right --count origin/main...main` → `0 32` |
| E2E 11 passed / 1 skipped | 本次未复跑（本机无 docker）；结论状态不变，仍属「仅本机真栈验证过」 | `docker` 命令不存在 |
| ECS 部署状态 | 本次未能复核：`ssh ecs` 返回 `Permission denied (publickey)`（本机 `id_ed25519` 被拒），无凭据可确认 `/opt/market-sense/repo` 当前 HEAD 与容器状态 | `ssh -v ecs` 日志 |

### 2. 当前可运行的东西（本工作区亲跑，2026-12-18）

| 项 | 结果 | 命令 |
|---|---|---|
| 类型检查 | **10 个 workspace 工程全过** | `pnpm run typecheck` → `TYPECHECK_EXIT=0` |
| 包级单测 | **509 passed / 0 fail**（8 个 `node --test` 包 + ingest pytest 258） | `pnpm run test` → `TEST_EXIT=0` |
| warehouse | **289 passed / 2 skipped** | `python3 -m pytest warehouse/tests -q` → `WH_EXIT=0` |
| 契约门禁 G-CONTRACT | **69 passed** | `python3 -m pytest tests/contract -q` |
| 数据门禁 G-DATA | **161 passed** | `python3 -m pytest tests/data -q` |
| 首屏 JS 预算（红线⑥） | **120.0 KB gzip / 200 KB → PASS**（vendor-react 67.2 + index 26.7 + vendor 26.1） | `node web/h5/scripts/check-budget.mjs` |
| 本地全量静态门禁 | **16 步全过**（2026-12-21 起；此前唯一红=仓库卫生，已按 L225 续期转绿，见 §4） | `node infra/ci/check-all.mjs` |

### 3. 门禁接线：G-CONTRACT / G-DATA 首次进 CI

- **旧事实**：`tests/contract/CI_MOUNT.md` §1 声明的 G-CONTRACT / G-DATA 两个 required check **从未被任何 workflow 执行**（`.github/workflows/ci.yml` 里只有 `unit` job 跑 `pnpm test`，唯一用到 pytest 的地方是 `db-schema` 与 `e2e-static` 的零星自检）。
- **后果实证**：2026-12-17 首次手工跑 `pytest tests/contract tests/data`，立刻抓出 3 个**存量失败**（C01 源格式字面泄漏 3 处 + lot_size waiver 过期连带 2 条）——**未接线的门禁等于没有门禁**。
- **当前事实**：`.github/workflows/ci.yml` 新增 `gates` job（`python3 -m pytest tests/contract -q` + `python3 -m pytest tests/data -q`，固定 `pytest==7.4.4` / `PyYAML==6.0.2` / `jsonschema==4.23.0` / `rfc3339-validator==0.1.4`，oasdiff 1.35.0 走 `infra/ci/install-oasdiff.sh`；输出含 `skipped` 直接判红），并已列入 `ci-gate` 的必绿 job 列表。**G-IMPL 仍未接线**（需 docker 真栈 + `A11_IMPL_TOKEN`）。
- 本地门禁步数：`infra/ci/check-all.mjs` 从 15 步增至 **16 步**，新增「ADR-003 seed Job 守卫」（`infra/ci/check-seed-job.mjs`，16 项断言），CI 的 `iac` job 同步跑。

### 4. 仍然红着的门禁（存量，未解决）

**仓库卫生（`infra/ci/check-repo-hygiene.mjs`）**：两个证据 tar 的 allowlist 条目 `expires_at: 2026-12-15` 已过期。

> **2026-12-21 更新：已续期，本步转绿。** 两个 tar 的 sha256 与首签逐字节一致（`f1e6f8e4…` / `75f89a2d…`），失败的只有到期判断；按 decisions **L225** 把 `expires_at` 续至 `2027-06-30`（H4 休眠，L0 依 L224 全权授权落账），**未改门禁代码**（`APPROVERS` 与「agent 不能自批」注释原样保留）。`node infra/ci/check-all.mjs` → **16 步全过**。到期前的正解仍是把证据包迁发布产物存储（下面 ②）。

- 文件：`tests/data/acceptance/artifacts/11-12-evidence-20261104-v6.tar.gz`（3.9 MB）、`…-v7-2523256.tar.gz`（3.9 MB）；上限 2 MB。
- **不能直接删**：`tests/data/test_evidence_manifest.py`（v7 四元组 / predecessors 断言）与 `test_pack_matches_head.py` 直接读这两个 tar，删了 G-DATA 立刻红。
- 脚本规则（`check-repo-hygiene.mjs:17/:93`）：`approved_by` 只接受人类席位 `H4/H5/H1/H2`，**注释明写「agent 不能自批」**；到期即红，续期必须人类重新批准。
- 因此这条**需要 owner/H5 决策**，三条路：① 人类席位签字续期（allowlist 只改 `expires_at` + `approval_ref`）；② 按 allowlist `notes` 的原计划把证据包迁出仓库到发布产物存储，同时改 `tests/data` 的取证方式（改成读外部 locator 或标记为可选证据）；③ 关闭该条豁免并把两个 tar 移入 `tests/fixtures/` 之外的历史归档（**不建议**，等于用前缀绕过 2 MB 上限）。
- **本次未动**：不改脚本、不改 allowlist、不删文件。任何绕过这条人类席位门禁的做法都会让「2 MB 上限」形同虚设。

### 5. 本会话已闭合的遗留（与本节同期）

- **lot_size waiver 消解**（decisions L45/L79/L87 口径：到期用新 baseline 冻结消解、**不续期**）：`contracts/market/openapi.yaml` 冻结为 `tests/contract/baselines/v1/market/openapi.yaml`（sha256 `40604ff8…e2a62`，0.4.0，旧基线 0.1.0 = `0681b5aa…99dac`），`baseline_manifest.json` 更新哈希并新增 `refreeze_log`，`test_contract_diff.py` 的 `ALLOWED_ERRORS['market']` 置空，`waivers.yaml` 台账清空并保留消解链记录。复跑：contract 69 passed、data 161 passed。
- **ADR 签字头对齐**：ADR-001/002/003/005 的 `H2 签字 PENDING` 已按 `agents/decisions.md` «OWNER-AUTH（m24068）» 改为 `L0（owner 授权 m24068 代签）`，日期 2026-12-15。ADR-007/008 含 owner 决策待定项（q3 决策权），**未代签**。
- **ADR-003 与实现对齐**：ADR-003 原文要求「P0 无常驻 worker，只有一次性 seed Job」，而 chart 长期是反的（常驻 `Deployment` + `command: ['node','dist/worker.js']`，该入口全仓不存在；ADR 要求的 seed Job 一个都没有）。已删 `deployment-worker.yaml`/`worker-pvc.yaml`，新增一次性 `seed-job.yaml`（`restartPolicy: Never`、`backoffLimit: 0`、`activeDeadlineSeconds` 有界、helm hook + `before-hook-creation`）+ `seed-pvc.yaml`（审计 manifest 持久卷，`resource-policy: keep`），镜像改指真实存在的 `services/ingest/Dockerfile.prod`（入口 `production-sync.sh`）；`seed.enabled` 默认 `false`，开启时 `secretName`/`persistence` 缺则渲染期 `fail`。新增守卫 `infra/ci/check-seed-job.mjs`（16 项全过），并把 ADR-003 里**空转的旧守卫**（本机无 `rg`；正则 `worker.*replicas` 与模板 `{{ .Values.worker.replicaCount }}` 反序匹配不到 → 实测 GUARD=PASS 是假绿）换成可执行门禁。runbook 新增 `docs/runbook/ingest-seed-rerun.md`（RB-SEED-001）。
- **C01 源格式泄漏**：`warehouse/dwd/build.py:545`、`warehouse/dwd/schema.sql:690`、`warehouse/load.py:446` 三处**中文注释**里写了字面 `ts_code`，被 `test_c01_source_format.py` 正则命中（不是真实数据面泄漏）。已改为「代码」并注明 C01 禁源格式字面。

### 6. go-live 卡点状态（2026-12-18）

| 卡点 | 状态 | 归属 |
|---|---|---|
| G1 tushare 授权三件 | **已裁定（L245，2026-12-29 owner 接任）**：官方协议（doc_id=405）排除商业/转让/第三方 → 三件①/②「补齐」目标不成立；三件③（权限表）须向 mirror 索取（官方不认现有 token，实测 40101）。**G1=接受现状 + 不关闭 + 风险受限**；数据授权半发布签字=不签（永久性约束）。 | owner（L0 接任裁定） |
| G2 AI-1/2/3 | **已闭环（2026-11-17）**：L199 批量签发落账 `docs/compliance/signoff-2026-11-17.md` 第 1/2/3 项 status=approved + signed_by=Mask (001)（owner m07606/m07611 授权代填），证据锚：AI-1 HTTP 16/16 + SSE 32/32 PASS（decisions L139/L144）+ ai tests 42 pass；AI-2/3 computed-style PASS 19/19（commit 7f37a8e）+ 视觉证据 verdict=PASS 19/19（19b94a4）+ 13px 字号修复（9562a04）+ A6 渲染路径（a4b5659）+ fixture absent-state（7012b4f）。**更正说明**：本行 2026-12-18 曾记「工程证据仍缺（ai-as-of testid、无 as_of 不渲染负例、13px 字号）」，经 2026-12-29 复核确认三项均已入库（testids.ts:46 aiAsOf、AiTextSlot.tsx isValidAsOf fail-closed、tokens.css:45 --fs-caption:13px），且 signoff 已批准——该表述为文档过时，特此更正。 | 工程侧→H3 已签（L199） |
| G3 F1 取数合规 | **对外语义满足/关闭（L242，2026-12-29 裁定路径 (c)）**——C 端展示面无 tushare 衍生（`platform_user_data` 自选 + 合规文案 + AI 卡 G2 CLOSED），三层隔离闸（entitlement 恒 403 `internal_eval` + `display_safe=false` 过滤 + mirror 批次禁 `display_safe=true`）真栈证据 kd-ent-01 + 11-12-f1-dom 两包 10 场景全 PASS；**取数半 residual（SEC-011）保留未闭环、不阻塞 go-live**（**L245：结构性**——官方协议排除商业授权，三件①/②不成立；三件③须向 mirror 索取） | L0 已裁定（owner「go，自己决定」授权） |

**结论口径**：S0 仍未完成。工程侧门禁已比 2026-11-04 硬得多（G-CONTRACT/G-DATA 接线、ADR-003 守卫从空转变为实跑、契约 waiver 台账归零、**CI 在真实 runner 上首次全绿**），仓库卫生的两次人类签字已于 2026-12-21 由 L0 依 L224 全权授权落账（L225 续期 allowlist、L227 让 H5 证据 transcript 入仓）。**2026-12-29 复核更正：G2（AI-1/2/3）已于 2026-11-17 闭环（signoff-2026-11-17.md §1/2/3 approved，L199 落账）；G3 对外语义经 L242 裁定满足/关闭（路径 (c)：C 端展示面无 tushare 衍生，架构隔离 + 真栈 403 证据）**；**G1 已于 L245（2026-12-29 owner 接任）裁定「接受现状 + 不关闭 + 风险受限」**——官方协议排除商业授权，三件①/②「补齐」目标不成立（结构性事实，非待办缺口）；三件③（权限表）须向 mirror 索取。G1 的 residual（SEC-011）经 L242 确认**不阻塞 go-live**（C 端不展示 tushare 衍生），数据授权半发布签字=不签（永久性约束）。
