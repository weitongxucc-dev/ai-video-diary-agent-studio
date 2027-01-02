> 已归档 · 2026-12-31。默认不读，现行要求查 PRD.md §4.2，挂起范围查 004-R1b。阶段 A 的合入证据和当时的总单快照。旧授权不再生效，阶段 B 未开工。

# 施工单 004（R1 总单）— 自然语言理解旁路彻底收敛

> **当前状态（2026-12-26 更新）**：
> - **阶段 A（`004-r1a` — 对话台 Pi 主循环 NLU 旁路拆除 + 当前回合结构化授权）**：**已销账**（2026-12-26 通过 PR #525 合入 `main`，合并提交 `6ce21e3b` / 代码提交 `bdd15437`，Tab 2 `PASS`；下方完整保留本阶段验收证据与补充授权记录）。
> - **阶段 B（`004-r1b` — 剪辑台 8 个 `raw_command` 解析器及前端组件收敛）**：**挂起待拍板**（待主理人后续拍板剪辑台文本命令框产品去留后再起草独立施工单；因此本总单暂留 `docs/specs/active/`，不随阶段 A 归档）。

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

- [x] 对话台 Pi 主循环 NLU 旁路已摘除（`local_edit` / `subtitle_only` / `save_only` 正则 / `reject_discussion_only_input` / `is_bilingual_variant_goal` /「回放刚才修改的片段」及其中文正则快路径全部退役）；剪辑台与历史兼容的残留正则精确划出至 `004-r1b`（见「划出至 004-r1b 残留清单」）。`apps/api/app/creation/editing/edit_scope.py::clip_tail_blocker` 仍在 `task_turn_use_case.py:486,670,777` 于进入 Pi 前被调用，属主控冻结划归 `004-r1b` 的活路径例外，本单未改。
- [ ] 手动控件编辑仍零模型调用：004-r1a 为纯后端，不覆盖剪辑台手动控件（归挂起 004-r1b），本波未做真实入口验证
- [x] 当前输入双向授权验证覆盖采用、覆写、选声、开始和继续制作，合法后台事件可进入执行绑定。首页保留原素材校验与事务内复查。
- [x] 已运行完整验证命令，逐项结果见下方。未修改指定三个接口文件。
- [x] 本次黄灯授权的 17 项新增失败已清零，两个文件 117/117 通过。
- 据主理人转达，Tab 2 最终只读复审结论为 **PASS**，无红牌阻断项。已获准提交并提 PR，合并须另经主理人确认。

## 完工证据栏（按 6 级证据链如实填写）

- [x] `STATIC_WIRING_CONFIRMED`　旁路退役边界见下。已有任务经 `main.py`、`script_draft_use_case.py`、`task_business.py`、`execution_binding.py` 校验本轮授权。首页 `source_task_binding.py` 复用精确读键，单独判断阻断记录。
- [x] `RUNTIME_CALL_CONFIRMED`　HTTP 路由、生产仓储及临时 SQLite 回读已覆盖当前输入的正反例。失败和未覆盖项见末尾。
- [ ] `REAL_INTERACTION_CONFIRMED`　未从真实对话入口调用在线模型。
- [ ] `PERSISTED_EFFECT_CONFIRMED`　仅隔离库验证写入与拒绝未变更，未验证真实模型回合持久化及重启回放。
- [ ] `REAL_OUTPUT_CONFIRMED`　无本轮真实创作链路的成片、探针和播放证据。
- [ ] `END_TO_END_ACCEPTED`　未验收真实费用、跨端或完整交付。

### 旧路径退役核验（R1 专属）

- [x] `rg` 确认阶段 A 文件不再存在中文句式/关键词/正则意图匹配或 `subtitleOnly` / `save_only` 旁路：`rg "resolve_local_edit|apply_local_edit|subtitle_only|subtitleOnly|standalone_subtitle_context|reject_discussion_only_input|is_bilingual_variant_goal|bind_command|BOUND_FORMS|回放刚才修改的片段|本地回放|save_only|subtitleEditView|subtitleExtension" app/assistant app/creation app/main.py agent_runtime/session.mjs` 已无 NLU 旁路命中；7 个旁路模块已物理删除；`git diff` 确认 `local_edit.py` 只剩拒绝信号（-213 行）。`rg` 仍命中的两类边界均属结构化枚举/冻结例外、非正则意图匹配：① 类型化 `save_only` 枚举与回放读分支（`SourceTaskDeliveryIntent = Literal["render_adopted","pending_edits","save_only"]` 及 `adopted_source_delivery.py` / `task_business.py:1044` / `result_projection.py:540` / `task_turn_use_case.py:528`，结构化枚举非正则）；② `control_use_case.py:103,110,129` 的局部 `subtitle_only`（`004-r1b` 冻结例外）。`apps/api/app/creation/editing/edit_scope.py::clip_tail_blocker` 仍在 `task_turn_use_case.py:486,670,777` 于进入 Pi 前被调用，属主控冻结划归 `004-r1b` 的活路径例外。残余正则与历史兼容边界见下条「划出至 004-r1b 残留清单」。
- [x] `划出至 004-r1b 残留清单`（本单严禁修改、冻结保留，逐条精确到文件与行号）：
  - `apps/api/app/creation/editing/edit_scope.py:15-51`：`_track_only` / `clip_tail_blocker`
  - `apps/api/app/creation/editing/control_use_case.py:79-98`：`require_discard_instruction` 与局部 `subtitle_only`（使用处 :103/:110/:129）
  - `apps/api/app/creation/editing/timeline_restore_use_case.py:165-230`：`require_restore_instruction` / `require_audio_restore_instruction` 恢复命令正则
  - `apps/api/agent_runtime/context-policy.mjs:221`：`subtitleEditView` 死代码及对应测试
  - `apps/api/app/assistant/task_turn_use_case.py:597-598,660-661`：`local_only` 透传与回放读兼容分支
  - `apps/api/app/conversation_repository.py:2087`：`completed_local_edit` 历史回放只读兼容
  - `apps/api/app/assistant_goal_continuation.py:315-320`：`resume_creation_request.validate_instruction` 停止/继续正则（resume 流程保留）
  - `apps/api/app/creation/request_workflow_use_case.py:168-176,242-246`：数量/时长与“今天收到/不限今天”素材范围确定性数据校验正则（非 NLU 意图匹配，拆除会牵连清单内测试）；原 `248-258` 的「系列|分集|不同主题」关系正则已拆除，模型结构化 `output_relation` 不再被覆盖
- [x] 阶段 B 不适用（本单仅执行 004-r1a，不含 `raw_command` 解析器与前端入口退役）。

### 补充授权（主控黄灯放行）

主控拍板本轮一并退役 6 个依赖已删除老规则（`reject_discussion_only_input` / `is_bilingual_variant_goal` 旁路行为）的清单外测试，避免给主干 CI 引入新的失败项。最小补充授权仅限以下 3 个测试文件，严禁触碰新的生产代码或 `apps/web/`：

- `apps/api/tests/test_creation_request_api.py`（3 处：双语变体、消费输入复用、讨论输入采用）
- `apps/api/tests/test_narration_voice_selection_http.py`（2 处：只讨论/只写文案的旁白选声拒绝）
- `apps/api/tests/test_source_task_binding.py`（1 处：讨论文本的原片采用）

修改底线：仅退役/更新直接断言上述已删旁路行为的用例，未削弱权限、费用、版本、幂等或其他无关业务断言。

### 补充授权（Tab 2 第 1 轮红牌裁决）

Tab 2 只读质检第 1 轮给出 BLOCK，拦出「类型化授权状态保护被误删（授权覆盖回归）」与「施工单证据栏口径失实」两类问题。主控统一裁决最小补充授权如下：

- 新增放行生产文件：`apps/api/app/creation/script_draft_use_case.py`（仅补回类型化授权校验，严禁顺手改无关逻辑）。
- 正式划给 `004-r1b` / 后续账本的冻结边界（本单严禁修改，见「划出至 004-r1b 残留清单」）。
- 阻断项修复：在采用/替换原稿/执行绑定/选声前，基于当前回合 `(turn_id, input_id)` 已持久化结构化意图 fail-closed 校验，仅 `source_kind == 'business_event'` 后台续跑回读原冻结委托；已拆除 `request_workflow_use_case.py` 原 `248-258` 的关系正则（`系列|分集|不同主题`），模型结构化 `output_relation` 不再被覆盖。
- 测试口径：阶段 A 清单现存 12 个测试文件 + 新增契约测试（共 13 个文件），补充授权 3 个测试文件另计。

### 补充授权（前轮方案 A，首页口径由选项 1 更新）

主理人批准按「方案 A（当前回合显式持久化授权 + 缺记录 fail-closed）」一次性收口。新增放行生产文件：`apps/api/app/assistant/catalogue.py`、`apps/api/app/assistant/model_context.py`（仅同步 `record_input_understanding` 触发提示与授权说明，消除旧提示词中“无需调用”与 fail-closed 的冲突，不改工具白名单以外逻辑）。

已授权的联动测试子集如下。

- `apps/api/tests/test_source_task_goal_continuation.py`（保留后台续跑来源，已移除首页理解补写）
- `apps/api/tests/test_source_task_input_anchor.py`（`anchor_case` 夹具当前回合 `adoption` 落盘）
- `apps/api/tests/test_media_canvas_acceptance.py`（`adopt_mixed_timeline` 当前回合 `adoption` 落盘）
- `apps/api/tests/test_creation_execution.py`（`_seed_background_business` 补回冻结 `plan.creation_intent = goal_delegation`）

### 004-R1a 黄灯补充授权与清零复验（2026-12-26）

工作树 `/Volumes/Dujiangyan-VM/Orca/main/pilchard`，当前分支 `weitongxucc-dev/fix-failure-triage-test`，送审基线 `4714076767574dabe9afd9067c3f669ed3e2098b`。

- 唯一生产纠偏为 `apps/api/app/conversation_repository.py::_task_turn_source`。手动任务的计划可能没有委托，后台子回合原先只读自身理解，丢失了真正的来源授权。现在先验证目标、成员、对话、版本和来源键，子回合没有自身理解时才读取 `source_input_turn_id or root["id"]`。有追加键只读对应的已消费或已完成输入，无追加键只读原输入理解。沿用既有委托判定。
- 仅新增放行 `apps/api/tests/test_assistant_edit_execution_continuation.py` 和 `apps/api/tests/test_assistant_goal_api.py`。两文件仅在触发执行、续跑或核对拒绝顺序的人类回合通过 `record_input_understanding` 记录 `adoption` 或 `effective_modification`。未直写事件，未改作业绑定、回放、版本、403 身份顺序和流式断言。
- 已授权的 `apps/api/tests/test_r1a_nlu_bypass_removed.py` 使用真实仓储、目标领取与重开回读。验证手动任务有授权放行，查询、澄清、候选和无记录拒绝，子回合自身理解优先，追加输入能跨回合精确取回。定点先跑 6 failed、1 passed，修复后 7 passed、0 failed，均另有 17 项未选中。

以下命令从工作树根目录逐条运行。定点选跑与完整文件有重叠，不累加，完整日志在本机临时目录 `/tmp/pilchard-r1a-close.ZxsEDT`。

```bash
cd apps/api && .venv/bin/python -m pytest -q tests/test_r1a_nlu_bypass_removed.py -k business_event
cd apps/api && .venv/bin/python -m pytest -q tests/test_assistant_edit_execution_continuation.py tests/test_assistant_goal_api.py
cd apps/api && .venv/bin/python -m pytest -q tests/test_home_source_task_result.py tests/test_source_task_api.py tests/test_script_generation_agent_scope.py
cd apps/api && .venv/bin/python -m pytest -q tests/test_r1a_nlu_bypass_removed.py tests/test_script_current_instruction.py tests/test_creation_request_api.py tests/test_narration_voice_selection_http.py tests/test_source_task_binding.py
cd apps/api && .venv/bin/python -m pytest -q tests/test_assistant_execution_input_source.py tests/test_assistant_input_goals.py
cd apps/api && uvx "ruff==0.15.7" check .
cd apps/api && node --test tests/test_installed_pi_sdk_resolver.mjs tests/test_assistant_sdk.mjs agent_runtime/tests/*.test.mjs
corepack pnpm test:web-contract && node --test scripts/yaohe.test.mjs && corepack pnpm run check:docs
```

- 执行及接续 117 passed, 0 failed，前轮新增 17 项全部通过。三个保护文件 32 passed, 0 failed。定点授权 105 passed, 0 failed。额外核对执行来源与输入目标 37 passed, 0 failed。
- Ruff 全目录 0 报错，SDK 桥 123/123，Web 契约通过，CLI 84/84，文档检查通过。三个保护文件与 `apps/web/` 对 HEAD 无差异。`untitled.excalidraw` 未触碰，仍未跟踪、未暂存。
- 本轮未重跑前轮 41 项既有基线失败，不判为已修复。后台取消时异步撤权回调仍未验证，未额外模拟。真实模型、费用、媒体输出与端到端验收仍未验证。

### 前轮选项 1 修补与验证记录（2026-12-26）

前轮工作树 `/Volumes/Dujiangyan-VM/Orca/main/pilchard`，分支 `weitongxucc-dev/pilchard`，HEAD `4714076767574dabe9afd9067c3f669ed3e2098b`，候选为未提交差异。以下数据保留作前后对照，本次结果见上方黄灯清零复验。

前轮扩大回归去重后有 58 项失败，其中 41 项在基线复现，另 17 项已在本次修复后复跑通过。单文件排查额外出现的两项失败在下方单列。

- 已有作品按工作区、成员和 `input_id or turn_id` 精确读委托。新追加输入不能借用初始回合。采用、覆写、选声与执行缺本轮委托均拒绝。HTTP 开始与继续制作也在绑定时校验，后台工具选声写入前走同一判断。文案生成缺目标成员字段时使用已核验操作者，不把生成草稿升级为采用。
- 已有作品回归保留 `goal_delegation`。真实仓储记录 `query / clarification / candidate / adoption`，分别验证原输入和已消费追加输入。拒绝时回读正文、采用记录、时间戳和已选声音，检查没有新作业。授权后复核 200。已领取的 `business_event` 用冻结委托通过绑定，不代表真实出片。
- 首页原片无旧计划可继承，仅在精确当前请求已记录非制作意图，或当前理解为查询、澄清、候选时阻断。追加时只读追加输入自己的理解，采用前再检查。合法直建继续受素材、手机选片、固定来源和区间约束。移除合法绑定用例的人造请求，以及 `test_source_task_goal_continuation.py` 的 `events_json` 直写和依赖它的首页补写。
- 核对 `assistant_pi.py` 的首页 `PLAN_PROMPT` 和 `turn.py` 的已有任务分流。首页无前置落盘提示，`catalogue.py`、`model_context.py` 本轮无需改动，保留已有作品先记录理解的要求。

#### 完整复跑命令

每条从工作树根目录独立运行。文件有交叉的组用于复核，不累计通过数。已退役的 `test_music_gain_completion.py` 不计入。

**指定三个接口文件保持原样** `32 passed, 0 failed`

```bash
cd apps/api && .venv/bin/python -m pytest -q tests/test_home_source_task_result.py tests/test_source_task_api.py tests/test_script_generation_agent_scope.py
```

**当前输入、采用、选声、覆写、原片绑定与退役契约** `98 passed, 0 failed`

```bash
cd apps/api && .venv/bin/python -m pytest -q tests/test_script_current_instruction.py tests/test_r1a_nlu_bypass_removed.py tests/test_creation_request_api.py tests/test_narration_voice_selection_http.py tests/test_source_task_binding.py
```

**阶段 A 其余现存文件及契约涉及的回归** `261 passed, 6 failed`

```bash
cd apps/api && .venv/bin/python -m pytest -q tests/test_assistant_direct_edits.py tests/test_assistant_fine_edit_api.py tests/test_assistant_edit_chain.py tests/test_first_source_subtitle.py tests/test_timeline_bindings.py tests/test_task_assistant_timeline_snapshot.py tests/test_assistant_trace.py tests/test_creation_intent_use_case.py tests/test_home_creation_continuation.py tests/test_creation_script_goal_authority.py tests/test_workspace_assistant_turn_routes_metadata.py
```

**联动首轮（仅作修复追踪，最终结果见下面两组）** `780 passed, 36 failed`

```bash
cd apps/api && .venv/bin/python -m pytest -q tests/test_source_task_goal_continuation.py tests/test_source_task_input_anchor.py tests/test_source_task_render.py tests/test_media_canvas_acceptance.py tests/test_creation_execution.py tests/test_creation_task_script_grounding.py tests/test_script_window_http.py tests/test_production_foundation.py tests/test_assistant_script.py tests/test_reply_script_transfer.py tests/test_assistant_goal_source_delivery.py tests/test_assistant_pi.py tests/test_creation_task_knowledge_adoption.py tests/test_narration_voice_selection_receipts.py tests/test_task_narration_routes_metadata.py
```

联动首轮其余 35 项与下表联动节点一致，另有一个新增失败 `tests/test_creation_execution.py::test_host_task_business_reads_sealed_memory_and_fences_late_cancellation`。原后台目标没有冻结委托，此时应保留权限拒绝 403。已将它与真人本轮缺记录的 409 分开，未修改取消用例或放松授权。该用例断言拒绝与原作业仍排队，单凭 403 无法证明走到最后的撤权回调。执行全文件复跑中该项已通过，余下失败为下表的命名段落恢复用例。

**最终联动复跑之一，执行全文件** `241 passed, 1 failed`

```bash
cd apps/api && .venv/bin/python -m pytest -q tests/test_creation_execution.py
```

**最终联动复跑之二，其余 14 个文件** `540 passed, 34 failed`

```bash
cd apps/api && .venv/bin/python -m pytest -q tests/test_source_task_goal_continuation.py tests/test_source_task_input_anchor.py tests/test_source_task_render.py tests/test_media_canvas_acceptance.py tests/test_creation_task_script_grounding.py tests/test_script_window_http.py tests/test_production_foundation.py tests/test_assistant_script.py tests/test_reply_script_transfer.py tests/test_assistant_goal_source_delivery.py tests/test_assistant_pi.py tests/test_creation_task_knowledge_adoption.py tests/test_narration_voice_selection_receipts.py tests/test_task_narration_routes_metadata.py
```

**移除首页事件直写后复跑夹具与全部导入者** `92 passed, 3 failed`

```bash
cd apps/api && .venv/bin/python -m pytest -q tests/test_source_task_goal_continuation.py tests/test_assistant_goal_source_delivery.py tests/test_model_budget.py
```

**后台接续、追加输入与原作业回读复核** `6 passed, 0 failed, 236 deselected`

```bash
cd apps/api && .venv/bin/python -m pytest -q tests/test_creation_execution.py -k 'background or adopted_input_and_original_job or execution_projection_failure'
```

**执行来源、已提交修改与目标续跑的扩展回归** `130 passed, 17 failed`

```bash
cd apps/api && .venv/bin/python -m pytest -q tests/test_assistant_execution_input_source.py tests/test_assistant_edit_execution_continuation.py tests/test_assistant_goal_api.py
```

**干净基线对照** `1239 passed, 44 failed`

已核对 `/tmp/pilchard-baseline` 为同一 HEAD 的干净独立工作树，使用相同解释器。仅以相同 pytest 节点和异常作归属，不用套件总数推断。基线使用自己的旧测试，包含已退役的断言，不能与当前数量直接相减。

```bash
PYTHON="$PWD/apps/api/.venv/bin/python" && cd /tmp/pilchard-baseline/apps/api && "$PYTHON" -m pytest -q tests/test_source_task_goal_continuation.py tests/test_source_task_input_anchor.py tests/test_source_task_render.py tests/test_media_canvas_acceptance.py tests/test_creation_execution.py tests/test_creation_task_script_grounding.py tests/test_script_window_http.py tests/test_production_foundation.py tests/test_assistant_script.py tests/test_reply_script_transfer.py tests/test_assistant_goal_source_delivery.py tests/test_assistant_pi.py tests/test_creation_task_knowledge_adoption.py tests/test_narration_voice_selection_receipts.py tests/test_task_narration_routes_metadata.py tests/test_assistant_direct_edits.py tests/test_assistant_fine_edit_api.py tests/test_assistant_edit_chain.py tests/test_first_source_subtitle.py tests/test_timeline_bindings.py tests/test_task_assistant_timeline_snapshot.py tests/test_assistant_trace.py tests/test_creation_intent_use_case.py tests/test_home_creation_continuation.py tests/test_creation_script_goal_authority.py tests/test_workspace_assistant_turn_routes_metadata.py tests/test_assistant_execution_input_source.py tests/test_assistant_edit_execution_continuation.py tests/test_assistant_goal_api.py
```

**工程检查**

```bash
cd apps/api && uvx "ruff==0.15.7" check .
cd apps/api && node --test tests/test_installed_pi_sdk_resolver.mjs tests/test_assistant_sdk.mjs agent_runtime/tests/*.test.mjs
corepack pnpm test:web-contract && node --test scripts/yaohe.test.mjs
corepack pnpm run check:docs
```

- Ruff 0.15.7 全目录 0 报错。Node SDK 桥 123 passed, 0 failed。Web 契约通过，CLI 84 passed, 0 failed。文档检查通过。
- `git diff HEAD -- apps/api/tests/test_home_source_task_result.py apps/api/tests/test_source_task_api.py apps/api/tests/test_script_generation_agent_scope.py apps/web` 无差异。未暂存、提交、推送或修改 `untitled.excalidraw`。

#### 逐项核对与失败归属

按文件路径和完整参数化节点核对。主要分组最近一次运行及基线的日志在本机临时目录 `/tmp/pilchard-r1a.TWaQKc`，路径不作为长期归档。以下列出每个失败节点，重复出现在不同组的节点只列一次。

**当前与基线同时失败**

阶段 A 的 6 项及联动 35 项在干净基线均复现。相同失败只证明基线已有对应现象，不对未到达的业务步骤判通过。联动复跑里 `test_assistant_goal_source_delivery.py` 的 3 项也在夹具导入者复核中重现。

| pytest 节点 | 当前现象及与基线差异 |
| --- | --- |
| `tests/test_assistant_direct_edits.py::test_stale_canvas_save_records_definitive_refusal_for_original_request[before_commit]` | 断言提交连接为空，实际仍有 SQLite 连接 |
| `tests/test_assistant_direct_edits.py::test_common_exact_rechecks_guard_in_real_commit[ChangeCanvas]` | SQLite database is locked |
| `tests/test_assistant_direct_edits.py::test_common_exact_rechecks_guard_in_real_commit[ChangeCrop]` | SQLite database is locked |
| `tests/test_first_source_subtitle.py::test_first_cue_http_concurrent_save_replay_undo_redo_and_add_again[True]` | 并发保存 BrokenBarrierError |
| `tests/test_first_source_subtitle.py::test_first_cue_http_concurrent_save_replay_undo_redo_and_add_again[False]` | 并发保存 database is locked，基线主跑为 BrokenBarrierError，见下方单独对照 |
| `tests/test_creation_script_goal_authority.py::test_real_main_script_consumers_send_original_user_goal_to_model[scripts/generate]` | 生成状态 failed，预期 draft_ready |
| `tests/test_source_task_render.py::test_source_video_renders_requested_sound_without_script_or_narration[evidence-True]` | 成片后 reconcile() 返回 0，预期 1 |
| `tests/test_source_task_render.py::test_source_video_renders_requested_sound_without_script_or_narration[evidence_both-True]` | 成片后 reconcile() 返回 0，预期 1 |
| `tests/test_creation_execution.py::test_named_section_restore_keeps_later_user_edit_and_replays_original_request` | 恢复后 section_2 的 adopted 为 False |
| `tests/test_creation_task_script_grounding.py::test_library_save_original_request_is_atomic_and_does_not_create_a_second_version` | SQLite IntegrityError，synthetic receipt failure |
| `tests/test_script_window_http.py::test_legacy_confirmation_rechecks_current_input_before_adoption` | 生成状态 failed，预期 draft_ready |
| `tests/test_production_foundation.py::test_creation_task_script_generation_confirmation_and_restart_persistence` | 服务状态可用，预期失败 |
| `tests/test_production_foundation.py::test_execution_records_borrow_pending_job_and_rollback_artifact_event_tail` | SQLite IntegrityError，execution event tail refusal |
| `tests/test_assistant_script.py::test_review_task_allows_real_history_objects_and_rejects_foreign_refs` | 409 为 llm_connection_unavailable，预期引用变化 |
| `tests/test_assistant_script.py::test_script_draft_stays_unconfirmed_and_assistant_history_is_persisted` | 对话返回 409，预期 200 |
| `tests/test_reply_script_transfer.py::test_plan_confirmation_from_reply_is_atomic_idempotent_and_bound` | SQLite IntegrityError，plan confirmation event |
| `tests/test_assistant_goal_source_delivery.py::test_source_delivery_does_not_commit_after_a_same_turn_append_is_accepted[False-goal_case0]` | AssistantInputTurnEnded |
| `tests/test_assistant_goal_source_delivery.py::test_source_delivery_does_not_commit_after_a_same_turn_append_is_accepted[True-goal_case0]` | AssistantInputTurnEnded |
| `tests/test_assistant_goal_source_delivery.py::test_save_only_waits_for_append_then_reuses_original_event_after_withdrawal[goal_case0]` | AssistantInputTurnEnded |
| `tests/test_assistant_pi.py::test_acknowledged_stop_preserves_partial_markdown_when_stream_io_raises_oserror` | 等待启动信号超时 |
| `tests/test_assistant_pi.py::test_real_launch_oserror_without_stop_keeps_runtime_missing_classification` | model_budget_blocked，预期 runtime_missing |
| `tests/test_assistant_pi.py::test_pi_stream_projects_only_text_and_safe_business_tool_status` | 读取任务的工具标签不符 |
| `tests/test_assistant_pi.py::test_script_save_summary_does_not_invent_zero_sections_from_identity_only_result` | 采用文案摘要不符 |
| `tests/test_assistant_pi.py::test_background_goal_turn_persists_the_same_finite_compaction_diagnostic` | 诊断列表取值 IndexError |
| `tests/test_assistant_pi.py::test_observation_job_is_an_actual_receipt_and_never_a_completed_visual_judgment` | 成片检查安排提示不符 |
| `tests/test_assistant_pi.py::test_output_observation_terminal_failure_never_claims_newly_arranged[stale-\u5df2\u5931\u6548]` | 过期提示不符 |
| `tests/test_assistant_pi.py::test_task_stage_is_context_and_shared_tools_keep_session_scope` | AssistantUnavailable，额度不足或费用无法核实 |
| `tests/test_assistant_pi.py::test_turn_passes_verified_member_token_to_the_tool_runtime` | AssistantUnavailable，额度不足或费用无法核实 |
| `tests/test_assistant_pi.py::test_trusted_callers_do_not_share_the_pi_session` | AssistantUnavailable，额度不足或费用无法核实 |
| `tests/test_assistant_pi.py::test_pi_turn_uses_isolated_disk_and_keeps_secret_out_of_arguments` | AssistantUnavailable，额度不足或费用无法核实 |
| `tests/test_assistant_pi.py::test_continuation_input_preserves_authorization_without_replaying_its_first_step` | AssistantUnavailable，额度不足或费用无法核实 |
| `tests/test_assistant_pi.py::test_saved_creation_data_occurs_only_in_current_message` | AssistantUnavailable，额度不足或费用无法核实 |
| `tests/test_assistant_pi.py::test_current_output_continuation_keeps_verified_receipts_in_one_model_message` | AssistantUnavailable，额度不足或费用无法核实 |
| `tests/test_assistant_pi.py::test_pi_reasoning_split_does_not_change_other_models[deepseek-deepseek-chat]` | 费用阻断，推理分流断言不符 |
| `tests/test_assistant_pi.py::test_pi_reasoning_split_does_not_change_other_models[custom-MiniMax-M3]` | 费用阻断，推理分流断言不符 |
| `tests/test_assistant_pi.py::test_pi_reasoning_split_does_not_change_other_models[minimax-custom-model]` | 费用阻断，推理分流断言不符 |
| `tests/test_assistant_pi.py::test_pi_turn_requires_external_text_model` | 费用阻断，外部模型异常断言不符 |
| `tests/test_assistant_pi.py::test_new_plan_conversations_do_not_share_pi_session` | AssistantUnavailable，额度不足或费用无法核实 |
| `tests/test_creation_task_knowledge_adoption.py::test_new_script_consumes_new_fixed_inputs_and_old_draft_cannot_be_adopted` | 生成状态 failed，预期 draft_ready |
| `tests/test_creation_task_knowledge_adoption.py::test_failed_event_insert_rolls_back_both_plan_and_task` | SQLite IntegrityError，adoption-event-failure |
| `tests/test_narration_voice_selection_receipts.py::test_failure_to_record_receipt_rolls_back_both_task_and_plan` | SQLite IntegrityError，receipt failure |

**前轮新增的 17 项执行回归（本次均已通过）**

前轮有 14 项在回溯或日志中出现授权缺失的 409，另 3 项流式场景在读取结果时缺少 `response`。下表列出修复前的逐项现象，原断言全部保留。

| pytest 节点 | 修复前现象，基线通过 |
| --- | --- |
| `tests/test_assistant_edit_execution_continuation.py::test_execution_accepts_only_this_inputs_committed_successor[own]` | 缺当前委托，恢复执行返回 409 |
| `tests/test_assistant_goal_api.py::test_normal_endpoint_preview_adoption_resumes_original_instruction_once[False-DeleteClip]` | 等待接续超时，见单独复跑 |
| `tests/test_assistant_goal_api.py::test_normal_execution_locator_terminal_event_is_consumed_once_and_fences_versions[False-False]` | 缺当前委托，预期 200，实得 409 |
| `tests/test_assistant_goal_api.py::test_normal_execution_locator_terminal_event_is_consumed_once_and_fences_versions[True-False]` | 缺当前委托，预期 200，实得 409 |
| `tests/test_assistant_goal_api.py::test_normal_execution_locator_terminal_event_is_consumed_once_and_fences_versions[False-True]` | 缺当前委托，预期 200，实得 409 |
| `tests/test_assistant_goal_api.py::test_actual_start_is_persisted_before_model_failure_then_original_job_continues[False-None]` | 启动 409，预期 202 |
| `tests/test_assistant_goal_api.py::test_actual_start_is_persisted_before_model_failure_then_original_job_continues[True-None]` | 流式结果缺 response |
| `tests/test_assistant_goal_api.py::test_actual_start_is_persisted_before_model_failure_then_original_job_continues[False-tool_failed]` | 启动 409，预期 202 |
| `tests/test_assistant_goal_api.py::test_actual_start_is_persisted_before_model_failure_then_original_job_continues[True-tool_failed]` | 流式结果缺 response |
| `tests/test_assistant_goal_api.py::test_actual_start_is_persisted_before_model_failure_then_original_job_continues[True-model_budget_blocked]` | 流式结果缺 response |
| `tests/test_assistant_goal_api.py::test_actual_execution_read_registers_goal_only_for_own_submitted_job[True]` | 启动 409，预期 202 |
| `tests/test_assistant_goal_api.py::test_consumed_input_observes_existing_job_then_resumes_without_starting_again` | 启动 409，预期 202 |
| `tests/test_assistant_goal_api.py::test_execution_projection_rechecks_persisted_authority_and_keeps_stale_history[valid-metadata-no-voice]` | 绑定执行时 409 |
| `tests/test_assistant_goal_api.py::test_execution_projection_rechecks_persisted_authority_and_keeps_stale_history[revoked-metadata-no-voice]` | 绑定执行时 409 |
| `tests/test_assistant_goal_api.py::test_execution_binding_preserves_source_actor_and_receipt_error_order` | 授权检查返回 409，未进入预期的身份拒绝 403 |
| `tests/test_assistant_goal_api.py::test_execution_binding_repairs_conversation_after_original_locator_commit[metadata-no-voice]` | 绑定执行时 409 |
| `tests/test_assistant_goal_api.py::test_execution_binding_plain_receipt_preserves_committed_successor_and_bounds` | 绑定执行时 409 |

**调试时的定点命令**

以下按实际执行顺序记录。前两次采用正例均为本轮新增测试夹具问题，已修复，最终以 98 项复跑为准。

```bash
cd apps/api && .venv/bin/python -m pytest -q tests/test_source_task_binding.py tests/test_narration_voice_selection_http.py
cd apps/api && .venv/bin/python -m pytest -q tests/test_creation_request_api.py -k task_input_can_save
cd apps/api && .venv/bin/python -m pytest -q tests/test_script_current_instruction.py tests/test_creation_request_api.py -k "task_input_can_save or append_cannot_inherit"
cd apps/api && .venv/bin/python -m pytest -q tests/test_script_current_instruction.py -k verified_business_event
```

1. 原片与选声 26 passed, 0 failed。
2. 采用 8 passed, 2 failed, 30 deselected。新增 `tests/test_creation_request_api.py::test_task_input_can_save_draft_but_only_current_delegation_can_adopt[False-adoption]` 和 `[True-adoption]` 在回执投影时触发禁止的模型目录子进程。沿用同文件的隔离配置，保留禁止调用断言。
3. 追加与采用 9 passed, 2 failed, 43 deselected。同两个正例的生成记录缺完整服务快照，响应校验失败。补齐夹具的快照字段，授权和原稿均通过真实仓储写入。
4. 后台事件 1 passed, 0 failed, 14 deselected。

**补充定位**

```bash
cd apps/api && .venv/bin/python -m pytest -q tests/test_assistant_goal_api.py -k normal_endpoint_preview_adoption_resumes_original_instruction_once
cd apps/api && .venv/bin/python -m pytest -q tests/test_first_source_subtitle.py
PYTHON="$PWD/apps/api/.venv/bin/python" && cd /tmp/pilchard-baseline/apps/api && "$PYTHON" -m pytest -q tests/test_first_source_subtitle.py
```

- 预览接续子集 2 passed, 1 failed, 67 deselected。上表 `[False-DeleteClip]` 节点重现等待超时，捕获日志为执行绑定 409。
- 首条字幕单文件当前 1 passed, 4 failed，基线 2 passed, 4 failed。上表并发 `[True]`、`[False]` 两端日志均同时含数据库锁和 BrokenBarrierError，单跑时当前抛锁异常，基线抛屏障异常。另两项仅在单文件复跑时两侧均失败，主跑通过。

| 单文件复跑节点 | 两侧均复现 |
| --- | --- |
| `tests/test_first_source_subtitle.py::test_silent_subtitle_timing_preserves_prior_text_and_undoes_only_original_timing` | RuntimeError，No response returned |
| `tests/test_first_source_subtitle.py::test_move_caption_preserves_unspecified_style_and_describes_position` | RuntimeError，No response returned |

**仅干净基线主跑失败**

| pytest 节点 | 对照情况 |
| --- | --- |
| `tests/test_source_task_render.py::test_source_video_renders_requested_sound_without_script_or_narration[full_silent-False]` | 基线进程组线程数 17 超过上限 16，当前主跑通过 |
| `tests/test_assistant_direct_edits.py::test_real_sdk_subtitle_rounds_canvas_replay_restore_and_undo[legacy-home-local]` | 旧字幕旁路测试，当前已退役，不计为通过 |
| `tests/test_assistant_direct_edits.py::test_real_sdk_subtitle_rounds_canvas_replay_restore_and_undo[explicit-task-local]` | 旧字幕旁路测试，当前已退役，不计为通过 |

**Tab 2 最终复审记录（2026-12-26）**　方案 A 选项 1 通过只读复审。送审版本的本地实跑记录为执行及接续 117/117、保护接口 32/32、定点授权 105/105、来源与目标 37/37、SDK 桥 123/123、CLI 84/84，Ruff、Web 契约与文档检查通过。复审结论不扩大上述证据范围。

**复审后补记**　[PR #525 首轮](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/actions/runs/51903784879) 以 #524 的 Linux 报告和运行 `51734222337` 的 macOS 报告为对照，新增 13 项。按授权在 `task_business.py` 延后读取采用身份，保留取消工具入口授权、原作业绑定与选声回执核验，在 `script_draft_use_case.py` 认领或回放确认前检查委托。原 12 文件合跑 291 通过，新增节点中 11 项本地通过。手机模拟助手未登记本轮委托的两个参数化用例仍为 409，按主理人决定保留待处理，不改夹具、不放宽权限。扩展复跑另命中前述 41 项中的选声回执 `receipt failure`，与 #524 相同。以上补丁不计入此前 Tab 2 PASS。

### 备注（待合入归档时写入 lessons-inbox.md）

- 后台取消异步撤权回调未验证。已有取消用例检查拒绝和作业状态，不能据此推断最终撤权回调已触达。
- Tab 2 候选 1：授权覆盖回归——拆除 NLU 旁路时曾误删「类型化授权状态」校验，须核对精确来源输入已落盘的结构化理解与制作委托，严禁退回中文正则。
- Tab 2 候选 2：`apps/api/app/assistant_goal_continuation.py:315-320` 的 `resume_creation_request.validate_instruction` 停止/继续正则仍为活路径（resume 流程），已划出至 004-r1b 残留清单。
- Tab 2 候选 3：施工单证据栏口径失实——6 级证据链须按真实异常类型与真实测试文件数如实填写，不得写满「已清净」或把已删除文件算入运行数。

- 首页原片流程尚无独立无 `task_id` 的 `input-understanding` 路由与工具，当前仅对已落盘讨论记录阻断，后续如要首页也强制落盘再单立接口迭代。
