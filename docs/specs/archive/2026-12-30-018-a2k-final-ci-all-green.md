---
spec_id: 018-a2k-final-ci-all-green
baseline_ref: origin/main
executor_engine: codex
qa_engine: claude
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - apps/api/app/assistant/context_capacity_routes.py
  - apps/api/app/main.py
  - apps/api/app/editing_resource_catalog.py
  - apps/api/app/creation/script_draft_use_case.py
  - apps/api/agent_tools/diary/transport.ts
  - apps/api/agent_tools/diary/media-script-tools.ts
  - apps/api/tests/test_assistant_context_capacity_http.py
  - apps/api/tests/test_assistant_business_failure_receipts.py
  - apps/api/tests/test_creation_task_script_grounding.py
  - apps/api/tests/test_script_generation_api.py
  - apps/api/tests/test_script_window_http.py
  - apps/api/tests/test_creation_script_goal_authority.py
  - apps/api/tests/test_creation_task_knowledge_adoption.py
  - apps/api/tests/test_production_foundation.py
  - apps/api/tests/test_assistant_script.py
  - apps/api/tests/test_assistant_pi.py
  - apps/api/tests/test_script_generation_runner.py
  - apps/api/tests/test_script_library.py
  - docs/specs/active/018-a2k-final-ci-all-green.md
forbidden_files:
  - apps/web/
  - apps/desktop/
  - apps/mobile/
  - AGENTS.md
  - GEMINI.md
  - docs/archive/
  - apps/api/tests/test_assistant_host_boundaries.py
  - apps/api/tests/test_product_hunt.py
  - apps/api/tests/test_assistant_media_script_consumers.py
verify_commands:
  - uv run --directory apps/api --locked python -m pytest -q tests/test_assistant_host_boundaries.py tests/test_product_hunt.py tests/test_assistant_media_script_consumers.py tests/test_assistant_business_failure_receipts.py tests/test_assistant_context_capacity_http.py tests/test_script_library.py tests/test_script_generation_api.py tests/test_script_window_http.py tests/test_creation_script_goal_authority.py tests/test_creation_task_knowledge_adoption.py tests/test_assistant_script.py tests/test_script_generation_runner.py
  - uv run --directory apps/api --locked python -m pytest -q tests/test_assistant_pi.py::test_background_goal_turn_persists_the_same_finite_compaction_diagnostic tests/test_production_foundation.py::test_creation_task_script_generation_confirmation_and_restart_persistence
  - node --test apps/api/tests/test_assistant_sdk.mjs apps/api/agent_runtime/tests/input-delivery.test.mjs apps/api/agent_runtime/tests/model-budget.test.mjs apps/api/agent_runtime/tests/phase-deadlines.test.mjs apps/api/agent_runtime/tests/read-packaged-skill.test.mjs apps/api/agent_runtime/tests/tool-discovery.test.mjs
  - uv --directory apps/api tool run ruff==0.15.7 check .
  - corepack pnpm run check:docs
---

# 施工单 018（A2k）— 最后 14 项历史红叉收官，冲刺 CI `9/9` 全绿（后端红叉 `14 → 0`）

> **状态：已合入并归档（PR #538，合并提交 `170a812d`）** — 分支 `weitongxucc-dev/018-a2k-ci-green`，代码提交 `f9a72bd3`。Tab 1 `codex` 重型施工（17 个授权文件，6 生产 + 10 测试 + 本施工单；3 个禁止修改的边界/契约测试零改动）→ 主控宿主机 5 项硬门禁全绿（`verify1` `190 passed, 2 warnings in 72.29s` / `elapsed=77.44s`、`verify2` `2 passed in 1.41s` / `elapsed=5.45s`、`verify3` `node 62/62` / `elapsed=10.66s`、`ruff` `0.23s`、`check:docs` `0.37s`）→ Tab 2 `claude` 跨引擎只读审查 `PASS WITH NOTES`（0 BLOCK 阻断项）；云端 Run `52683654886` 一次直通 **`9/9` 项全绿**（零取消、零重跑、零新增失败），后端 5 分片完整 JUnit 差分（对比 PR #537 Run `52675168316`）：`Backend (1/4)` `0/416`、`Backend (2/4)` `0/719`、`Backend (3/4)` `8/3020 → 0/3021`（`-8 / +0`，含新增双向 `503` 测试）、`Backend (4/4)` `6/3134 → 0/3134`（`-6 / +0`）、`Backend native macOS` `0/369`，总计 **`14/7658 → 0/7659`**（全仓库后端测试首次清零）。

> 本单是冲刺 `9/9` 全绿的**第 4 波（收官波）**，包含 **4 处最小生产/架构边界修复**、**9 处测试夹具/隔离对齐** 与 **1 处主理人拍板项（选项 1：真实存储 `sqlite3.IntegrityError` 如实保持 HTTP `500` 并验证事务回滚）**，覆盖剩余全部 **14 条**失败（`Backend (3/4)` 8 条、`Backend (4/4)` 6 条）。后端总失败数已从 `14/7658` 清零至 **`0/7659`**，9 项云端 CI 检查**全绿**。

## 目标

- 要达成的用户/工程结果（14 条失败的精确根因修法）：
  1. **架构边界 — 解除 `context_capacity_routes.py` 对 `app.assistant_pi` 的运行时导入（`test_assistant_host_boundaries`，1 项，`Backend (4/4)`）**：
     - 位置：`apps/api/app/assistant/context_capacity_routes.py:101`、`apps/api/app/main.py:2943`、`apps/api/tests/test_assistant_context_capacity_http.py:180`。
     - 修法：将 `_run_pi_streaming` 与 `_session_control` 改为 `build_context_capacity_router(...)` 的显式依赖参数（如 `run_pi_streaming`、`session_control`），由 `main.py:2943` 与测试装配处传入；彻底删除 `context_capacity_routes.py` 内 `from app.assistant_pi import ...`。**严禁修改 `test_assistant_host_boundaries.py`**。
  2. **架构解耦 — 将 `editing_resource_catalog.py` 对 `VideoTemplateUseCase` 改为延迟导入（`test_product_hunt`，1 项，`Backend (3/4)`）**：
     - 位置：`apps/api/app/editing_resource_catalog.py:21,267`（注：`claude` QA 复核指出静态/运行时导入追踪中 `app.product_hunt` 不直接导入 `editing_resource_catalog`；该延迟导入仍属良性解耦，云端 `test_product_hunt` 已由失败转绿，后续如再触及可补记完整动态触发栈）。
     - 修法：将 `from app.creation.video_template_use_case import VideoTemplateUseCase` 由模块顶层移入 `_builtin_resources` 内部延迟导入。**严禁修改 `test_product_hunt.py`**。
  3. **生产异常顺序与健康记录保护 — 未配置模型与预算阻断不得污染健康记录（`test_script_library`，1 项，`Backend (3/4)`）**：
     - 位置：`apps/api/app/main.py:1600-1608`、`apps/api/app/creation/script_draft_use_case.py:272`。
     - 修法：在 `_creation_task_script_generator_for` 中将 `if not settings_for_workspace.llm_configured:` 提前至 `if requires_goal(settings_for_workspace):` 之前；在 `script_draft_use_case.py:272` 的 `prevalidation` 集合中加入 `"model_budget_blocked"`，确保未配置模型或预算阻断均不调用 `self.record_service` 写连接健康记录，且未配置模型稳定返回 `422 route_configuration_invalid`。完整保留 `test_script_library.py` 全部断言（含不构造 provider、不写健康记录、原稿不变与 `422` 回执）。
  4. **红线 #3 — 保留结构化 `503 not_submitted` 预检拒收且禁止把 HTTP 5xx 映射为 `result_unknown`（`test_assistant_media_script_consumers`，1 项，`Backend (4/4)`）**：
     - 位置：`apps/api/agent_tools/diary/transport.ts:497`、`apps/api/agent_tools/diary/media-script-tools.ts:79`（及如需补 1 条双向断言于 `apps/api/tests/test_assistant_business_failure_receipts.py`）。
     - 修法：
       - **严格保留 `1b6d7547` 既有 5xx 契约**：`test_assistant_business_failure_receipts.py` 中 `unknown_503` 与 `known_503`（`submission_effect` 缺失或为 `"rejected"`）**必须继续返回 `error: "server_error", status_code: 503`**；
       - 仅当 HTTP `503` 响应体为合法 JSON 且 `detail` 显式声明 `submission_effect === "not_submitted"` 与非空字符串 `error`（对应 `media_script_submission_use_case.py:208` `MediaScriptRuntimeError` 预检未提交拒收）时，经 `safeBusinessFailure(detail, secrets)` 脱敏（剥离 `/private/`、`script_source` 等）后返回 `RequestNotSubmitted`；
       - 在 `media-script-tools.ts:79` 中，仅 `RequestNotSubmitted` 返回 `"not_submitted"`，任意 `BusinessRequestError` 返回 `"rejected"`（不再把 5xx `BusinessRequestError` 错误标为 `"result_unknown"`，修复 `AGENTS.md` 架构红线 #3 违规）。
       - **严禁修改 `test_assistant_media_script_consumers.py`**。
  5. **文案生成草稿测试集群对齐（5 项：`test_script_generation_api`、`test_script_window_http`、`test_creation_script_goal_authority`、`test_creation_task_knowledge_adoption:227`、`test_production_foundation:3486`）**：
     - 位置：`apps/api/tests/test_creation_task_script_grounding.py`、`apps/api/tests/test_script_generation_api.py`、`apps/api/tests/test_production_foundation.py`（仅在确实需要时触碰 `test_script_window_http.py` / `test_creation_script_goal_authority.py` / `test_creation_task_knowledge_adoption.py`）。
     - 根因：核对 `main._run_script_generation_agent`（`main.py:4191`）与 `task_turn_routes.py:42,414-421`：测试夹具缺有效 `llm_goal_budget=None`、可信原对话模型选择或未匹配 `main.run_task_turn` 装配口径，导致返回 `failed`（`"无法核实原对话使用的服务，请打开作品核对后再继续。"`）或跳过 `FailingScriptGenerator` 未写入 `LLM_SERVICE_STATE == "失败"`。
     - 修法：按现行生产口径补齐测试夹具（**零放宽生产校验**），确保受控脚本生成真实命中模拟 Agent / `check_draft` 与 `record_llm_service_verification`，恢复 `draft_ready` 与 `LLM_SERVICE_STATE == "失败"` 断言。
  6. **`test_assistant_script.py`（2 项，`Backend (3/4)`）**：
     - 位置：`apps/api/tests/test_assistant_script.py:212,399`。
     - 修法：在 `_assistant_task_session` 中补齐隔离的合法模型配置（fixture API key 与 `llm_goal_budget=None`），保留 `llm_connection_unavailable` 生产护栏不放宽，恢复 `"选中引用已变化"` 与 `200` 历史持久化断言。
  7. **`test_assistant_pi.py:660`（1 项，`Backend (3/4)`）**：
     - 位置：`apps/api/tests/test_assistant_pi.py` 仅 `test_background_goal_turn_persists_the_same_finite_compaction_diagnostic` 一条用例。
     - 修法：补齐隔离的合法 `Settings` / 原对话模型选择，使 `run_goal` 正常进入 `run_task_turn` 并触发 `context_compaction` 事件落盘与脱敏断言；**严禁触碰 `test_assistant_pi.py` 内任何其他用例**。
  8. **`test_script_generation_runner.py:66`（1 项，`Backend (3/4)`）**：
     - 位置：`apps/api/tests/test_script_generation_runner.py`。
     - 修法：引入 `assistant_turn_control_fixtures.isolate_assistant_turn_control(monkeypatch, request)` 隔离全局 `_turn_control`（防止分片 3 前序用例关闭状态泄漏导致 `AssistantStopped`）；同时完整保留 `agent_run_id` 与收据断言。
  9. **主理人拍板项（选项 1，2026-12-30 已批准）— `test_creation_task_knowledge_adoption.py:372`（1 项，`Backend (4/4)`）**：
     - 位置：`apps/api/tests/test_creation_task_knowledge_adoption.py:372`（`test_failed_event_insert_rolls_back_both_plan_and_task`）。
     - 依据：`execution_records.py:237` 明确将无匹配行的 `sqlite3.IntegrityError` 定义为真实存储故障（`# A rejected INSERT without a matching row is a storage failure.`）；按 `AGENTS.md` 红线 #3，不得将其伪装成业务冲突 `409`。
     - 修法：**保持 `task_knowledge_adoption_routes.py` 生产代码不变**（真实存储异常继续传播为 HTTP `500`）；测试改用 `TestClient(..., raise_server_exceptions=False)` 发起请求，断言 `status_code == 500` 且 `rows(state) == before`（完整验证 plan/task 事务零脏写回滚）。
- 基线分支与提交：立项快照 `main` @ `d26a1784`（docs: 归档 017-A2j（PR #537）并更新经验账本）；工作树实跑与门禁基线以 Frontmatter 的 `baseline_ref: origin/main` 解析结果为准。
- Worktree / 执行方式：`agy` + Orca 原生编排（**重型含生产改动施工单**，按 `AGENTS.md` §10 由 Tab 1 `codex` 施工 + 主控宿主机执行 5 条硬门禁并同步证据口径 + Tab 2 `claude` 只读审查 + 连续 2 轮 `BLOCK` 主控介入仲裁，人工审批闸口后合并）。涉及后端契约与工具桥，无 UI/视觉变更，无需视觉走查。

## 关联 Issue

- 经验账本 `docs/lessons-inbox.md`（`2026-12-25 / 主干 CI 历史欠账`）：冲刺 `9/9` 全绿第 4 波收官（`14 → 0`）。
- 后续独立待办（不在本单范围）：Issue #520（120s→90s 音视频裁剪字幕同步/虚报成功）与 `004-r1b`（编辑器 `raw_command` 移除）。

## 拆单前只读摸底结论

- 2026-12-30 基于 PR #537 Run `52675168316` 5 分片 JUnit XML（`14/7658`）与源码核查：
  1. `context_capacity_routes.py:101`、`editing_resource_catalog.py:21` 为真实模块导入边界违规。
  2. `main.py:1600-1608`、`script_draft_use_case.py:272` 与 `transport.ts:497` / `media-script-tools.ts:79` 为真实异常分类与红线 #3 缺陷。
  3. 其余 9 项为测试夹具缺合法模型配置/隔离导致在进入目标断言前被新护栏提前拦截；第 14 项 `test_creation_task_knowledge_adoption.py:372` 已由主理人拍板采纳选项 1（真实存储 `IntegrityError` 保持 HTTP `500` + 事务回滚校验）。

## 允许修改的文件目录

- `apps/api/app/assistant/context_capacity_routes.py`
- `apps/api/app/main.py`
- `apps/api/app/editing_resource_catalog.py`
- `apps/api/app/creation/script_draft_use_case.py`
- `apps/api/agent_tools/diary/transport.ts`
- `apps/api/agent_tools/diary/media-script-tools.ts`
- `apps/api/tests/test_assistant_context_capacity_http.py`
- `apps/api/tests/test_assistant_business_failure_receipts.py`
- `apps/api/tests/test_creation_task_script_grounding.py`
- `apps/api/tests/test_script_generation_api.py`
- `apps/api/tests/test_script_window_http.py`
- `apps/api/tests/test_creation_script_goal_authority.py`
- `apps/api/tests/test_creation_task_knowledge_adoption.py`
- `apps/api/tests/test_production_foundation.py`
- `apps/api/tests/test_assistant_script.py`
- `apps/api/tests/test_assistant_pi.py`
- `apps/api/tests/test_script_generation_runner.py`
- `apps/api/tests/test_script_library.py`
- `docs/specs/active/018-a2k-final-ci-all-green.md`（完工后回填验收勾选与证据栏）

## 明确不做什么

- **严禁修改** `apps/api/tests/test_assistant_host_boundaries.py`、`apps/api/tests/test_product_hunt.py`、`apps/api/tests/test_assistant_media_script_consumers.py`（必须通过修复生产代码使其通过）。
- **严禁修改** `apps/web/`、`apps/desktop/`、`apps/mobile/`、`AGENTS.md`、`GEMINI.md`、`docs/archive/`。
- **严禁放宽** `unknown_503` / `known_503` 的 `server_error` 契约、严禁把真实存储 `sqlite3.IntegrityError` 伪装为 `409`、严禁放宽未配置模型或 `requires_goal` 生产护栏、严禁触碰 `test_assistant_pi.py` 内其他无关用例。
- 若施工中暴露任何需要触碰 `allowed_files` 外文件或改变既有产品行为的问题，**立刻停手用 `ask` 请示主控**。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 验收勾选清单

- [x] 第 1 条 `pytest` 命令（12 个测试文件，含 3 个禁止修改的边界/契约测试）全绿（`0 failed`）
- [x] 第 2 条精确节点 `pytest` 命令（`test_assistant_pi.py` 与 `test_production_foundation.py` 各 1 个目标节点）全绿（`0 failed`）
- [x] 第 3 条 `node --test` 命令（SDK 桥与 `agent_runtime` 5 份契约单测）全绿（`0 failed`）
- [x] `uv --directory apps/api tool run ruff==0.15.7 check .` 输出 `All checks passed!`
- [x] `corepack pnpm run check:docs` 通过
- [x] `git diff --name-only origin/main -- apps/web/ apps/desktop/ apps/mobile/ AGENTS.md GEMINI.md docs/archive/ apps/api/tests/test_assistant_host_boundaries.py apps/api/tests/test_product_hunt.py apps/api/tests/test_assistant_media_script_consumers.py` 输出为空
- [x] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。主控宿主机 5 项硬门禁、Tab 2 `claude` 只读复审（`PASS WITH NOTES`）与云端 CI Run `52683654886` **`9/9` 全绿 / `14/7658 → 0/7659`** 均已完成；PR #538 已合入 `main`（`170a812d`）。

- [x] `STATIC_WIRING_CONFIRMED` 主控与 Tab 2（`claude`）只读复核均确认：上下文路由依赖注入拆环、模板延迟导入、模型配置与预算预检顺序（`service_blocked` 不污染健康记录且保留专属 `repair_action`）、503 响应脱敏与 `media-script-tools.ts` 错误分类符合红线 #3、`record_input_understanding` 走真实仓库方法（零直写 SQL）、知识采用 500 回滚按选项 1 保真；受保护路径与 3 个禁止修改测试与 `origin/main` 无差异。
- [x] `RUNTIME_CALL_CONFIRMED` 施工方自检与主控宿主机 5 项硬门禁均全部 `exit=0`；云端 Run `52683654886` 一次直通 **`9/9` 项全绿**，后端 5 分片完整 JUnit 差分 `14/7658 → 0/7659`（`-14 / +0`，含新增双向 `503` 契约测试）。
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据（离线/合成夹具验证，未做桌面/手机真人交互）：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据（离线 SQLite 测试回滚/落盘，无真实用户库变更）：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据（无真实端到端渲染产物）：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：云端 CI 已达成 **`9/9` 全绿与 `0/7659` 后端零失败** 且 PR #538 已合入 `main`（`170a812d`）；但真实厂商凭据端到端调用与无开发环境安装包实测尚未执行，故此项保持未勾选。

### 验证命令与结果

```text
施工方自检（codex，基线 origin/main @ 05cc9d51，耗时含进程启动和退出）：
1. pytest 12 个文件    exit=0  100.890523 s  190 passed, 2 warnings
2. pytest 两个节点     exit=0    7.547159 s  2 passed
3. node --test        exit=0   26.093397 s  62 passed, 0 failed
4. Ruff 0.15.7        exit=0    1.208731 s  All checks passed!
5. check:docs         exit=0    0.582694 s  74 份活动文档，292 条链接与 131 处锚点通过
补充验证：uv run --directory apps/api --locked python -m pytest -q tests/test_creation_task_script_grounding.py
exit=0，250 passed，pytest 报告 23.53 s。

主控宿主机 5 项硬门禁实测（2026-12-30，全部 exit=0，受保护/禁止路径与未跟踪文件均空）：
1. verify1（12 个 pytest 文件，含 3 个禁止修改测试）：exit=0；190 passed, 2 warnings in 72.29s (0:01:12)；elapsed=77.44s
2. verify2（test_assistant_pi.py 与 test_production_foundation.py 目标节点）：exit=0；2 passed in 1.41s；elapsed=5.45s
3. verify3（node --test 6 份契约测试）：exit=0；tests 62 / pass 62 / fail 0；elapsed=10.66s
4. ruff==0.15.7 check .：exit=0；All checks passed!；elapsed=0.23s
5. corepack pnpm run check:docs：exit=0；[check-docs] 检查通过 ✓；elapsed=0.37s

云端 CI Run 52683654886（PR #538，一次直通 9/9 全绿，对比 PR #537 基线 14/7658）：
- CI/Frontend: pass (8m28s)
- CI/Backend lint: pass (11s)
- CI/Desktop syntax: pass (8s)
- CI/Docs check: pass (12s)
- CI/Backend native macOS: pass (7m16s, 0/369)
- CI/Backend (1/4): pass (11m31s, 0/416)
- CI/Backend (2/4): pass (14m36s, 0/719)
- CI/Backend (3/4): pass (11m21s, 8/3020 -> 0/3021, elim=8, added=0)
- CI/Backend (4/4): pass (14m1s, 6/3134 -> 0/3134, elim=6, added=0)
- 合计: 7658 -> 7659 | fails 14 -> 0 (elim=14, added=0)
```
