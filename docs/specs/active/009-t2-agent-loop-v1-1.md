---
spec_id: 009-t2-agent-loop-v1-1
baseline_ref: origin/main
executor_engine: codex
qa_engine: claude
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - scripts/agent-loop/
  - scripts/agent-loop.test.mjs
  - docs/specs/_template.md
  - docs/specs/active/009-t2-agent-loop-v1-1.md
forbidden_files:
  - apps/
  - AGENTS.md
  - GEMINI.md
  - docs/README.md
  - docs/archive/
  - package.json
  - pnpm-lock.yaml
verify_commands:
  - node --test scripts/agent-loop.test.mjs
  - node --test scripts/yaohe.test.mjs
  - corepack pnpm run check:docs
---

# 施工单 009（T2）— Agent Loop v1.1 门禁误判修复、进度可见性、原地提单升级与防 QA 爆费

> 本单收口 `007-a2a` 与 `008-a2b` 两次真实业务自循环试水暴露的 4 项工具痛点，保持零外部依赖 Node.js 22 ESM 与跨平台兼容，不新增外部依赖、不引入自动合并能力。

## 目标

- 要达成的用户/工程结果：
  1. **修复 `scripts/agent-loop/gate.mjs:129` / `:164` 对 `exit 0` 输出的误判**：
     - `verify()` 中当 `!result.error && !result.signal && result.status === 0` 时直接判 `failed: false`（`ids: []`、`added: []`、`unresolved: []`），不再调用失败解析逻辑把正常退出的警告汇总覆写为失败；
     - `parseFailures()` 中显式排除 ESLint 问题汇总行（如 `/^✖\s+\d+\s+problems?\s+\(/`），防止 `exit 1` 真正 lint 报错时把汇总行误当作 Node `spec` 失败用例 ID（应落入 `result.status !== 0 && !ids.length` 正常拦截）。
  2. **增补 `stderr` 轻量阶段进度提示（`scripts/agent-loop/loop.mjs` / `gate.mjs`）**：
     - 向 `process.stderr` 实时输出简洁阶段进度日志（轮次 `round r/max`、`EXEC (<engine>)` 启动与耗时、`GATE i/N` 命令与结果/耗时、`QA (<engine>)` 启动与裁决/耗时，以及 `COMMIT` / `PUSH` / `CREATE` / `CHECKS`）；
     - **严格保持 `stdout` 干净不被污染**（仅输出最终两段式汇报 `【给主理人的 3 句话】` + `【AI 间技术交接块】` 可解析 JSON，以及 `--dry-run` JSON）。
  3. **支持 `QA_PASSED` 原地 `--resume --create-pr` 升级建 PR（`scripts/agent-loop/state.mjs` / `loop.mjs` / `docs/specs/_template.md`）**：
     - `state.mjs:44` 将 `publish` 移出 `identity` 哈希（`identity` 继续严格锁定 `cwd` / `specPath` / `spec` / `base` / `known` / `protectedBase`），并在 `state` 上显式记录 `publish: !!options['create-pr']`；
     - **仅当 `state.status === 'QA_PASSED' && !state.publish && Boolean(options['create-pr'])`** 时允许原地升级（且须先通过 `identity` 校验、`requireSame(ctx, state)` 工作树指纹校验、`reviewOf(state.review).verdict !== 'BLOCK'` 及非 `main`/`master` 分支校验），再置 `state.publish = true; state.status = 'RUNNING'; state.phase = 'COMMIT'`，跳过重复 `EXEC`/`GATE`/`QA` 直接进入提单流程；
     - 任意非 `QA_PASSED` 状态（含 `PAUSED_RATE_LIMIT`、`PAUSE_HUMAN`、`CHECKS_PENDING`、`READY_FOR_HUMAN_MERGE`）若 `Boolean(state.publish) !== Boolean(options['create-pr'])`，仍严格抛 `Checkpoint mismatch`，**确保既有安全单测 `scripts/agent-loop.test.mjs:436`（`PAUSED_RATE_LIMIT` 禁提权）原样通过不削弱**；
     - 同步更新 `docs/specs/_template.md` 中 `Agent Loop v1` 续跑说明（补充 1 句说明 `QA_PASSED` 后可原参数加 `--resume --create-pr` 原地建 PR）。
  4. **防 QA 爆费 — 受控注入变更摘要（`scripts/agent-loop/runners.mjs`）**：
     - 在 `runEngine(..., qa=true)` 构造只读 QA 提示时，自动采集并注入：
       - `git status --short --untracked-files=all`（排除 `.tmp/agent-loop/`）；
       - `git diff --stat --no-ext-diff <base> --`；
       - **带严格字节与行数上限截断保护**（如 diff 正文上限约 24KB / 600 行，超限附明确 `[truncated: ...]` 标注）的统一变更摘要；
     - 同步为白名单内新增未跟踪文件（**仅限经 `snapshot` 放行的授权文件**，严禁包含任何受保护密钥 `.env` 或禁改路径）提供带上限的预览/路径摘要，并在 QA 提示中注明已附变更摘要、无需逐页通读超大文件无关片段。
- 基线分支与提交：立项快照 `main` @ `54b7376e`（docs: 归档 008-A2b（PR #528）并沉淀前端超时治理与 Agent Loop 经验）；工作树实跑与门禁基线以 Frontmatter 的 `baseline_ref: origin/main` 解析结果为准。
- Worktree / 负责引擎：`codex`（施工）；`claude`（硬只读跨引擎代码 QA）；纯本地编排脚本与单测升级，不涉及界面改动，无需视觉走查。

## 关联 Issue

- 经验账本 `docs/lessons-inbox.md`：
  - `2026-12-26 / 007-a2a`：`Agent Loop v1` `createPR` 计入断点 `identity` 哈希无法原地升级建 PR；
  - `2026-12-26 / 008-a2b`：`gate.mjs:129/:164` 误判 ESLint `exit 0` 警告汇总、`stderr` 缺少阶段进度、手动 `claude -p` 禁 Bash 盲读大文件高成本教训（56 轮 / 约 $2.15）。

## 拆单前只读摸底结论

- 2026-12-26 在 `main` 只读核查并实跑基线测试结果：
  - `node --test scripts/agent-loop.test.mjs` → `52 passed / 0 failed`（33.3s）；
  - `node --test scripts/yaohe.test.mjs` → `84 passed / 0 failed`（1.5s）；
  - `corepack pnpm run check:docs` → `exit 0`；
  - 已核对 `scripts/agent-loop/gate.mjs:129`、`:164`、`scripts/agent-loop/state.mjs:44`、`scripts/agent-loop/runners.mjs` 及 `scripts/agent-loop.test.mjs:436`、`:476` 现状；
  - 既有静态安全扫描单测（`agent-loop.test.mjs:476`）严禁在源码/测试/注释中出现被禁合并或全量暂存命令片段，施工时注意规避。

## 允许修改的文件目录

- `scripts/agent-loop/`（仅 `gate.mjs`、`loop.mjs`、`state.mjs`、`runners.mjs` 按上述 4 项最小精准改造）
- `scripts/agent-loop.test.mjs`（为 4 项改造补齐零费用全分支回归单测，保留既有 52 条断言不削弱）
- `docs/specs/_template.md`（仅 `Agent Loop v1` 小节补 1 句 `QA_PASSED` 原地 `--resume --create-pr` 说明）
- `docs/specs/active/009-t2-agent-loop-v1-1.md`（完工后回填证据栏与验收勾选）

## 明确不做什么

- 严禁修改 `apps/`、`AGENTS.md`、`docs/README.md`、`package.json`、`pnpm-lock.yaml` 或任何归档文件。
- 严禁新增外部 npm 依赖，严禁引入 macOS 独占实现或破坏跨平台兼容性。
- 严禁加入自动合并 PR 能力或弱化工作树指纹/受保护密钥校验。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 必补零费用自动化单测清单（`scripts/agent-loop.test.mjs`）

1. **ESLint 双向验证**：`exit 0` + `✖ 5 problems (0 errors, 5 warnings)` 不判失败且顺利进入 QA；`exit 1` + `✖ 2 problems (1 error, 1 warning)` 正常拦截且不把汇总行当作失败用例 ID（`ids` 不含汇总行）。
2. **`stderr` 进度不污染 `stdout`**：验证 `stderr` 输出轮次 / `EXEC` / `GATE` / `QA` 阶段进度与命令耗时，且 `stdout` 仍严格保持干净的两段式汇报（`【给主理人的 3 句话】` + `【AI 间技术交接块】` 可解析 JSON）。
3. **`QA_PASSED` 原地升级建 PR 与防篡改双向验证**：
   - 不带 `--create-pr` 跑完 `QA_PASSED` 后，带 `--resume --create-pr` 成功提交推送建 PR 且不重复调用 `EXEC`/`QA`；
   - 篡改 `spec` / `baseline` 或修改工作树文件后，`--resume --create-pr` 仍被拒绝；
   - 既有 `PAUSED_RATE_LIMIT` 下 `--resume --create-pr` 仍被拒绝（`agent-loop.test.mjs:436` 原样通过）。
4. **QA 变更摘要注入与安全截断**：
   - 只读 QA 提示实际包含 `git status`、`git diff --stat`、变更正文及授权内未跟踪新文件摘要；
   - 超长 diff 时严格按字节/行数上限截断并带明确 `[truncated: ...]` 标记；
   - 不泄露被 `.gitignore` 保护的 `.env` 等密钥文件内容。
5. **静态安全扫描**：既有 `agent-loop.test.mjs:476` 持续通过。

## 验收勾选清单

- [x] `node --test scripts/agent-loop.test.mjs` 全部通过（既有 52 项 + 新增 4 类共 17 项，0 failed / 0 skipped）
- [ ] `node --test scripts/yaohe.test.mjs` 全部通过（84 passed）
- [x] `corepack pnpm run check:docs` 通过
- [x] `node scripts/agent-loop.mjs --spec docs/specs/active/009-t2-agent-loop-v1-1.md --dry-run` 通过且不产生 `.tmp/`
- [x] `git diff --name-only origin/main -- apps/ AGENTS.md docs/README.md package.json pnpm-lock.yaml` 输出为空
- [x] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。桩 CLI + 临时 Git 仓库仅证明编排机制与状态机接线，不得据此勾选真实运行持久化（`PERSISTED_EFFECT_CONFIRMED`）及以上层级。

- [x] `STATIC_WIRING_CONFIRMED`：`gate.mjs` 按退出结果分流，`loop.mjs` 与 `state.mjs` 校验续跑授权，`runners.mjs` 从受检快照提取新文件预览，摘要含截断标记最多 24 KiB、600 行。
- [x] `RUNTIME_CALL_CONFIRMED`：临时仓库和桩 CLI 记录显示升级时施工、验证、审查均未重跑，篡改与越权续跑被拒绝。已验证进度走 stderr、stdout 两段式 JSON 可解析，以及摘要截断与密钥排除。
- [ ] `REAL_INTERACTION_CONFIRMED`：未调用真实施工或审查引擎，未核验实际费用。
- [ ] `PERSISTED_EFFECT_CONFIRMED`：未改动真实断点，临时仓库的断点与提交回读仅验证状态机。
- [ ] `REAL_OUTPUT_CONFIRMED`：未向真实远端推送或建 PR。
- [ ] `END_TO_END_ACCEPTED`：曜核 CLI 回归受本机监听权限阻塞，真实跨引擎审查与远端发布未验证。

### 验证命令与结果

```text
命令：
  1. node --test scripts/agent-loop.test.mjs
  2. node --test scripts/yaohe.test.mjs
  3. corepack pnpm run check:docs
第 1 轮，weitongxucc-dev/dugong，HEAD 与 origin/main 均为 1db6986325da5eb6dc9cb5974d1b495e69e1b61b
  1. Node v22.23.2，69 passed / 0 failed / 0 skipped，含原限流禁提权与静态安全扫描。
  2. 1 passed / 83 failed。沙箱拒绝测试服务监听 127.0.0.1（listen EPERM），沙箱外运行审批请求失败，待有监听权限的环境复验。
  3. exit 0，链接、锚点、归档隔离、登记、体积和 .env 检查均通过。
  预演 exit 0，JSON 列出 7 个授权文件，createPR 为 false，执行前后均无 .tmp/。
```
