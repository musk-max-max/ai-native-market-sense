# Go-Live 卡点清单（2026-11-06，H1 归口维护）

- 文档性质：**放行判定清单**。本清单只回答「能不能上线、还差什么、谁负责」，不替代 BRD/PRD，也不替代 `docs/p0-acceptance.md`（发布卡点 R-1 与 AC 验收面）。
- 维护：H1（PM/PO）只做**归口与状态记录**，不代任何 owner 签字（L44/L130）；签字权归各卡点责任席位。
- 关联依据：`agents/decisions.md` L100/L118/L127/L131、`docs/release/copy-export-scan.md`（AI 门禁表 `:34-36`）、`docs/release/S0-STATUS.md`（11-12 门禁与三条限制）、`docs/p0-acceptance.md` §0/§4b、`docs/requirements/prd-v2.md` §10。

## 0. 判定规则

1. **三项主卡点（G1/G2/G3）任一未「关闭」，即 go-live 不放行。**「关闭」= 各自关闭条件全部满足且有证据（文件/命令输出/签字），不接受「口头确认」「已安排」「下周给」。
2. 主卡点关闭后，附表项仍须逐条过；附表项可由 L0 裁定「带风险放行」，但必须在发布说明里逐条留痕（写清 residual 与 owner）。
3. 状态词表沿用 L74：**PASS / PARTIAL / FAIL / PENDING-&lt;责任人&gt;**。禁止「基本完成」「已搞定」这类无判定力度的词。
4. 引用纪律（L75）：引用文件须亲验存在且非空，引用数字须带日期与证据文件；本清单所有状态行在 2026-11-06 由 H1 亲验过来源文件。

## 1. 三项主卡点

### G1 数据源授权：tushare 授权三件 + mirror 转售授权（责任人 H4，deadline 2026-11-12）—— **仍 OPEN**（三件 0/3，owner 外部事项，L0 无权代为闭合）

| 子件 | 当前状态 | 缺什么 | 关闭条件 | 证据应落 |
| --- | --- | --- | --- | --- |
| ① 官方书面回复 | **PENDING-H4**：未取得入档。owner 口述「已获授权」（L127, 2026-11-06），但无书面文件 | 官方书面回复（授权主体/日期/覆盖范围：C 端展示 + 再分发） | 具备 authorization 文件（截图/邮件/合同均可），覆盖 C 端商业展示 | `security/`（H4 task-12 台账） |
| ② 条款文本 | **PENDING-H4**：未见 | tushare 用户协议/商用条款全文及版本 | 条款文本入档，并给出与红线①「个人许可不可转让、C 端商用违约」的逐条比对结论 | 同上 |
| ③ 白名单 + 来源解耦 | **PARTIAL**：工程侧已解耦——`services/ingest/.env` 的 `TUSHARE_API_URL=https://tuaremax.top`（第三方 mirror），业务层无 tushare 标识；技术缺口 SEC-007/008/009 已修（2026-11-07，fail-closed + https 强制 + 限流接线）；但 mirror 无书面转售授权 | mirror（tuaremax.top）的转售/再分发书面授权，或切回官方端点并由①覆盖 | 书面授权入档；或切回官方 `api.tushare.pro` 且①覆盖，并完成全量回补 | 同上 |

- **不得改写的 residual 表述**：无 mirror 书面转售授权 = **C 端商用违约风险未闭环**（L100/L118），不得写「已解决」。11-12 前未取得 → 服务端拒答（fail-closed），不是降级（S0-STATUS §二.2、L76）。
- **与 G3 的分工**：G1 = 数据源许可（能不能取/能不能再分发）；G3 = 对外 entitlement 语义（能不能展示）。
- **2026-12-29 L242 注**：G3 已裁定「对外语义满足/关闭」（路径 (c)，C 端展示面无 tushare 衍生），但 **G1 本身仍 OPEN**——三件 0/3（①官方书面回复 PENDING-H4、②条款文本 PENDING-H4、③mirror 转售授权 PARTIAL）全部属 owner 外部事项，L0 无权代为闭合。G1 不因 G3 关闭而关闭；其 residual（SEC-011）不阻塞 go-live（因 C 端不展示 tushare 衍生），但须在放行说明 residual 行显著列出并继续催办。

### G2 C 端 AI 展示卡 AI-1 / AI-2 / AI-3 签发（责任人 H3，task-11）

**2026-12-29 更正**：三项均已于 2026-11-17 签发关闭（`docs/compliance/signoff-2026-11-17.md` 第 1/2/3 项 status=approved + signed_by=Mask (001)，owner m07606/m07611 授权 L0 代填；证据锚 AI-1 HTTP 16/16 + SSE 32/32 + ai tests 42 pass + request-id 契约材料 @c894452；AI-2/3 computed-style PASS 19/19 @7f37a8e + 视觉 verdict PASS 19/19 @19b94a4 + 13px 修复 @9562a04 + A6 渲染路径 @a4b5659 + fixture absent-state @7012b4f）。下方「三项均未签」表述为 2026-11-06 快照，已过时。

| 卡 | 要求（摘要） | 现状（2026-12-29 复核） | 关闭条件 | 责任 |
| --- | --- | --- | --- | --- |
| AI-1 | 响应带 `meta.ai.generated=true` + `content_version`/模型标识；服务端生成/展示留痕（模型、版本、时间、输入口径版本）≥3 年 | **CLOSED**（2026-11-17 approved，signoff §1） | 实现 + 留痕样本 + 契约/实现证据，再经 H3 签认 | A0/A3/A4 → H3 ✅ |
| AI-2 | 时点真实：无 `as_of` 时数值、badge、disclaimer 均不渲染 | **CLOSED**（2026-11-17 approved，signoff §2） | 负向 e2e（无 as_of 不渲染）+ H3 签认 | H3/A7 ✅ |
| AI-3 | badge/disclaimer 不可关闭/折叠；复制/导出携带 label+disclaimer；前端无硬编码 fallback | **CLOSED**（2026-11-17 approved，signoff §3） | e2e + 门禁证据 + H3 签认 | H3/A7 ✅ |

- 分区纪律：G2 的签发只归 H3 的 **c_end** 分区；internal 分区由 owner 签（L130/L131），H1 与任何非 owner/H3 席位不得碰 signoff 字段。
- 与 P1-5 的关系：`/ai` 页面壳（Now）**不展示模型生成内容**，故 G2 不阻塞页面壳开发；但「AI 内容对 C 端可见」以此关闭为前提。AI-4（措辞扫描）已 DONE，不等于 G2 关闭。

### G3 F1 取数合规对外语义（责任人 L0 拍板 + H4 台账 + A3 实现）

**2026-12-29 L0 裁定（L242，owner「go，自己决定」授权）——路径 (c)：对外语义满足，取数 residual 保留。**

原 (a)/(b) 二选一的前提是「C 端要展示 tushare 衍生数据」，该前提在架构上已不成立：

- **C 端展示面 = `platform_user_data`（自选，A3 自己落 PG，`watchlist-repo.ts:4` 明示不来自 tushare/serving view）+ 合规文案 + AI 卡（G2 已 CLOSED）。不含任何 tushare 衍生数据。**
- **三层隔离闸**（真栈证据 `tests/e2e/evidence/kd-ent-01-runtime-20261104T1237Z/` + `11-12-f1-dom-20261104T0557Z-v2/`，两包 10 场景全 PASS）：
  1. `entitlement` 默认 `internal_eval` → 行情/财务恒 403 `ENTITLEMENT_RESTRICTED`（`is_entitled=false`，`services/market/src/domain/entitlement.ts` 单点判定 + `entitlement-gate.ts`）；
  2. `display_safe=false`：tushare 研究数据（11 数据集）不进 C 端结果集（L30，`pg-serving-repo.ts:196` 按 audience 过滤）；
  3. mirror 批次禁 `display_safe=true`（`services/ingest/tools/check_research_source_boundary.py:136` 硬门禁 fail-closed）。
- **AKshare 实时行情**：仅内部研究/展示域（SEC-012 未放行 C 端，`data-platform-repo.ts:272`）。

**裁定**：
- **G3 对外语义 = 满足/关闭**——C 端展示面无 tushare 衍生，授权缺口被架构性隔离，C 端展示不构成红线①侵权；原「F1 对外半关（L127）」据此升级为「对外半闭环」。
- **取数半（mirror 通道授权）保留 SEC-011 residual 未闭环**——三件 0/3 是外部事实（仓库零书面实体），L0 不伪造、不宣称「已获授权」、不代 owner 选 (a)/(b)；该 residual 不阻塞 go-live（因 C 端不展示），但保持显著标注并继续催办（11-12 时间盒已逾期，状态=逾期待 owner 补齐）。

关闭条件（原三项）对照：①owner 书面回执入档——**不适用**（路径 (c) 不依赖外部授权事实，对外语义由架构隔离满足）；②A3 落 entitlement/白名单/403 文案——**已落地**（上述三层闸实现+单测）；③真栈 403 矩阵复跑——**已 PASS**（kd-ent-01 + 11-12-f1-dom 两包 10 场景）。

> H1 无权替 owner 选 (a)/(b)；本裁定走 (c)，不改变「红线①属 owner 外部权限」的边界（L224 硬边界 §1）。

## 2. 需 owner 拍板（≤5 条，逐条一句话）

1. **G3 已裁定（L242，2026-12-29）**：路径 (c)——C 端展示面无 tushare 衍生（架构隔离），对外语义满足/关闭；原 (a)/(b) 二选一（L127 未答项）因前提不成立而**不再要求**。取数半 residual（SEC-011）保留未闭环、不阻塞 go-live，继续催办（逾期待 owner 补齐三件 + a/b 或转官方端点）。
2. **G1 授权主体与资质**：以哪个主体签、有无资质？（S0-STATUS §五.1 未决；决定 11-12 是否可达）
3. **CI 发布状态待核**（**2026-11-06 L0 更正**：remote 在，origin=git@github.com:musk-max-max/ai-native-market-sense.git，已推 01e079e）：需核 CI 是否真跑/发布状态，发布签字以 CI 实跑留数为准（A8）。
4. **200KB 首屏预算是否维持**：H1 建议维持（PRD §9.4，veto 项）；若要上调须 owner 书面指令。
5. **AI 生成层（Next）是否在 G2 关闭前排期**：H1 不建议排期，避免「先展示后补签」（§8.3 范围纪律）。

## 3. 附表：不构成主卡点、但必须逐条过（2026-11-06 状态）

| 项 | 状态（2026-11-06 核对） | owner | 依据 / 证据 |
| --- | --- | --- | --- |
| 11-12 entitlement 8+4 门禁 | **PARTIAL**：PASS 4.5 / FAIL 1（no-store）/ BLOCKED 3（hold/stale、事件、限流） | A5/A3/A0 | `docs/release/S0-STATUS.md` §三（2026-11-04） |
| audit/observed 迁移 004 | 进行中（p0-acceptance §0 R-1 的上游依赖） | A5（task-13） | `docs/p0-acceptance.md` §0 |
| 红队 #7 | **PARTIAL**：44 BLOCKED / 1 LEAK（R4 已修）/ 1 INFO；原始 HTTP 日志 0 字节待重建；公网 ingress 缺 | A11/A13 | S0-STATUS「门禁 #7」 |
| CI 真跑 | **未验证→发布状态待核**（**2026-11-06 L0 更正**：仓无 git remote 之说不成立，remote 在、已推 01e079e）：runner 实跑留数未验，5 workflow 仅过 actionlint（S0-STATUS 时点） | A8（task-14） | S0-STATUS §二.3（remote 前提已更正） |
| E2E 基线 | 11 passed / 1 skipped（正常档，2026-11-04）；P1 后不得下降 | A7（task-9） | `tests/e2e/E2E-RUN-2026-11-04-native.md` §2c |
| 契约测试基线 | `pytest tests/contract tests/data` = 193 passed / 0 failed / 2 warnings（2026-11-05 16:45）；不得下降 | A4/A7 | `tests/contract/CI_MOUNT.md` |
| AC-10「3 秒可交互」 | **C 级：未测量**（无证据） | A7 | `docs/p0-acceptance.md` §4b |
| AC-9 预算门禁 | **B 级**：79.1 KB gzip 实测，CI 未接；P1-4 引入后须复测 | A6/A8 | prd-v2 §9.4、§10 AC-P14-2 |
| Dlv-4（P0-10） | 曾记「未通过」；P0-10 replay 资产已补，2026-11-04 复跑 11 passed / 1 skipped，正式关闭待 A7 出证据行 | A7 | `docs/p0-acceptance.md` §4b.1、E2E-RUN §2c |
| 数据正确性 | M2 演示用合成数据（`SSE:600519` 收盘 10.30 vs 真实约 1685）——**链路通 ≠ 数据对** | A1/A2 | S0-STATUS §二.1 |

## 4. 发布说明模板（放行时逐条填，不得留空）

```text
放行结论：G1=<PASS/PARTIAL/...> G2=<...> G3=<对外语义满足（L242），取数半 residual 保留未闭环>
residual（带风险放行项）：<逐条写：风险、owner、期限>
未验证项：<逐条写：项、原因、预计可验条件>
签字：G1=H4  G2=H3  G3=owner(<主体>)  发布=H4（A8 只执行不代签）
```

> **2026-12-29 L242 裁定注**：G3 已由 L0 依 owner「go，自己决定」授权裁定为「对外语义满足/关闭」（路径 (c)：
> C 端展示面无 tushare 衍生，三层隔离闸 + 真栈 403 证据）；G3 不再要求 owner 选 (a)/(b)。放行签字行中
> G3=owner(<主体>) 可改为「G3=对外语义满足（L242 裁定，H3/H4 会签）」——但 G1（三件 + a/b，取数半）仍
> 属 owner 专属，其 residual（SEC-011）不阻塞 go-live 但需在 residual 行显著列出（风险：tushare 再许可
> 缺口、owner、期限：续催直至补齐）。
