---
spec_id: 013-a2f-unbound-unit-tests-goal-budget
baseline_ref: origin/main
executor_engine: claude
qa_engine: codex
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - apps/api/tests/test_assistant_phase_deadlines.py
  - apps/api/tests/test_2_0_prompt_context.py
  - apps/api/tests/test_obsidian_topics.py
  - apps/api/tests/test_deepseek_llm.py
  - apps/api/tests/test_hermes_radar.py
  - apps/api/tests/test_assistant_memory_host.py
  - apps/api/tests/test_assistant_pi.py
  - apps/api/tests/test_pi_instruction_closure.py
  - apps/api/tests/test_assistant_host_boundaries.py
  - apps/api/tests/test_script_library.py
  - docs/specs/active/013-a2f-unbound-unit-tests-goal-budget.md
forbidden_files:
  - apps/api/app/
  - apps/api/tests/test_model_budget.py
  - apps/web/
  - apps/desktop/
  - apps/mobile/
  - AGENTS.md
  - GEMINI.md
  - docs/archive/
verify_commands:
  - uv run --directory apps/api --locked python -m pytest -q tests/test_model_budget.py tests/test_assistant_phase_deadlines.py tests/test_2_0_prompt_context.py tests/test_obsidian_topics.py tests/test_deepseek_llm.py tests/test_hermes_radar.py tests/test_assistant_memory_host.py
  - uv run --directory apps/api --locked python -m pytest -q tests/test_assistant_pi.py::test_real_launch_oserror_without_stop_keeps_runtime_missing_classification tests/test_assistant_pi.py::test_task_stage_is_context_and_shared_tools_keep_session_scope tests/test_assistant_pi.py::test_turn_passes_verified_member_token_to_the_tool_runtime tests/test_assistant_pi.py::test_trusted_callers_do_not_share_the_pi_session tests/test_assistant_pi.py::test_pi_turn_uses_isolated_disk_and_keeps_secret_out_of_arguments tests/test_assistant_pi.py::test_continuation_input_preserves_authorization_without_replaying_its_first_step tests/test_assistant_pi.py::test_saved_creation_data_occurs_only_in_current_message tests/test_assistant_pi.py::test_current_output_continuation_keeps_verified_receipts_in_one_model_message tests/test_assistant_pi.py::test_pi_reasoning_split_does_not_change_other_models tests/test_assistant_pi.py::test_pi_turn_requires_external_text_model tests/test_assistant_pi.py::test_new_plan_conversations_do_not_share_pi_session tests/test_pi_instruction_closure.py::test_actual_packaged_extension_node_read_is_before_pi_and_fail_closed tests/test_pi_instruction_closure.py::test_task_switch_updates_current_model_input_without_rewriting_bound_instruction_or_session tests/test_assistant_host_boundaries.py::test_public_turn_binds_real_preflight_before_process_and_preserves_selected_session tests/test_script_library.py::test_script_generator_keeps_configured_keyless_routes
  - uv --directory apps/api tool run ruff==0.15.7 check .
  - corepack pnpm run check:docs
---

# 施工单 013（A2f）— 对齐 39 条未绑定目标费用上限的旧离线单测（后端红叉破百 `136 → 97`）

> **状态：已合入并归档（PR #533，合并提交 `bde85924`）** — 分支 `weitongxucc-dev/013-a2f-goal-budget-tests`，代码提交 `97c129b2`。Tab 1 `claude` 施工（零生产代码改动、零削弱断言/守卫，3 轮对齐 26 处 `llm_goal_budget=None`、4 处 `llm_model="MiniMax-M2.5"`、1 处 `llm_model="MiniMax-M3"`）→ 主控宿主机 4 条硬门禁全绿（`105 passed in 7.49s`、`21 passed in 3.85s`、`ruff`、`check:docs`）→ Tab 2 `codex` 只读审查 `PASS WITH NOTES`（0 阻断项，本归档已收口 3 处文书备注）；云端 Run `52072193389` 后端 5 分片 JUnit 差分（对比 PR #532 Run `52067110227`）：`Backend native macOS` 保持 `0/369`、`Backend (1/4)` 保持 `0/416`、`Backend (2/4)` 保持 `0/719`、`Backend (3/4)` `69/3020 → 47/3020`（`-22 / +0`，含同夹具顺带消除 1 节点）、`Backend (4/4)` `67/3142 → 50/3142`（`-18 / +1`，新增 1 条无关偶发 `test_narration_resource_preparation::test_finalized_narration_preparation_binds_the_original_voice_audition`，本机前后串跑均通过），总计 **`136/7666 → 97/7666`**（净降 `-39`，首次破百）。`CI/Frontend`（零前端改动）仅出现 1 条既有 5s 超时抖动（`CreationTaskWorkspace.test.tsx:1500:3`）。

> 本单**零生产代码改动、零削弱预算护栏**，按仓内既有约定（`test_assistant_edit_capabilities.py:58`、`test_assistant_pi_failures.py:61`），仅为 10 个测试文件中的 **39 条**旧离线单测显式传入 `llm_goal_budget=None`。预期一次清零 `Backend (3/4)`（`-20`：`69 → 49`）与 `Backend (4/4)`（`-19`：`67 → 48`）中的同源费用阻断噪音，使后端总失败**破百**（`136 → 97`，`-39 / +0`）。`tests/test_model_budget.py` 原样保留并纳入硬门禁。

## 目标

- 要达成的用户/工程结果：
  1. **根因确认**：`001-r2` 将 `Settings.llm_goal_budget`（`apps/api/app/config.py:414`）从默认 `None` 升级为 `default_factory=default_llm_goal_budget` 后，`requires_goal(settings)`（`apps/api/app/assistant/model_budget.py:30-31`）对所有非匿名 `Settings(...)` 返回 `True`。一批早于 `eb4f0656` 的离线单元测试直接用伪造传输/桩脚本调用 `run_task_turn`/`run_plan_turn`（未传 `turn_id` + `conversation:...` 会话）或 `DeepSeekScriptGenerator.generate`/`DeepSeekTopicGenerator.generate`/`_creation_task_script_generator_for`，在到达自身断言前即命中生产 fail-closed 护栏（`assistant_pi.py:252` `FAILURE_BUDGET_BLOCKED`、`llm.py:181` / `topics.py:1892` `UNBOUND_GOAL`）。
  2. **唯一推荐修法（零生产代码改动、零削弱护栏）**：
     - 参照仓内既有示范（`apps/api/tests/test_assistant_edit_capabilities.py:58` 与 `apps/api/tests/test_assistant_pi_failures.py:61`），**仅在这 10 个授权测试文件的对应离线单测局部 `Settings(...)` 构造中显式补充 `llm_goal_budget=None`**，不得修改任何生产文件、`test_model_budget.py` 或测试自身的业务/错误断言：
       - **整文件 6 个（20 条）**：
         1. `apps/api/tests/test_assistant_phase_deadlines.py`（8 条）
         2. `apps/api/tests/test_2_0_prompt_context.py`（5 条）
         3. `apps/api/tests/test_obsidian_topics.py`（3 条）
         4. `apps/api/tests/test_deepseek_llm.py`（2 条）
         5. `apps/api/tests/test_hermes_radar.py`（1 条）
         6. `apps/api/tests/test_assistant_memory_host.py`（1 条）
       - **精确节点 4 个文件（19 条）**：
         7. `apps/api/tests/test_assistant_pi.py`（13 条：`test_real_launch_oserror_without_stop_keeps_runtime_missing_classification`、`test_task_stage_is_context_and_shared_tools_keep_session_scope`、`test_turn_passes_verified_member_token_to_the_tool_runtime`、`test_trusted_callers_do_not_share_the_pi_session`、`test_pi_turn_uses_isolated_disk_and_keeps_secret_out_of_arguments`、`test_continuation_input_preserves_authorization_without_replaying_its_first_step`、`test_saved_creation_data_occurs_only_in_current_message`、`test_current_output_continuation_keeps_verified_receipts_in_one_model_message`、`test_pi_reasoning_split_does_not_change_other_models` 3 参数化、`test_pi_turn_requires_external_text_model`、`test_new_plan_conversations_do_not_share_pi_session`）
         8. `apps/api/tests/test_pi_instruction_closure.py`（4 条：`test_actual_packaged_extension_node_read_is_before_pi_and_fail_closed` 3 参数化、`test_task_switch_updates_current_model_input_without_rewriting_bound_instruction_or_session[False]`）
         9. `apps/api/tests/test_assistant_host_boundaries.py`（1 条：`test_public_turn_binds_real_preflight_before_process_and_preserves_selected_session`）
         10. `apps/api/tests/test_script_library.py`（1 条：`test_script_generator_keeps_configured_keyless_routes`）
     - **严禁触碰**：若某个参数化或用例在补充 `llm_goal_budget=None` 后暴露了**非费用阻断的独立真实失败**，立刻停止修改该条断言并如实上报主控（不得为凑绿删改原断言！）。
- 基线分支与提交：立项快照 `main` @ `f63832ac`（docs: 归档 012-A2e（PR #532）并更新经验账本）；工作树实跑与门禁基线以 Frontmatter 的 `baseline_ref: origin/main` 解析结果为准。
- Worktree / 执行方式：`agy` + Orca 原生编排（轻量纯测试单，按 `AGENTS.md` §10 由 Tab 1 `claude` 施工 + 主控宿主机执行 4 条硬门禁并同步证据口径 + Tab 2 `codex` 只读审查 + 连续 2 轮 `BLOCK` 主控介入仲裁，人工审批闸口后合并）。纯测试调整，无需视觉走查。

## 关联 Issue

- 经验账本 `docs/lessons-inbox.md`（`2026-12-25 / 主干 CI 历史欠账`）：清理 `Backend (3/4)` 与 `(4/4)` 中占比最大的同源费用/额度阻断集群。

## 拆单前只读摸底结论

- 2026-12-27 基于 PR #532 Run `52067110227` JUnit XML 与本机实测：
  1. 命中 `model_budget_blocked` / `UNBOUND_GOAL` / `剩余额度不足` 的失败共 **42 条**，其中 3 条与本根因无关已排除（`test_script_library.py` 未配置审查 1 条、`test_creation_resource_contract.py` 1 条、`test_product_hunt.py` 1 条）；其余 **39 条**（`3/4`: 20、`4/4`: 19）100% 属未传 `llm_goal_budget=None` 的旧离线单测。
  2. 本机 `uv run --directory apps/api --locked python -m pytest -q tests/test_model_budget.py` 通过（生产预算护栏完好无损）；同批 6 个整文件 `20 failed, 46 passed in 6.69s`（20 项失败 100% 为上述 `FAILURE_BUDGET_BLOCKED` / `UNBOUND_GOAL`）。
  3. 仓内已有相同先例：`apps/api/tests/test_assistant_edit_capabilities.py:58`、`apps/api/tests/test_assistant_pi_failures.py:61` 均在离线单测局部 `Settings(..., llm_goal_budget=None)` 显式退出目标预算绑定。

## 允许修改的文件目录

- `apps/api/tests/test_assistant_phase_deadlines.py`
- `apps/api/tests/test_2_0_prompt_context.py`
- `apps/api/tests/test_obsidian_topics.py`
- `apps/api/tests/test_deepseek_llm.py`
- `apps/api/tests/test_hermes_radar.py`
- `apps/api/tests/test_assistant_memory_host.py`
- `apps/api/tests/test_assistant_pi.py`
- `apps/api/tests/test_pi_instruction_closure.py`
- `apps/api/tests/test_assistant_host_boundaries.py`
- `apps/api/tests/test_script_library.py`
- `docs/specs/active/013-a2f-unbound-unit-tests-goal-budget.md`（完工后回填验收勾选与证据栏）

## 明确不做什么

- 严禁修改 `apps/api/app/`（尤其 `model_budget.py`、`config.py`、`assistant_pi.py`、`llm.py`、`topics.py`）—— 绝不为迁就旧测试而放宽生产费用上限或 `requires_goal` 门禁。
- 严禁修改 `apps/api/tests/test_model_budget.py` 或任何非授权测试文件。
- 严禁修改上述 4 个精确节点文件中的其他无关失败用例（如 `test_assistant_pi.py` 的摘要文案/索引错误、`test_pi_instruction_closure.py` 的诊断名文案、`test_assistant_host_boundaries.py` 的导入边界、`test_script_library.py` 的未配置审查）。
- 严禁删除或削弱任何原有业务断言、错误码断言或正则匹配。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 验收勾选清单

- [x] `uv run --directory apps/api --locked python -m pytest -q tests/test_model_budget.py tests/test_assistant_phase_deadlines.py tests/test_2_0_prompt_context.py tests/test_obsidian_topics.py tests/test_deepseek_llm.py tests/test_hermes_radar.py tests/test_assistant_memory_host.py` 全绿（0 failed）
  - 实测：施工方 `claude` 自检 `105 passed in 7.59s`；主控宿主机硬门禁实测 `105 passed in 7.49s`（基线 `20 failed, 85 passed`；首轮仅补 `llm_goal_budget=None` 时为 `8 failed, 97 passed`）。第二轮对 `test_assistant_phase_deadlines.py:419` 的 `Settings(...)` 补充 `llm_model="MiniMax-M2.5"` 后，`test_non_streaming_and_streaming_share_the_phase_runner` 8 个参数化全部转绿；`test_model_budget.py` 与其余 5 个测试文件全部通过。
- [x] 第 2 条精确节点 `pytest` 命令（覆盖 `test_assistant_pi.py`、`test_pi_instruction_closure.py`、`test_assistant_host_boundaries.py`、`test_script_library.py` 共 19 条目标）全绿（若露出独立真实失败，停手如实上报）
  - 实测：施工方 `claude` 自检 `21 passed in 4.11s`；主控宿主机硬门禁实测 `21 passed in 3.85s`（基线 `20 failed, 1 passed`；首轮 `4 failed, 17 passed`；第二轮 `1 failed, 20 passed`）。第三轮按主控裁决将 `test_assistant_pi.py:981-982` 的 `llm_model="MiniMax-M2.5"` 改为 `llm_model="MiniMax-M3"` 后，`test_pi_turn_uses_isolated_disk_and_keeps_secret_out_of_arguments` 已在 `tests/test_assistant_pi.py:1037` 断言通过；19 条目标节点（含参数化共 21 个节点，另含非目标参数 `test_task_switch_updates_current_model_input_without_rewriting_bound_instruction_or_session[True]` 与 `test_script_generator_keeps_configured_keyless_routes[ollama]`）全部 0 failed。第 1037 行业务断言与所有 `--version` subprocess 替身守卫均未改动。
- [x] `uv --directory apps/api tool run ruff==0.15.7 check .` 输出 `All checks passed!`
- [x] `corepack pnpm run check:docs` 通过
- [x] `git diff --name-only origin/main -- apps/api/app/ apps/api/tests/test_model_budget.py apps/web/ apps/desktop/ apps/mobile/ AGENTS.md` 输出为空
- [x] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。本单已由主控在宿主机完成 4 条硬门禁实跑，并经 Tab 2 `codex` 只读审查（`PASS WITH NOTES`）与 PR #533 云端 CI（Run `52072193389`）分片差分核验。

- [x] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：
  - 10 个授权测试文件共 26 处 `Settings(...)` 构造追加 `llm_goal_budget=None`（`test_assistant_phase_deadlines.py` 1、`test_2_0_prompt_context.py` 5、`test_obsidian_topics.py` 3、`test_deepseek_llm.py` 2、`test_hermes_radar.py` 1、`test_assistant_memory_host.py` 1、`test_assistant_pi.py` 8、`test_pi_instruction_closure.py` 3、`test_assistant_host_boundaries.py` 1、`test_script_library.py` 1），均位于 39 条目标离线单测及其共用 `controlled_pi_runtime` fixture 内。
  - 按主控第二轮/第三轮裁决补充 `llm_model` 对齐：4 处 `llm_model="MiniMax-M2.5"`（`test_assistant_phase_deadlines.py:419`、`test_assistant_pi.py:877`、`test_assistant_pi.py:923`、`test_assistant_pi.py:953`）+ 1 处 `llm_model="MiniMax-M3"`（`test_assistant_pi.py:981-982`，与该用例 `models.json` 断言期望一致）。
  - `requires_goal(settings)` 在 `settings.llm_goal_budget is None` 时返回 `False`（`apps/api/app/assistant/model_budget.py:30-31`）；`effective_llm_model` 在 `settings.llm_model` 非空时直接返回该值（`apps/api/app/config.py:539-540`）。生产代码、业务断言（含 `test_assistant_pi.py:1037`）、错误码断言、正则匹配与 `--version` 替身零改动。
- [x] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：见下方“验证命令与结果”（区分施工方 `claude` 自检 `105 passed in 7.59s` / `21 passed in 4.11s` 与主控宿主机硬门禁 `105 passed in 7.49s` / `21 passed in 3.85s`）。39 条目标节点及共用 fixture 用例 `test_acknowledged_stop_preserves_partial_markdown_when_stream_io_raises_oserror` 在云端 Run `52072193389` 共计消除 40 条失败（`Backend (3/4)` `-22`、`Backend (4/4)` `-18`）。
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据（纯测试对齐，未做桌面/手机真人交互）：留空——未做桌面/手机真人交互。
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：留空——仅离线单测 `Settings` 构造对齐，无持久化/版本回读变更。
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：留空——纯测试对齐，无真实产物（探针/播放/导出）。
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：留空——本单已完成宿主机硬门禁、跨引擎只读 QA 与云端 CI 全量 5 分片 JUnit 差分（`136/7666 → 97/7666`，消除 40 条目标/同夹具失败；`Backend (4/4)` 出现 1 条无关偶发 `test_narration_resource_preparation::test_finalized_narration_preparation_binds_the_original_voice_audition`，已本机前后串跑复测全绿并记入 `docs/lessons-inbox.md`），因属纯离线测试夹具对齐，无真实交互/持久化/真实产物端到端验收。

### 三轮对齐记录（全程未修改原业务断言、错误码断言、正则与 `--version` 替身）

- 第一轮：在 10 个授权测试文件 26 处 `Settings(...)` 构造追加 `llm_goal_budget=None`；验证命令 1 `105 项中 8 failed / 97 passed`，验证命令 2 `21 项中 4 failed / 17 passed`；停报 12 条解除费用阻断后暴露的模型目录子进程冲突（`test_assistant_phase_deadlines.py:405 version_only` / `test_assistant_pi.py:50 version` 只接受 `--version`，被 `pi_model_catalog._read_snapshot` 的 node 子进程调用触发）。
- 第二轮：按主控裁决在 5 处 `Settings(...)` 构造补充 `llm_model="MiniMax-M2.5"`（`test_assistant_phase_deadlines.py:419`、`test_assistant_pi.py:877/923/953/981`）；验证命令 1 `105 passed`，验证命令 2 `20 passed, 1 failed`；唯一停报 `test_pi_turn_uses_isolated_disk_and_keeps_secret_out_of_arguments` 在 `test_assistant_pi.py:1037` 断言失败（期望 `{"id": "MiniMax-M3", "samplingParams": {"reasoning_split": True}}`，显式 `MiniMax-M2.5` 实际写入 `{"id": "MiniMax-M2.5"}`）。
- 第三轮：按主控裁决仅将 `test_assistant_pi.py:981-982` 的 `llm_model="MiniMax-M2.5"` 改为 `llm_model="MiniMax-M3"`；其余 4 处 `llm_model="MiniMax-M2.5"`、26 处 `llm_goal_budget=None` 与第 1037 行断言原封不动；验证命令 1 `105 passed, 0 failed`，验证命令 2 `21 passed, 0 failed`，`ruff` 与 `check:docs` 均 exit 0。

### 验证命令与结果

```text
命令：uv run --directory apps/api --locked python -m pytest -q tests/test_model_budget.py tests/test_assistant_phase_deadlines.py tests/test_2_0_prompt_context.py tests/test_obsidian_topics.py tests/test_deepseek_llm.py tests/test_hermes_radar.py tests/test_assistant_memory_host.py
结果：施工方自检 `105 passed in 7.59s`；主控宿主机硬门禁 `105 passed in 7.49s`（基线 20 failed, 85 passed；首轮 8 failed, 97 passed）。全部 0 failed，含 test_model_budget.py。

命令：uv run --directory apps/api --locked python -m pytest -q tests/test_assistant_pi.py::<11 个函数> tests/test_pi_instruction_closure.py::<2 个函数> tests/test_assistant_host_boundaries.py::test_public_turn_binds_real_preflight_before_process_and_preserves_selected_session tests/test_script_library.py::test_script_generator_keeps_configured_keyless_routes（施工单第 2 条完整命令）
结果：施工方自检 `21 passed in 4.11s`；主控宿主机硬门禁 `21 passed in 3.85s`（基线 20 failed, 1 passed；首轮 4 failed, 17 passed；第二轮 1 failed, 20 passed）。全部 0 failed，覆盖全部 19 条目标节点及非目标参数 [True]、[ollama]。

命令：uv --directory apps/api tool run ruff==0.15.7 check .
结果：All checks passed!（exit 0）

命令：corepack pnpm run check:docs
结果：[check-docs] 检查通过 ✓（exit 0；活动 Markdown 69 个；292 条相对链接/锚点全部存在，131 处章节/显式锚点全部可解析；归档隔离、docs/README.md 登记、体积阈值、.env 入库检查均通过）

命令：git diff --name-only origin/main -- apps/api/app/ apps/api/tests/test_model_budget.py apps/web/ apps/desktop/ apps/mobile/ AGENTS.md
结果：（空输出）
```

### 改动计数（`git diff -- apps/api/tests/` 核对）

- `llm_goal_budget=None`：26 处（10 个授权测试文件）
- `llm_model="MiniMax-M2.5"`：4 处（`test_assistant_phase_deadlines.py:419`、`test_assistant_pi.py:877/923/953`）
- `llm_model="MiniMax-M3"`：1 处（`test_assistant_pi.py:981-982`）
- `git status --short`：仅施工单授权的 11 个文件（10 个测试文件 + 本施工单文档）
