---
spec_id: 008-a2b-creation-task-workspace-test-timeout
baseline_ref: origin/main
executor_engine: codex
qa_engine: claude
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - apps/web/src/components/__tests__/CreationTaskWorkspace.test.tsx
  - apps/web/src/components/__tests__/CreationTaskWorkspaceSubtitleDraft.test.tsx
  - apps/web/src/components/__tests__/creation-task-workspace.fixtures.ts
  - docs/specs/active/008-a2b-creation-task-workspace-test-timeout.md
forbidden_files:
  - apps/web/vitest.config.mts
  - apps/web/src/app/
  - apps/web/src/lib/
  - apps/web/src/hooks/
  - apps/web/src/components/CreationTaskWorkspace.tsx
  - apps/web/src/components/creation-task/
  - apps/api/
  - apps/desktop/
  - apps/mobile/
  - AGENTS.md
  - GEMINI.md
  - docs/archive/
verify_commands:
  - corepack pnpm --dir apps/web exec vitest run src/components/__tests__/CreationTaskWorkspaceSubtitleDraft.test.tsx src/components/__tests__/CreationTaskWorkspace.test.tsx
  - corepack pnpm --dir apps/web exec eslint src/components/__tests__/CreationTaskWorkspaceSubtitleDraft.test.tsx src/components/__tests__/creation-task-workspace.fixtures.ts src/components/__tests__/CreationTaskWorkspace.test.tsx
  - corepack pnpm --dir apps/web exec tsc --noEmit
  - corepack pnpm run test:web-contract
  - corepack pnpm run check:docs
---

# 施工单 008（A2b）— 拆分治理 `CreationTaskWorkspace.test.tsx` 3 个高频 5s 超时字幕与草稿用例

> **已完成归档**：2026-12-26 通过 PR #528 合入 `main`（合并提交 `03e360ca` / 代码提交 `04ac3863`，跨引擎 Claude 只读 QA `PASS`；云端 `CI/Frontend` Run `51963801911` 首跑即 355+8 全绿零 5s 超时、单重跑后正式全绿，9 项检查 `5 failing, 4 successful`）。
> 本单作为前端稳定性治理的第一刀，聚焦消除 `CI/Frontend` 在 PR #527 连续两次触发 `5000ms` 超时的 3 个超重集成用例（`:4321`、`:5050`、`:5713`）。所有命令已在 `main` 根目录无 shell 实测通过，无需 `baseline_known_failures_file`。

## 目标

- 要达成的用户/工程结果：
  1. 抽离无副作用的纯类型测试夹具与 DOM 辅助函数到 `apps/web/src/components/__tests__/creation-task-workspace.fixtures.ts`（如 `baseTask`、`workspace`、`subtitleCoverWorkspace`、`queryWorkspaceViewControl`、`getWorkspaceViewControl`、`openStoryboardClip`、`clickAndSettle`；**不要把 `vi.mock` 放进外部 helper**，避免 Vitest hoist 异常）；
  2. 新建独立测试文件 `apps/web/src/components/__tests__/CreationTaskWorkspaceSubtitleDraft.test.tsx`（参照仓库既有范式 `CreationTaskWorkspaceSaveFeedback.test.tsx` 保持独立的 `vi.hoisted` / `vi.mock` 块），将 3 个高频超时超重用例从 `CreationTaskWorkspace.test.tsx` 迁出，并按场景自然边界拆解为聚焦、原子化的 `it()` 用例：
     - 原 `:4321` `retains a lost subtitle write across reopening and only queries its original request`（本机孤立跑 **2,717ms**，单用例串行挂载 5 次 `<CreationTaskWorkspace>`）：拆为 3 个聚焦 `it()`——① 丢响应与切换成员/其他任务隔离；② 成员回归重开后的 unknown/404 与 200+500 刷新失败锁定；③ 刷新失败重开后的 read unavailable 保持与最终查询恢复清空 `sessionStorage`；
     - 原 `:5050` `edits the selected subtitle in professional mode without saving on mode switch`（本机孤立跑 **2,571ms**，单用例串联 11 次全 DOM 角色扫描与点击）：拆为 2 个聚焦 `it()`——① 专业/极简模式来回切换保留未保存字幕且不触发 `exactEdit`；② 专业模式未保存切换下一条字幕显示 `修改尚未应用` 状态及 `还原本句` 恢复并解锁切句；
     - 原 `:5713` `keeps each clip's quick draft through selection and a failed direct apply`（本机孤立跑 **2,905ms**，`userEvent` 跨两阶段串行操作）：拆为 2 个聚焦 `it()`——① 切换镜头与切换 `资料准备`/`视频剪辑` 视图时保留镜头 1 快速草稿 `1.5` 及禁用态断言；② `userEvent` `{Enter}` 直接应用失败触发 `TrimClip` UUID 请求、未知回执锁定、快速按钮校验、409 `source_revision_recovery_required` 核销与 `撤销` 恢复；
  3. **明确延迟与守恒目标**：新文件 `CreationTaskWorkspaceSubtitleDraft.test.tsx` 中**每一条 `it()` 在本机单测耗时均 `< 1,500ms`**（相对 5,000ms CI 默认上限保留 >3 倍余量），且合并后总通过用例数严格 **≥ 362**（原 `CreationTaskWorkspace.test.tsx` 358 项迁出 3 项剩 **355 passed**，新文件 **≥ 7 passed**，0 failed / 0 skipped，零删断言、零削弱断言）。
- 基线分支与提交：立项快照 `main` @ `d7f5d189`（docs: 归档 007-A2a（PR #527）并沉淀首单试水经验与模板提示）；工作树实跑与门禁基线以 Frontmatter 的 `baseline_ref: origin/main` 解析结果为准。
- Worktree / 负责引擎：`codex`（施工）；`claude`（硬只读跨引擎代码 QA）；纯前端测试重构，不改 UI 行为，无需视觉走查。

## 关联 Issue

- 经验账本 `docs/lessons-inbox.md`（2026-12-26 / `007-a2a` CI 干扰）：`CreationTaskWorkspace.test.tsx`（`:4321` / `:5050` / `:5713`）在 PR #527 首跑（3 条）与重跑（2 条：`:4321` / `:5050`）连续触发 `5000ms` 超时。

## 拆单前只读摸底结论

- 2026-12-26 在 `main` 对 `apps/web/src/components/__tests__/CreationTaskWorkspace.test.tsx` 实测剖面结果：
  1. **全文件剖面**：共 **9,419 行 / 358 条断言**，本机串行耗时 **254.6s（4m15s）**，其中 11 条 >2,000ms、94 条 >1,000ms；
  2. **孤立复测证据**：`:4321`（**2,717ms**）、`:5050`（**2,571ms**）、`:5713`（**2,905ms**）脱离大文件单独运行仍需 2.5–2.9s，证明**仅整块搬文件无法消除共享 2-vCPU CI Runner 上的 5s 超时**，必须把单用例内多重挂载与多阶段串行操作拆成聚焦原子用例；
  3. **V8 Worker CPU 剖面（10.66s 活跃 CPU）**：>60% CPU 耗在 `jsdom`（36.1%）+ `@asamuzakjp/dom-selector`（20.9%）+ `lru-cache`/`css-tree`（3.7%），源于 `vitest.config.mts` 启用 `css: true` 下每次 `getByRole`/`toBeVisible`/`userEvent.click` 触发 `getComputedStyle` 全表匹配（含 `:has()` 选择器）。因此**不得关闭 `css: true`**（会破坏 `toBeVisible` 真实可见性断言），正确解法是降低单个 `it()` 的挂载与全 DOM 扫描叠加深度；
  4. **后续观察项（不在本单处理）**：`L2790` `keeps the saved title replay scoped to its published child for %s`（其中 `workbench failed production` 本机孤立跑 **4,725ms**，含真实轮询与整壳 `<Workbench>` 挂载）留待后续子单（如 `008-a2c`）单独处理，控制本单上下文与改动体量以确保 1～2 轮内稳稳过关。
  5. **根目录校验命令已实测**：
     - `corepack pnpm --dir apps/web exec eslint src/components/__tests__/CreationTaskWorkspace.test.tsx` → `exit 0`（0 errors，既有 5 warnings）；
     - `corepack pnpm --dir apps/web exec tsc --noEmit` → `exit 0`；
     - `corepack pnpm run test:web-contract` → `exit 0`（`workflow contract checks passed`）；
     - 全部 5 条 `verify_commands` 均通过 `scripts/agent-loop/frontmatter.mjs::commandArgs()` 校验，无 shell 语法。

## 允许修改的文件目录

- `apps/web/src/components/__tests__/creation-task-workspace.fixtures.ts`（新增：纯类型测试夹具与 DOM 辅助函数）
- `apps/web/src/components/__tests__/CreationTaskWorkspaceSubtitleDraft.test.tsx`（新增：迁出并拆分原 `:4321`、`:5050`、`:5713` 场景为 ≥7 个聚焦 `it()`，保持独立 `vi.hoisted`/`vi.mock` 块）
- `apps/web/src/components/__tests__/CreationTaskWorkspace.test.tsx`（移除已迁出的 3 个用例，按需复用共享夹具与辅助函数，其余 355 项用例零改动）
- `docs/specs/active/008-a2b-creation-task-workspace-test-timeout.md`（完工后回填证据栏与验收勾选）

## 明确不做什么

- **严禁拉长超时凑绿**：严禁修改 `apps/web/vitest.config.mts`（不得调大 `testTimeout` 或关闭 `css: true`），严禁给任何 `it(...)` 传递大于默认 `5000ms` 的单测超时参数。
- **零业务代码改动**：严禁修改 `CreationTaskWorkspace.tsx` 或 `apps/web/src/components/creation-task/`、`apps/web/src/app/`、`apps/web/src/lib/`、`apps/web/src/hooks/` 下任何生产源码。
- **用例与断言守恒**：零删除原场景、零 `.skip` / `.todo`、零削弱断言（完整保留所有 `sessionStorage` 校验、防误发 `exactEdit` 断言、无工程报错文案泄露断言、`userEvent` `{Enter}` 与 `TrimClip` UUID 校验、409 核销与 `撤销` 断言）。
- 不在本单顺手改 `L2790` 标题回放用例，不顺手修改 `CreationTaskWorkspace.test.tsx` 既有 5 条 ESLint warning 涉及的无关用例。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 验收勾选清单

- [x] `CreationTaskWorkspaceSubtitleDraft.test.tsx` 中全部 `it()` 在本机单测耗时均 `< 1,500ms`（在证据栏粘贴 `--reporter=verbose` 实测各用例耗时）
- [x] `CreationTaskWorkspaceSubtitleDraft.test.tsx`（≥ 7 passed）与 `CreationTaskWorkspace.test.tsx`（355 passed）合计 ≥ 362 passed、0 failed、0 skipped
- [x] `corepack pnpm --dir apps/web exec eslint src/components/__tests__/CreationTaskWorkspaceSubtitleDraft.test.tsx src/components/__tests__/creation-task-workspace.fixtures.ts src/components/__tests__/CreationTaskWorkspace.test.tsx` 退出码 0（新增文件 0 error / 0 warning）
- [x] `corepack pnpm --dir apps/web exec tsc --noEmit` 退出码 0
- [x] `corepack pnpm run test:web-contract` 与 `corepack pnpm run check:docs` 退出码 0
- [x] `git diff --name-only origin/main -- apps/web/vitest.config.mts apps/web/src/app/ apps/web/src/lib/ apps/web/src/hooks/ apps/web/src/components/CreationTaskWorkspace.tsx apps/web/src/components/creation-task/` 输出为空
- [x] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。证据须与上方验收勾选同步，如存在沙箱受限与宿主机门禁差异须明确分层记录。

- [x] `STATIC_WIRING_CONFIRMED`：以 `a468602f0fbc9daa76bc69bdda0219c4c787a964` 比对原文件，排除导入、抽取的夹具与 DOM 辅助函数、指定 3 个用例后，其余内容逐字节一致。两个测试入口共享夹具，新增文件独立声明模拟依赖。指定生产目录和 Vitest 配置相对 `origin/main` 的差异为空。
- [x] `RUNTIME_CALL_CONFIRMED`：在 jsdom 中挂载工作台，实际触发字幕保存、切换成员、重开与查询，检查原请求、重复提交、错误提示及会话记录。专业模式检查草稿和还原。快速裁剪通过键盘 Enter 触发 TrimClip，检查 UUID、未知结果锁定、409 核销及撤销后裁剪起点与撤销记录。接口由测试模拟。跨引擎 Claude 只读 QA 输出 `PASS`；云端 `CI/Frontend` Run `51963801911` 首跑即验证 `CreationTaskWorkspace.test.tsx`（355 条）与 `CreationTaskWorkspaceSubtitleDraft.test.tsx`（8 条）100% 通过、零 5000ms 超时，单重跑后 `CI/Frontend` 正式转绿（12m34s）。
- [ ] `REAL_INTERACTION_CONFIRMED`：未验证。仅执行 jsdom 测试，未操作真实浏览器或桌面应用。
- [ ] `PERSISTED_EFFECT_CONFIRMED`：未验证。检查了 jsdom 内 sessionStorage 跨组件重开保留与清除，未验证真实存储或服务端版本。
- [ ] `REAL_OUTPUT_CONFIRMED`：未验证。本单不涉及真实媒体生成、播放或导出。
- [ ] `END_TO_END_ACCEPTED`：未验证：已完成本地门禁复验、跨引擎只读 QA（`PASS`）及云端 `CI/Frontend` 全绿验证，未覆盖真实浏览器/桌面应用端到端验收。

### 验证命令与结果

```text
命令：
  1. corepack pnpm --dir apps/web exec vitest run src/components/__tests__/CreationTaskWorkspaceSubtitleDraft.test.tsx src/components/__tests__/CreationTaskWorkspace.test.tsx
  2. corepack pnpm --dir apps/web exec eslint src/components/__tests__/CreationTaskWorkspaceSubtitleDraft.test.tsx src/components/__tests__/creation-task-workspace.fixtures.ts src/components/__tests__/CreationTaskWorkspace.test.tsx
  3. corepack pnpm --dir apps/web exec tsc --noEmit
  4. corepack pnpm run test:web-contract
  5. corepack pnpm run check:docs
结果（第 1 轮，weitongxucc-dev/naga，HEAD 与 origin/main 均为 a468602f）：
  1. exit 0，2 files，363 passed (363)，0 failed / 0 skipped，270.47s。
     原文件 355 项。新文件 7 个场景中，成员隔离和任务隔离分别运行，共 8 项。
     Vitest 输出 PostCSS 的 from 提示及 jsdom 未实现媒体 pause/load 的提示。
  2. exit 0，新增两文件 0 error / 0 warning，原文件保留 5 条既有 warning。
  3. exit 0，无类型错误。
  4. exit 0，workflow contract checks passed。
  5. exit 0，文档校验通过。

第 1 轮自动门禁仍阻塞在第 2 条。以上是各命令单独执行的结果，门禁本次未继续执行第 3～5 条。
  用 ESLint lintText 读取 a468602f 的原文件，复现 0 errors / 5 warnings。5 处告警所在行内容均未变，
  基线行号到当前行号分别为 9→9、226→231、7875→7493（两处）、8747→8365。
  scripts/agent-loop/gate.mjs:129 将 ESLint 汇总行 “✖ 5 problems (0 errors, 5 warnings)”
  解析为 Node 测试失败，:164 因新增失败标识判失败，即使 ESLint 退出码为 0。
  同一份基线诊断分别用 stylish 和 JSON 输出，failureIds 前者返回上述标识，后者返回空数组，两者均保留 5 条警告。
  待主控另行处理门禁解析。本单未改旧用例、门禁脚本、验证命令或断点。

新文件单独计时（Vitest 4.1.10，8 passed，最慢 1,257ms）：
corepack pnpm --dir apps/web exec vitest run src/components/__tests__/CreationTaskWorkspaceSubtitleDraft.test.tsx --reporter=verbose
 ✓ professional subtitle drafts > keeps unsaved text when switching to simple mode and back 643ms
 ✓ professional subtitle drafts > blocks switching cues until the unsaved subtitle is restored 840ms
 ✓ subtitle save recovery > keeps a lost subtitle write isolated from 'another task' on reopen 1058ms
 ✓ subtitle save recovery > keeps a lost subtitle write isolated from 'another member' on reopen 993ms
 ✓ subtitle save recovery > locks the returning member's subtitle through unknown, missing and saved but unrefreshed receipts 1058ms
 ✓ subtitle save recovery > keeps the saved state across a failed read on reopen and clears only after refresh 603ms
 ✓ quick clip drafts > retains independent clip drafts through selection and preparation view changes 1257ms
 ✓ quick clip drafts > locks an unverified Enter trim until a recorded rejection allows undo 1239ms

归档补录 — 主控独立复验、跨引擎 QA 与云端 CI 结果（PR #528，合并提交 03e360ca / 代码提交 04ac3863）：
  - 主控在 naga 独立复跑新文件 8/8 通过（最慢 1,238ms），tsc --noEmit / test:web-contract / check:docs 全部 exit 0；
  - 跨引擎 Claude 只读 QA 输出：PASS；
  - 云端 CI（Run 51963801911）：
    - 首跑 Frontend（Job 160662851055）：CreationTaskWorkspace.test.tsx（355 条）与 CreationTaskWorkspaceSubtitleDraft.test.tsx（8 条）100% 通过、零 5000ms 超时（2656/2657 passed，仅 1 条无关既有焦点抖动 SegmentCandidateConfirmation.test.tsx:82 toHaveFocus()）；
    - 单重跑 Frontend 后转绿（12m34s）；最终 9 项检查 5 failing, 4 successful（Frontend、Backend lint、Desktop syntax、Docs check 全部绿灯，仅余 5 项既有后端历史红叉）。
```
