# 施工单 004（R1）— 自然语言理解旁路彻底收敛（摸底补全版，待拍板是否拆为 004-r1a / 004-r1b）

> 按 `docs/specs/_template.md` 填写。本单属于第 2 波；已基于 `main` @ `deceae96`（PR #524 合入后）完成全仓调用链只读摸底。**当前为补全图纸状态，建议拆成 `004-r1a`（对话台 Pi 主循环旁路摘除）与 `004-r1b`（剪辑台 `raw_command` 解析器与前端入口收敛）两张串行单后再开 Worktree。**

## 目标

- 要达成的用户/工程结果：彻底摘除自然语言编辑的正则、关键词与固定词表快路径，不留文本兜底开关；用户点击按钮/控件的手动编辑继续零模型确定性执行；工具内部权限、费用、版本、幂等与参数校验全部保留；凡通过对话框输入的自然语言请求，统一交由 Pi 模型理解与追问。
- 基线分支与提交：`main` @ `deceae96`（fix(api): 005-A1 清理 Backend lint 并修复 SDK 桥 Python 解析）
- Worktree / 负责引擎：`codex`（核心状态机、跨模块改造）
- 跨会话质检：代码只读质检 `claude`（按 `.agents/roles/qa.md` 输出红黄牌三级裁决与两段式汇报）；`004-r1b` 若涉界面交互改动，另由 `antigravity`（`agy`）做只读视觉走查。

## 关联 Issue

- WIL-28（双入口共享同一真实状态）、WIL-25、WIL-29、WIL-36（剪辑链路）、WIL-205（收尾编辑）

## 拆单前只读摸底结论与拆单建议

经对原 12 个核心模块及全仓调用链只读核查，本需求实际跨越**两套解耦清晰但体量差异巨大的层级**（合计 35+ 后端文件、1 个 Node 运行时文件、前端 `CreationTaskWorkspace` 相关组件及 20+ 测试文件）：

1. **推荐第 1 阶段 `004-r1a`（对话台 Pi 主循环 NLU 旁路彻底摘除 — 纯后端 + `session.mjs`，零前端交互破坏，建议优先开工）**
   - 摘除对话请求进入 Pi 模型前的全部正则/固定句式劫持：`local_edit`（含 `resolve_local_edit` / `apply_local_edit` / `completed_local_edit` / `回放刚才修改的片段` 硬编码短语 / `bound_commands` / `fixed_*`）、`subtitle_only`（含 `turn.py` + `subtitle_completion.py` + `agent_runtime/session.mjs`）、`home_plan_turn_use_case.py` 的 `save_only` 正则，以及 `intent_use_case.py`（`is_bilingual_variant_goal` / `reject_discussion_only_input`）与其 8 处调用方（含 `main.py:3454` 与 `request_workflow_use_case.py:258` 两处裸中文正则）。
   - 保护边界：**严禁误动** `apps/api/app/voice.py` 与 `apps/web/src/lib/api/materials.ts` 中用于“本机 Whisper 语音转写”的同名 `local_only` 参数；前端 `apps/web/src/lib/api/creation-tasks.ts:278` 的可选字段 `local_only?: true` 在 `004-r1a` 可先保持 schema 向后兼容避免跨端破坏。
2. **推荐第 2 阶段 `004-r1b`（剪辑台 `raw_command` 中文解析器体系退役 — 跨前后端，需主理人先定产品红灯边界）**
   - 原草稿的 `command_compile.py`、`compound_edits.py`、`subtitle_style.py`、`audio_timeline.py`（`compile_audio_command`）、`visual_effects.py`（`compile_visual_command` / `compile_crop_command`），以及摸底新发现的 3 个漏列同类模块：`graphic_overlays.py`（`compile_overlay_command`）、`narration.py`（`compile_narration_command`）、`avatar_lipsync.py`（`compile_person_edit_command`）。
   - 上述解析器直接支撑 `/edits/preview` 与 `/edits/{id}/selection/preview` 的 8 个后端预览用例，并挂在前端 `CreationTaskWorkspace.tsx`、`EditPreviewCard.tsx`、`ResourceAudioAdoption.tsx` 上；直接删除会导致剪辑台现有入口报错，需主理人先拍板“剪辑台文本命令框改走 Pi 对话”还是“彻底下线文本框只留结构化控件”。

## 允许修改的文件目录（完整摸底清单）

### 阶段 A（推荐拆为 `004-r1a` — 对话台 NLU 旁路拆除）

- **对话主循环与 `local_edit` / `subtitle_only` 链路**：
  - `apps/api/app/assistant/task_turn_use_case.py`
  - `apps/api/app/assistant/task_turn_routes.py`
  - `apps/api/app/assistant/conversation_routes.py`（仅 `local_only` 透传核对）
  - `apps/api/app/assistant/local_edit.py`
  - `apps/api/app/assistant/local_edit_completion.py`
  - `apps/api/app/assistant/subtitle_completion.py`
  - `apps/api/app/assistant/turn.py`（仅 `subtitle_only` / `standalone_subtitle_context` 接线）
  - `apps/api/agent_runtime/session.mjs`（仅 `subtitleOnly` 消费侧清理）
  - `apps/api/app/assistant/edit_evidence.py`（脱钩 `bind_command`）
  - `apps/api/app/conversation_repository.py`（脱钩 `completed_local_edit`）
  - `apps/api/app/creation/editing/bound_commands.py`
  - `apps/api/app/creation/editing/fixed_command.py`
  - `apps/api/app/creation/editing/fixed_shot.py`
  - `apps/api/app/creation/editing/fixed_audio.py`
- **首页/计划流中文意图正则及全部调用方**：
  - `apps/api/app/assistant/home_plan_turn_use_case.py`（移除 `save_only` 正则）
  - `apps/api/app/creation/intent_use_case.py`（移除 `is_bilingual_variant_goal` / `reject_discussion_only_input` 正则）
  - `apps/api/app/main.py`（仅第 3453–3454 行 `reject_discussion_only_input` 与裸正则 `不要|先别...采用`）
  - `apps/api/app/creation/request_workflow_use_case.py`（第 176/258/399 行，含裸正则 `同一主题...版本`）
  - `apps/api/app/assistant/execution_binding.py`（第 168 行）
  - `apps/api/app/assistant_goal_continuation.py`（第 155/322 行）
  - `apps/api/app/assistant/source_task_binding.py`（第 40 行）
  - `apps/api/app/assistant/task_business.py`（第 1010 行）
  - `apps/api/app/creation/editing/timeline_restore_use_case.py`（第 439 行）
  - `apps/api/app/creation/editing/control_use_case.py`（第 58 行）
- **阶段 A 对应退役/更新测试清单**：
  - `apps/api/tests/test_assistant_direct_edits.py`
  - `apps/api/tests/test_assistant_fine_edit_api.py`
  - `apps/api/tests/test_assistant_edit_chain.py`
  - `apps/api/tests/test_music_gain_completion.py`
  - `apps/api/tests/test_first_source_subtitle.py`
  - `apps/api/tests/test_timeline_bindings.py`
  - `apps/api/tests/test_task_assistant_timeline_snapshot.py`
  - `apps/api/tests/test_assistant_trace.py`
  - `apps/api/tests/test_creation_intent_use_case.py`
  - `apps/api/tests/test_home_creation_continuation.py`
  - `apps/api/tests/test_creation_script_goal_authority.py`
  - `apps/api/tests/test_script_current_instruction.py`
  - `apps/api/tests/test_workspace_assistant_turn_routes_metadata.py`

### 阶段 B（推荐拆为 `004-r1b` — 剪辑台旧 `raw_command` 解析器与前端入口收敛，待主理人定红灯交互边界）

- **后端解析器与 8 个预览用例**：
  - `apps/api/app/creation/editing/command_compile.py`、`apps/api/app/compound_edits.py`、`apps/api/app/subtitle_style.py`、`apps/api/app/audio_timeline.py`、`apps/api/app/visual_effects.py`、`apps/api/app/graphic_overlays.py`、`apps/api/app/narration.py`、`apps/api/app/avatar_lipsync.py`
  - `apps/api/app/creation/editing/command_preview_use_case.py`、`compound_use_case.py`、`compound.py`、`subtitle_use_case.py`、`metadata_use_case.py`、`audio_edit_use_case.py`、`narration_preview_use_case.py`、`person_preview_use_case.py`（及 `apps/api/app/main.py` 第 93 行 `compile_compound_edit` 导出）
- **前端关联入口**：
  - `apps/web/src/components/CreationTaskWorkspace.tsx`、`apps/web/src/components/creation-task/EditPreviewCard.tsx`、`apps/web/src/components/resource-library/ResourceAudioAdoption.tsx`、`apps/web/src/lib/api/creation-tasks.ts`
- **阶段 B 对应退役/更新测试清单**：
  - `apps/api/tests/test_montage_pipeline.py`、`test_audio_timeline.py`、`test_subtitle_style.py`、`test_graphic_overlays.py`、`test_compound_selection.py`、`test_creation_audio_mix.py`、`test_pi_instruction_closure.py`、`test_creation_task_script_grounding.py`、`apps/web/src/components/__tests__/CreationTaskWorkspace.test.tsx`、`apps/web/src/components/__tests__/CreationTaskWorkspaceSaveFeedback.test.tsx`

## 明确不做什么

- 不删参数/权限/版本/幂等/费用校验：EditCompiler 类型化操作、`model_budget.py` 账本、任务授权、版本 CAS 全部保留。
- 不误删 `apps/api/app/voice.py`、`apps/web/src/lib/api/materials.ts`、`tests/test_material_voice_notes.py`、`tests/test_setup_preflight.py` 中用于本机 Whisper 语音转写的 `local_only` 参数。
- 不碰 `topics.py` / `subtitle_tracks.py` / `semantic_trim.py` 的模型调用（001-R2 已收口）。
- 不新增任何中文句式、关键词或正则意图匹配；不修改 `AGENTS.md`。
- 不顺手处理 A2 重型 CI 欠账（8 个 `receipt-status`、3 个 `AssistantInputTurnEnded`、Linux `HostResourceDecision` 与超时）。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 本机与 Worktree 可靠 Python/pytest 运行说明（防环境踩坑）

> 注意：**不要直接运行 `apps/api/.venv/bin/pytest`**（目录迁移/工作树复制后该 wrapper 脚本的 shebang 可能失效并报 `bad interpreter`）。新 Worktree 缺 `.venv` 时先执行 `(cd apps/api && uv sync --locked)`，之后统一用 `cd apps/api && .venv/bin/python -m pytest ...` 或 `cd apps/api && uv run --no-sync python -m pytest ...`。

## 验收勾选清单

- [ ] 自然语言编辑统一由 Pi 模型理解，授权范围内的正则/词表快路径全部退役（见旧路径退役核验）
- [ ] 手动控件编辑仍零模型调用（真实入口验证，不接受仅 mock 单测宣布完工）
- [ ] 权限/费用/版本/幂等/参数校验仍“拦得住且不误拦”（双向验证），已补前置契约测试断言
- [ ] 已运行施工单要求的验证命令（含 Ruff 零报错、Node SDK 桥测试与对应 pytest 文件）
- [ ] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」

## 完工证据栏（按 6 级证据链如实填写）

- [ ] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：
- [ ] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：

### 旧路径退役核验（R1 专属）

- [ ] `rg` 确认阶段 A 文件（`local_edit.py`、`local_edit_completion.py`、`subtitle_completion.py`、`bound_commands.py`、`fixed_*.py`、`intent_use_case.py`、`home_plan_turn_use_case.py`、`turn.py`、`session.mjs`、`main.py:3454`、`request_workflow_use_case.py:258`）不再存在中文句式/关键词/正则意图匹配或 `subtitleOnly` / `save_only` 旁路
- [ ] （若包含阶段 B）`rg` 确认 `command_compile.py`、`compound_edits.py`、`subtitle_style.py`、`audio_timeline.py`、`visual_effects.py`、`graphic_overlays.py`、`narration.py`、`avatar_lipsync.py` 不再存在自然语言中文解析函数

### 验证命令与结果

```text
命令：
  1. cd apps/api && uvx "ruff==0.15.7" check .
  2. cd apps/api && node --test tests/test_installed_pi_sdk_resolver.mjs tests/test_assistant_sdk.mjs agent_runtime/tests/*.test.mjs
  3. cd apps/api && .venv/bin/python -m pytest -q <本单改动对应测试文件清单>
  4. corepack pnpm test:web-contract && node --test scripts/yaohe.test.mjs
结果：（施工后填写）
```
