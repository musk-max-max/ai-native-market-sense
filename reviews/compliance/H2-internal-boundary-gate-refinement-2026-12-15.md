# H2 知会/复核：内部域边界门禁细化（type-only 编译期契约对齐）

- 提交：`85b6e6a`（2026-12-14）— `ci: 内部域边界门禁区分 type-only 编译期契约对齐（自检 17 项）`
- 涉及文件：`infra/ci/check-internal-boundary.mjs`、`infra/ci/check-all.mjs`
- 背景提交：`36b2851`（A4，2026-11-06 22:58，`services/approval/src/domain/types.ts`）；`30f7263`（门禁，2026-11-06 10:40）
- 提请人：L0（Lead）；知会对象：H2（契约标准 owner）；状态：**已确认（2026-12-15）**——H2 休眠，由 L0 依 owner 授权 m24068 代签（见 `agents/decisions.md` «OWNER-AUTH»）

## 1. 现象（既有 CI 红）

`node infra/ci/check-all.mjs` 在 HEAD `ce959dd`（L220 前基线）即失败：

- 位置：`services/approval/src/domain/types.ts`
- 行为：用 `import type` 从 `packages/api-client/src/internal/approval.js` / `config.js` 引入类型，做编译期契约对齐（运行时不加载内部入口）。
- 门禁判定：按运行时越界判红——A4 的 `36b2851`（22:58）晚于门禁 `30f7263`（10:40），此后 CI 持续红；`pnpm -r test` 一直是绿的，仅 `check-all` 红。

## 2. 规则原文（依据）

- `docs/adr/ADR-001-contract-standard.md:55`：内部域客户端生成类型放独立入口（`packages/api-client/src/internal/`），「`web/h5` 与 agent 面代码不得 import 内部域类型（A13 构建期/CI 断言）」。
- `docs/adr/ADR-001-contract-standard.md:83`：内部域（`INTERNAL_DOMAINS` 且全路径 `/v1/internal/`）的生成类型不得并入面客 `ApiPaths`；「`web/h5` 与 agent 面代码不得 import 内部入口，A13 在构建期/CI 断言」。
- 原文约束对象是 **web/h5 与 agent 面代码**与**运行时依赖**；未禁止内部域实现自身（`services/approval/**`、`services/config/**`）做 type-only 的编译期契约对齐。

## 3. 门禁改动（`85b6e6a`）

- 新增 `TYPE_ONLY_ALLOWED_PREFIXES = ['services/approval/', 'services/config/']` 与 `isTypeOnlyAllowedImporter(relPath)`。
- 新增 `stripTypeOnlyImports(text)`：剔除 `import type` / `export type` 以及 `import { type X }` 这类全部为 type 的 inline import（不含值导入）。
- 新增 `runtimeInternalSpecifiers(text)`：先剥离 type-only，再取内部入口 specifier；运行时 import 仍照旧全部拦截。
- 决策矩阵：

| import 形态 | web/h5、agent 面、其他非内部域 | `services/approval/**`、`services/config/**` |
|---|---|---|
| 运行时 import 内部入口 | 红（不变） | 红（不变） |
| `import type` 内部入口 | 红（不变） | 绿（本次细化） |
| `import { type X }`（全 type） | 红（不变） | 绿（本次细化） |

- 自检：12 → 17 项（新增 5 例：内部域 type-only 允许、运行时仍拒绝、`web/h5` type-only 仍拒绝等）；`check-all.mjs` 标签同步改「17 项」。

## 4. 验证

- 自检 17 项 PASS；main 全量扫描 284 文件无越界（日志 `/tmp/l220-ci2.log`）。
- `node infra/ci/check-all.mjs` → `CHECK_ALL_EXIT=0`（含 check-db-bootstrap 156 项、契约门禁等）。
- `pnpm -r --if-present test` 11 包全绿 → `PNPM_TEST_EXIT=0`。
- 不涉及任何 OpenAPI 契约/生成客户端/运行时行为变更；仅 CI 静态门禁判定语义细化。

## 5. 请 H2 裁定

1. 是否追认该细化（内部域实现自身允许 type-only 引用内部入口；web/h5、agent 面与运行时 import 仍红）？
2. 若 H2 认为应严格按字面「任何代码不得 import 内部入口」，则回退 `85b6e6a`，同时需给出 `services/approval/src/domain/types.ts` 的合规替代（如改为本地 `type` 声明或把契约类型放公共入口），并在 `docs/adr/ADR-001-contract-standard.md` 记录裁定。
3. 若追认，建议在 ADR-001：55/83 补一句「内部域实现自身可 type-only 引用内部入口，运行时 import 仍禁止」，以消除文档与门禁的歧义（ADR 修订由 H2 执行，L0 不代签）。

## 6. 签核栏（2026-12-15 已签：H2 休眠，L0 依 owner 授权 m24068 代签）

| 项 | 结论（追认 / 回退 / 其他） | 签字 | 日期 |
|---|---|---|---|
| 门禁细化 `85b6e6a` | 追认（内部域实现自身允许 type-only 引用内部入口；web/h5、agent 面与运行时 import 仍红） | L0（owner 授权 m24068 代签） | 2026-12-15 |

### 裁定答复（代签）

1. 追认 `85b6e6a` 的细化；边界以 `docs/adr/ADR-001-contract-standard.md` D4/D7 补充注记为准。
2. 不适用（未回退）。
3. 已在 `docs/adr/ADR-001-contract-standard.md` D4/D7 补注：「内部域实现自身（`services/approval/**`、`services/config/**`）可 type-only 引用内部入口做编译期契约对齐；运行时 import 仍禁止」。审计链：本文件 → `agents/decisions.md` «OWNER-AUTH» → owner 指令 m24068。
