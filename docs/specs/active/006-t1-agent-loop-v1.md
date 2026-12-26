---
spec_id: 006-t1-agent-loop-v1
baseline_ref: origin/main
executor_engine: codex
qa_engine: claude
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - scripts/agent-loop.mjs
  - scripts/agent-loop/
  - scripts/agent-loop.test.mjs
  - docs/specs/_template.md
  - docs/README.md
  - package.json
  - .gitignore
  - docs/specs/active/006-t1-agent-loop-v1.md
forbidden_files:
  - apps/
  - AGENTS.md
  - GEMINI.md
  - docs/archive/
  - pnpm-lock.yaml
verify_commands:
  - node --test scripts/agent-loop.test.mjs
  - node --test scripts/yaohe.test.mjs
  - corepack pnpm run check:docs
---

# 施工单 006（T1）— 本地开发自循环脚本 Agent Loop v1（零外部依赖 Node ESM）

> 按 `docs/specs/_template.md` 填写。本单构建《曜核》本地多引擎开发自循环编排脚本（`scripts/agent-loop.mjs`），以零外部依赖 Node.js 22 ESM 实现「YAML 施工单边界解析 → 零 Token 硬安检门 → 跨引擎无界面 2 轮乒乓与物理熔断 → 断点续跑与 429 暂停 → 人工合并闸口」。

## 目标

- 要达成的用户/工程结果：
  1. **人机双读施工单头部（兼容 `check:docs`）**：在不破坏现有文档校验与旧施工单的前提下，为施工单定义精简、严格的 YAML Frontmatter 子集，并同步更新 `docs/specs/_template.md` 说明；
  2. **零 Token 硬安检门（前置在 QA CLI 之前）**：在调用任何质检模型前，先由确定性程序完成越界修改拦截、冻结文件与未跟踪脏文件拦截、验证命令执行与过渡期基线失败差分比对（新增失败必须为 0），且提交前仅允许白名单精准 `git add`；
  3. **跨引擎无界面状态机与 4 根物理保险丝**：用 `codex exec` + `claude -p` 跑通跨引擎施工/只读审查闭环，内建轮次硬熔断、断点持久化与 429 暂停、只读 QA 防篡改校核，以及物理剥夺自动合并权；
  4. **零费用全分支单测 + `--dry-run`**：通过假 CLI 桩脚本 + 临时 Git 仓库在 0 真实模型消耗下覆盖全状态机分支，并提供安全的 `--dry-run` 预演模式。
- 基线分支与提交：`main` @ `63dd41cb`（docs: 销账 004-R1a（PR #525）并沉淀经验至 lessons-inbox）
- Worktree / 负责引擎：`codex`（状态机、跨平台 CLI 编排与测试架构）
- 跨会话质检：代码只读质检 `claude`（按 `.agents/roles/qa.md` 输出红黄牌三级裁决与两段式汇报）；本单纯开发脚本与模板，无界面改动，无需视觉走查。

## 关联 Issue

- 内部研发效能基础设施：`004-r1a` 多轮返工痛点沉淀（`docs/lessons-inbox.md`），落地方案对齐 `.agents/roles/orchestrator.md` / `executor.md` / `qa.md`。

## 五条硬设计要求

### 1. 人机双读施工单头部（零外部依赖严格 YAML 子集）
- 支持解析 Markdown 顶部 `--- ... ---` Frontmatter，至少包含以下字段并做严格校验：
  - `spec_id`（必填字符串）
  - `baseline_ref`（默认 `origin/main`）
  - `executor_engine`（默认 `codex`，仅允许 `codex` / `claude`）
  - `qa_engine`（默认 `claude`，仅允许 `codex` / `claude`，且程序硬强制 **`executor_engine !== qa_engine`**）
  - `allowed_files`（必填非空路径数组，统一归一化为 POSIX `/`；支持精确文件路径与以 `/` 结尾的目录前缀）
  - `forbidden_files`（路径数组，合并内置红线：`AGENTS.md`、`GEMINI.md`、`.env`、`.env.*`（不含 `.env.example`））
  - `verify_commands`（必填非空命令数组）
  - `max_rounds`（正整数，程序硬上限 `<= 2`，超限拒绝启动）
  - `max_gate_retries`（正整数，默认 `2`，程序硬上限 `<= 2`）
  - `baseline_known_failures_file`（可选：基线已知失败测试 ID 清单 JSON 路径，供过渡期差分比对）
- 同步更新 `docs/specs/_template.md` 增补可选 Frontmatter 模板与字段说明；不得破坏 `corepack pnpm run check:docs`（现有无 Frontmatter 施工单不受影响）。

### 2. 零 Token 硬安检门（前置在 QA CLI 之前）
- **范围与脏文件检查**（每次施工完成、进入 QA 前与提 PR 前强制执行）：
  - 解析 `git status --porcelain=v1 -uall` 与 `git diff --name-only <baseline_ref>`（兼容重命名与路径引号）；
  - 命中以下任一情况立即拦截并生成结构化整改清单反馈给施工引擎（不消耗 QA Token）：
    1. 修改/新增/删除了任何不在 `allowed_files` 内的文件；
    2. 触碰 `forbidden_files` 或内置红线文件；
    3. 工作区存在任何不在 `allowed_files` 内的未跟踪脏文件（例如 `untitled.excalidraw`）。
- **验证命令与基线失败差分比对**：
  - 顺序执行 `verify_commands`；
  - 若提供 `baseline_known_failures_file`（JSON 数组或 `{ failed_ids: [...] }`），解析测试输出中的失败节点 ID（支持 pytest `FAILED <nodeid>` 与 `node --test` 失败项）：**新增失败数必须为 `0`**；若命令非零退出但无法解析出任何失败节点 ID，严格 fail-closed 判失败（不得误判通过）。
- **精准白名单暂存铁律**：
  - 提 PR 前只能对校验通过的 `allowed_files` 实际变更文件执行 `git add -- <file1> <file2> ...`；
  - **全仓 `scripts/agent-loop*` 源码中严禁出现 `git add -A`、`git add .`、`git add --all`**（须配静态契约单测锁死）。

### 3. 跨引擎无界面状态机与 4 根物理保险丝
- **CLI 调用与模型可配**：
  - `codex` 施工：`codex exec -C <worktree> -s workspace-write --ephemeral --json -o <last_msg> [-m <model>] -`（prompt 走 stdin）；
  - `codex` 质检：`codex exec -C <worktree> -s read-only --ephemeral --json --output-schema <qa_schema.json> -o <last_msg> [-m <model>] -`；
  - `claude` 施工：`claude -p --output-format json --no-session-persistence --permission-mode acceptEdits [--model <model>]`（cwd 设为 `<worktree>`，prompt 走 stdin）；
  - `claude` 质检：`claude -p --output-format json --no-session-persistence --disallowedTools "Edit,Write,NotebookEdit" --json-schema <qa_schema> [--model <model>]`（硬禁用写工具 + 强制输出结构化 JSON：`verdict` 仅允许 `PASS` / `PASS WITH NOTES` / `BLOCK`，含 `summary_for_owner`、`issues[]`、`lessons[]`）；
  - 支持通过 CLI 参数与环境变量（`AGENT_LOOP_EXECUTOR_MODEL`、`AGENT_LOOP_QA_MODEL`、`AGENT_LOOP_CODEX_BIN`、`AGENT_LOOP_CLAUDE_BIN`、`AGENT_LOOP_GH_BIN`）覆盖模型与可执行文件路径，**严禁写死单一模型名**。
- **保险丝 1 — 轮次硬熔断与跨平台通知**：
  - 硬安检自修上限 2 次；QA 乒乓上限 2 轮；第 2 轮 QA 仍判 `BLOCK` 或硬安检耗尽重试次数，立刻停机进入 `PAUSE_HUMAN`，输出含两段式汇报的现场摘要供 `main` 的 `agy` 仲裁；
  - 触发跨平台 best-effort 桌面通知：`process.platform === "darwin"` 时尝试 `osascript` 发送 macOS 系统通知；Windows / Linux 优雅降级为终端告警输出（绝不报错崩溃，严守 `AGENTS.md` 禁 macOS 独占红线）。
- **保险丝 2 — 断点持久化与 429 限流暂停**：
  - 断点状态默认落盘在 `.tmp/agent-loop/<spec_id>/state.json`（`.tmp/` 已在 `.gitignore` 且被 `check-docs.mjs` 排除，也支持 `--state-dir <path>` 放到工作树外部，**绝不污染工作树触发脏文件拦截**）；
  - 支持 `--resume` 从最新检查点安全续跑（不重复已完成的提交或已通过的轮次）；
  - 识别 HTTP 429 / `rate_limit` / `quota_exhausted` / `overloaded` 信号后立刻保存断点并停在 `PAUSED_RATE_LIMIT`，严禁死循环重试。
- **保险丝 3 — 物理剥夺自动合并权**：
  - **`scripts/agent-loop*` 全源码严禁出现 `gh pr merge`**（须配静态契约单测锁死）；
  - 最高权限只到：白名单 `git add` → `git commit` → `git push` → `gh pr create` → 汇总 `gh pr checks` 状态 → 停在 `READY_FOR_HUMAN_MERGE` 并发出桌面通知等主理人拍板。
- **保险丝 4 — QA 只读防篡改校核**：
  - 在调用 QA CLI 前后分别计算工作区 `git status --porcelain=v1 -uall` 与 `git diff` 摘要；若 QA 阶段产生任何文件改动，立即 fail-closed 停机进入 `PAUSE_HUMAN`。

### 4. 零费用全分支自动化单测 + `--dry-run`
- `node --test scripts/agent-loop.test.mjs` 必须全部基于假 CLI 桩脚本与 `fs.mkdtempSync` 临时 Git 仓库，**0 真实模型调用、0 网络依赖**，覆盖以下全部核心分支：
  1. 正常 `PASS` 与 `PASS WITH NOTES`（黄牌放行 + 记录 lessons）直达 `READY_FOR_HUMAN_MERGE`（验证白名单 `git add` 与 `gh pr create` 桩调用）；
  2. 硬安检门拦截越界修改与冻结文件（`AGENTS.md` / `apps/`），不调用 QA 并打回施工引擎自修；
  3. 硬安检门拦截未跟踪脏文件（如 `untitled.excalidraw`），且 `.tmp/agent-loop/` 断点目录不触发误拦；
  4. 过渡期基线失败差分比对（已知基线失败 0 新增时放行；出现 1 条新增失败或不可解析失败时拦截）；
  5. 第 1 轮 QA `BLOCK` → 自动带行号清单返工 → 第 2 轮 `PASS`；
  6. 第 2 轮 QA 仍 `BLOCK` → 立即硬熔断 `PAUSE_HUMAN`（绝不进入第 3 轮）；
  7. 429 / 限流报错 → 立刻保存断点停在 `PAUSED_RATE_LIMIT` → `--resume` 从断点恢复并走通；
  8. QA 偷改文件防篡改检测（触发 `PAUSE_HUMAN`）；
  9. 静态安全红线断言：`scripts/agent-loop*` 源码中零 `gh pr merge`、零 `git add -A` / `git add .` / `git add --all`、跨平台通知在模拟 `win32`/`linux` 下不抛错；
  10. `--dry-run` 模式：校验 Frontmatter、边界与命令拼装后零副作用退出。

### 5. 允许修改的文件目录（严格边界）
- `scripts/agent-loop.mjs`（新增：CLI 入口，支持 `--spec <path>`、`--worktree <dir>`、`--dry-run`、`--resume`、`--state-dir <dir>`、`--create-pr` 等参数）
- `scripts/agent-loop/`（新增：模块化实现，建议拆分为 `frontmatter.mjs`、`gate.mjs`、`runners.mjs`、`state.mjs`、`notify.mjs`、`schemas.mjs`）
- `scripts/agent-loop.test.mjs`（新增：零费用全分支自动化单测）
- `docs/specs/_template.md`（增补可选 YAML Frontmatter 规范与说明，兼容现有模板）
- `docs/README.md`（可选：登记 `scripts/agent-loop.mjs` 工具入口，须严格保持 ≤ 80 行）
- `package.json`（仅新增 `"agent:run": "node scripts/agent-loop.mjs"` 与 `"test:agent-loop": "node --test scripts/agent-loop.test.mjs"`）
- `.gitignore`（仅按需补充忽略条目；默认复用已忽略的 `.tmp/`）
- `docs/specs/active/006-t1-agent-loop-v1.md`（完工后回填证据栏）

## 明确不做什么

- **严禁触碰 `apps/` 下任何业务代码与测试**（`apps/api/`、`apps/web/`、`apps/desktop/`、`apps/mobile/` 一律禁止修改）。
- **严禁修改 `AGENTS.md`、严禁新建 `GEMINI.md`、严禁修改 `pnpm-lock.yaml` 或引入任何外部 npm 依赖**。
- **严禁包含 `gh pr merge`、`git add -A`、`git add .`、`git add --all`**。
- **严禁引入 macOS 独占强依赖**（桌面通知必须按平台优雅降级）。
- 不在本单修改 `.github/workflows/ci.yml`（先由 `test:agent-loop` 独立验证稳定后再决定是否接入 CI）。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 验收勾选清单

- [x] `node --test scripts/agent-loop.test.mjs` 全绿（0 真实模型调用，覆盖上述 10 类全分支与静态安全断言）
- [x] `node scripts/agent-loop.mjs --spec docs/specs/active/006-t1-agent-loop-v1.md --dry-run` 实跑通过且无工作区污染
- [x] `corepack pnpm run check:docs` 与 `node --test scripts/yaohe.test.mjs` 全部通过（`AGENTS.md` 仍 ≤ 120 行，`docs/README.md` ≤ 80 行）
- [x] `git diff --name-only origin/main -- apps/ AGENTS.md pnpm-lock.yaml` 输出为空
- [x] `rg -n "gh pr merge|git add (-A|--all|\.)" scripts/agent-loop.mjs scripts/agent-loop/` 零命中
- [x] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

以下真实环境子项仍未验证：

- [ ] Agent Loop 调用真实双引擎、推送项目分支、创建 PR 并回读检查。专项测试使用桩 CLI 和本机临时仓库，本次由执行者按主理人授权单独提交和提 PR。
- [ ] 真机通知送达与 Windows / Linux 实机运行。本轮仅验证通知桩及模拟平台的终端降级。

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。

- [x] `STATIC_WIRING_CONFIRMED`：基线 63dd41cb，子工作树 jellyfish，分支 weitongxucc-dev/feat-agent-loop-v1。入口、解析、安检、引擎、断点、通知与发布流程已接入，包配置仅新增两条脚本。静态禁令与范围检查通过。
- [x] `RUNTIME_CALL_CONFIRMED`：Node.js 22.23.2 下脚本测试 52/52 通过，覆盖本单 10 类分支。假 Codex、Claude 和 gh 记录参数、标准输入和调用顺序，真实模型调用 0 次。
- [x] `REAL_INTERACTION_CONFIRMED`：从本子工作树运行真实 CLI 的 --dry-run，读取本单、解析 origin/main、列出授权变更和两端参数。前后 Git 状态相同，没有生成默认断点。范围仅限本地预演。
- [ ] `PERSISTED_EFFECT_CONFIRMED`：已完成桩 CLI + 本机临时真实 Git 仓库的机制持久化验证（`state.json` 跨进程回读与本地提交/裸仓引用），未验证真实模型/项目远端持久化。
- [ ] `REAL_OUTPUT_CONFIRMED`：本地预演输出与临时仓库提交已验证。尚未验证 Agent Loop 生成的真实模型施工和审查回执、GitHub PR 与托管检查结果。
- [ ] `END_TO_END_ACCEPTED`：主控第 2 轮熔断仲裁后的定点修改已获 Tab 2 只读终审放行。未跑真实双引擎闭环，未验证实际桌面通知送达及 Windows / Linux 真机，仅验证通知桩和模拟平台降级。

### 验证命令与结果

```text
命令：
  1. node --test scripts/agent-loop.test.mjs
  2. node scripts/agent-loop.mjs --spec docs/specs/active/006-t1-agent-loop-v1.md --dry-run
  3. node --test scripts/yaohe.test.mjs
  4. corepack pnpm run check:docs
  5. rg -n "gh pr merge|git add (-A|--all|\.)" scripts/agent-loop.mjs scripts/agent-loop/ || echo "CLEAN"
结果（Node.js 22.23.2）：
  1. PASS 52/52（保留既有 43 项，本轮新增 9 项），0 失败、0 跳过。真实 Node spec 报告器双向验证通过。模型和 gh 使用桩，Git 测试仅在本机临时仓库和裸仓库运行。
  2. PASS 退出 0，基线 63dd41cb，默认 createPR=false，预演前后 Git 状态和变更文件哈希一致，未生成 .tmp/。
  3. PASS 84/84，0 失败、0 跳过。
  4. PASS 链接、锚点、归档隔离、登记、体积与环境文件检查通过。AGENTS.md 119/120 行，docs/README.md 45/80 行。
  5. CLEAN 零命中；静态契约测试还覆盖测试源码自身。
  补查：git diff --name-only origin/main -- apps/ AGENTS.md pnpm-lock.yaml 输出为空；git status --porcelain=v1 -uall 仅含本单授权路径。
```

### 备注

据主理人转达，Tab 2（Claude / DeepSeek）只读终审放行（PASS / PASS WITH NOTES），专项复核 52/52 通过。主理人已授权提交、推送特性分支、向 main 提 PR 并跟踪 CI，合并仍须另行确认。项目交付 PR 的检查结果单独汇报，不计入 Agent Loop 自身第 4 至 6 级证据。

第 2 轮仲裁后按 FAILED、ERROR、Node 三类分别去重核对失败总数。实跑 `node --test --test-reporter=spec`，仅有已知失败时允许进入桩 QA，新增失败时在 QA 前拦截。用样例输出验证重复打印不能补足缺失的失败节点，pytest 捕获日志与 TAP 缩进诊断不误拦，新增 ERROR、收集异常、报告结构残缺及无摘要崩溃均拦截。未运行真实 pytest 项目套件。

Tab 2 首轮返工已复现并修复已知 FAILED 掩盖新增 ERROR 的问题。回归用例中，新增节点 `tests/setup.py::test_new[param]` 出现在整改反馈的 `added` 中，QA 调用为 0，安检自修耗尽后进入 `PAUSE_HUMAN`。全部节点已知时可正常进入 QA。

Tab 2 建议归档时写入 `docs/lessons-inbox.md` 的两条工程经验（本轮仅记录在本单）：

1. 基线差分要覆盖所支持报告器的所有失败摘要格式，包括 pytest 的 `FAILED` 和 `ERROR`。混合输出须逐项比对，非零退出时无法解析的失败标记或缺失的节点也要拦截。
2. 六级证据逐级核验。桩 CLI 与临时仓库仅能证明持久化机制有效，真实模型和项目远端的持久化须有对应环境的回读证据才能勾选。
