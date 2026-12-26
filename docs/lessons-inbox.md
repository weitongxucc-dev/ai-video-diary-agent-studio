# 经验停车区（lessons inbox）

> 使用说明（3 行）：
> 1. 干活中途遇到踩坑、隐性约束或改进点，先随手追加一条到下方，不要立刻改规则或 `AGENTS.md`。
> 2. 每条写清：日期 / 场景 / 现象 / 建议；合回 `main` 后由文档园艺者统一蒸馏。
> 3. 优先沉淀为脚本或 Lint 检查，其次才是一条短规则；不确定的条目保留到有人复核。

## 待蒸馏

- **2026-12-25 / 主干 CI 历史欠账（PR #524 已销账 A1，其余归 A2 专项）**：
  - **已销账（PR #524 / 005-A1，`deceae96`）**：后端 `ruff==0.15.7` 全部 11 处 lint 清零（`Backend lint`）、`apps/api/tests/installed-pi-sdk.mjs` 跨平台 Python 解析修复并补 8 条契约单测（`Backend (1/4)` SDK 桥不再报 `No module named 'pydantic'`，Node 测试 123/123 通过）。
  - **保留至 A2 专项**：① 8 个脚本生成 `receipt-status` 基线失败（`draft_ready` vs `failed`，涉及 `test_creation_task_script_grounding.py` 等 6 个文件，与 `004-r1` 存在重叠）；② `tests/test_assistant_goal_source_delivery.py` 中 3 个预存 `AssistantInputTurnEnded` 失败（PR #524 在基线 `63ea93c9` 干净复现）；③ Linux CI `HostResourceDecision`（`cpu_policy_platform_unsupported` / `verdict=None`）、`Backend (3/4)/(4/4)` 20 分钟超时、`Backend (2/4)` `test_source_task_render.py` 2 处失败，以及 `Backend native macOS` 剩余 2 处失败（PR #527 / `007-A2a` 已销账 `test_host_resource_probes.py` 3 处，`5 → 2`，余 `test_source_task_render.py` 2 项）；④ 前端 `CreationTaskWorkspace.test.tsx` 3 项 5s 超时（PR #528 / `008-A2b` 已拆解治理并使云端 `CI/Frontend` 转绿；另留既有偶发焦点抖动 `SegmentCandidateConfirmation.test.tsx:82`）。
- **2026-12-25 / 第 1 波 `001-r2` 收口 — 预算预占与防呆交互升级**：`apps/api/agent_runtime/session.mjs` 会话层按模型完整 `context_window` 全量预占，导致 `openrouter/openai-gpt-6.3-astra` 与 `anthropic/claude-opus-4-6` 在标准费率下越过默认 $5（5M micros）上限；同时产品侧需要“默认 $5 软刹车暂停 → 卡片一键追加额度继续”的防呆交互。建议先按 `docs/templates/prd-lite.md` 定界，再单立预算预占与交互升级施工单。
- **2026-12-25 / 第 1 波收口（`001-r2` / `002-r3` / `003-y3`）— 真机与安装包实测欠账**：第 1 波 3 张施工单目前以单测与离线模拟收口，尚未完成真实厂商凭据端到端调用、无开发环境机器上的完整 PyInstaller/桌面安装包实测、真机成片播放导出与 Windows 目标走查。建议在第 2 波关键链路收敛后、发版前安排专项真机与安装包验收，严禁以单测替代端到端验收。
- **2026-12-26 / 第 2 波 `004-r1a`（PR #525）收口 — 手机伴侣端 2 项遗留失败**：`apps/api/tests/test_companion_commands_http.py:814` 因缺当前回合委托登记按强 fail-closed 契约返回 409（未为保测试放宽生产权限），保留待后续伴侣端或 A2 测试对齐。
- **2026-12-26 / 第 2 波 `004-r1a`（PR #525）收口 — 首页无 `task_id` 理解路由缺口**：首页原片直建流程尚无独立无 `task_id` 的 `input-understanding` HTTP 路由与工具（当前 `source_task_binding.py` 仅阻断已落盘的讨论/非采用记录）；若后续要求首页也强制落盘当前回合理解，再单立接口迭代。
- **2026-12-26 / 第 2 波 `004-r1a`（PR #525）收口 — 后台取消异步撤权回调未独立验证**：后台取消路径已通过常规测试，但其最终异步撤权回调缺少独立触达证据，后续补齐可复现集成验证，不以 mock 凑数。
- **2026-12-26 / 第 2 波 `004-r1a`（PR #525）工程教训 — 删 NLU 旁路与测试/证据纪律**：① 拆除自然语言正则旁路时必须同步补齐基于当前 `(turn_id, input_id)` 的类型化持久化授权（含 `business_event` 根回合 `understanding` 继承，严禁只读旧 `plan.creation_intent` 或 `request_key IN (?, ?)` 回退）；② 回归测试必须保持旧方案不变并经真实生产入口验证，严禁篡改旧计划或直写 `events_json` SQL 绕过；③ 基线失败须按真实异常类型逐项归类并附完整命令与文件清单，不得笼统称为环境失败。
- **2026-12-26 / `006-t1`（PR #526）工程教训 — 基线失败差分解析纪律**：基线失败差分必须按报告器结构层与去重 ID 集合核对（覆盖 `pytest FAILED / ERROR / ERROR collecting` 与 Node TAP/spec 报告器），严禁用不区分大小写的宽泛正则把常规捕获日志（如 `Error:`）或缩进详情行误判为未知崩溃，同时防同一失败重复打印掩盖新增失败。
- **2026-12-26 / `006-t1`（PR #526）工程教训 — 6 级证据链真实性**：使用假 CLI 桩脚本 + 临时 Git 仓库仅能证明编排机制与状态机接线（`STATIC_WIRING_CONFIRMED` / `RUNTIME_CALL_CONFIRMED`），不得据此勾选真实运行持久化（`PERSISTED_EFFECT_CONFIRMED`）及以上层级。
- **2026-12-26 / `006-t1`（PR #526）备忘 — CI 接入待定**：`scripts/agent-loop.test.mjs`（52 项零费用单测）目前仅在本地按 `corepack pnpm run test:agent-loop` 运行，暂未写入 `.github/workflows/ci.yml`，待首单真实试水稳定后再按需决定是否接入 GitHub Actions。
- **2026-12-26 / `007-a2a`（PR #527）工程教训 — 根目录无 shell 调用 Ruff**：`verify_commands` 在仓库根目录无 shell 执行，调用后端 Ruff 必须用 `uv --directory apps/api tool run ruff==0.15.7 check .`（或 `--config apps/api/pyproject.toml`），严禁裸跑 `uvx ruff==0.15.7 check apps/api`，否则丢失 `requires-python = ">=3.11"` 配置并报 `F821 ExceptionGroup`（已同步补提示至 `docs/specs/_template.md`）。
- **2026-12-26 / `007-a2a`（PR #527）工程教训 — 沙箱施工 + 宿主机硬安检分层与证据同步**：Codex 沙箱内受 macOS `sysctl` 系统资源限制导致整文件失败，而宿主机 `Agent Loop` 门禁实跑 `exit 0`、云端 `Backend native macOS` 由 `5/367` 降至 `2/368`（`-3 / +0`），验证了分层机制有效；施工单证据栏应引用门禁结果并与验收勾选同步，明确区分沙箱受限与门禁通过。
- **2026-12-26 / `007-a2a`（PR #527）工程教训 — 施工单基线号一致性**：施工单正文中的基线提交号应与 Frontmatter / 门禁基线一致，或显式标注为立项快照，避免跨引擎审查误判。
- **2026-12-26 / `007-a2a`（PR #527）备忘 — `Agent Loop v2` 候选优化（已由 PR #529 / `009-T2` 销账）**：`Agent Loop v1` 将 `createPR` 计入断点 `identity` 哈希，不带 `--create-pr` 跑完 `QA_PASSED` 后无法通过 `--resume --create-pr` 原地升级建 PR；已由 PR #529 移出 `identity` 并支持 `QA_PASSED` 原地升级建 PR。
- **2026-12-26 / `007-a2a`（PR #527）CI 干扰 — `CreationTaskWorkspace.test.tsx` 高频 5s 超时（已由 PR #528 / `008-A2b` 治理销账）**：`CI/Frontend` 中 `apps/web/src/components/__tests__/CreationTaskWorkspace.test.tsx`（尤其 `:4321` / `:5050` / `:5713`；原单文件 9,419 行 / 358 条断言）在 PR #527 首跑（3 条）与重跑（2 条：`:4321` / `:5050`）连续触发 `5000ms` 超时；经 PR #528 拆出独立 `CreationTaskWorkspaceSubtitleDraft.test.tsx`（8 条，本机最慢 `1,238ms`）后，云端 `CI/Frontend` Run `51963801911` 首跑 355+8 全绿、零 5s 超时。
- **2026-12-26 / `008-a2b`（PR #528）工具缺陷 — `gate.mjs` 误判 ESLint `exit 0` 警告汇总（已由 PR #529 / `009-T2` 销账）**：`scripts/agent-loop/gate.mjs:129` 与 `:164` 会把 ESLint 正常退出（`exit 0`）时的 `✖ N problems (0 errors, N warnings)` 汇总行误识别为 Node `spec` 失败并判为新增失败，导致白白触发 2 次重试（把 4 分钟的 Vitest 跑了 3 遍）。已由 PR #529 修复（`exit 0` 且无 `error`/`signal` 直接放行，并排除 ESLint 汇总行）。
- **2026-12-26 / `008-a2b`（PR #528）体验改进 — 终端缺少阶段进度输出（已由 PR #529 / `009-T2` 销账）**：`Agent Loop v1` 运行长耗时命令（如 4 分钟 Vitest）时终端全程无输出，容易让主理人盲等；已由 PR #529 向 `stderr` 输出轻量阶段进度日志（当前轮次、`EXEC`、`GATE` 第 `i/N` 条命令与耗时、`QA`），保持 `stdout` 最终两段式汇报格式干净。
- **2026-12-26 / `008-a2b`（PR #528）成本教训 — 手动补跑只读 QA 禁用 Bash 导致盲读（已由 PR #529 / `009-T2` 销账）**：非交互 `claude -p` 禁用 Bash 时无法直接执行 `git diff`，模型会逐页通读 9,419 行大文件（耗 56 轮 / 约 $2.15）；已由 PR #529 在只读 QA 提示中受控注入 `git status` / `git diff --stat` 与带上限截断的 diff 摘要以控制上下文与费用开销。
- **2026-12-26 / `008-a2b`（PR #528）工程经验 — 前端重测试治本模式**：在不关闭 Vitest `css: true`、不调大 `testTimeout` 的前提下，将单个 `it()` 内多次整壳挂载按自然业务边界拆成独立轻量用例、抽离无副作用 `fixtures.ts`（`vi.mock` 保留在测试文件内）并用 `within()` 收窄查询范围，可将单条耗时压至 `1.5s` 内并消除云端 `5s` 超时。
- **2026-12-26 / `008-a2b`（PR #528）CI 干扰 — 既有前端偶发焦点抖动**：`SegmentCandidateConfirmation.test.tsx:82` 在云端 Run `51963801911` 首跑（Job `160662851055`）偶发 `toHaveFocus()` 失败，单重跑 Frontend 后转绿，后续再高频出现时单立排查。
- **2026-12-27 / `009-t2`（PR #529）工程教训 — 沙箱 `listen EPERM` 与宿主机门禁证据口径同步**：施工者 Codex 沙箱内运行 `scripts/yaohe.test.mjs` 时再次受限于本地环回端口 `listen EPERM` 而未能跑通，而宿主机门禁实测 `84 passed / exit 0`，但施工单未同步勾选与更新结果导致 QA 给出黄牌备注。后续切换至 `agy` + Orca 原生编排后，统一由主控在宿主机环境执行硬门禁并将实测结果同步写入证据栏与验收勾选（同时客观保留沙箱受限记录），避免证据口径滞后。
