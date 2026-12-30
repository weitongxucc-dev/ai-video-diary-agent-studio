---
spec_id: 017-a2j-atomic-edits-late-input-and-contract-tests
baseline_ref: origin/main
executor_engine: claude
qa_engine: codex
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - apps/api/tests/test_clip_edit_use_cases.py
  - apps/api/tests/test_assistant_direct_edits.py
  - apps/api/tests/test_first_source_subtitle.py
  - apps/api/tests/test_assistant_goal_source_delivery.py
  - apps/api/tests/test_assistant_goal_continuation.py
  - apps/api/tests/test_companion_commands_http.py
  - apps/api/tests/test_assistant_turn_receipt_failure.py
  - apps/api/tests/test_creation_resource_contract.py
  - docs/specs/active/017-a2j-atomic-edits-late-input-and-contract-tests.md
forbidden_files:
  - apps/api/app/
  - apps/api/agent_tools/
  - apps/api/agent_runtime/
  - apps/web/
  - apps/desktop/
  - apps/mobile/
  - AGENTS.md
  - GEMINI.md
  - docs/archive/
verify_commands:
  - uv run --directory apps/api --locked python -m pytest -q tests/test_clip_edit_use_cases.py tests/test_assistant_direct_edits.py tests/test_first_source_subtitle.py tests/test_assistant_goal_source_delivery.py tests/test_assistant_goal_continuation.py tests/test_companion_commands_http.py tests/test_assistant_turn_receipt_failure.py tests/test_creation_resource_contract.py
  - uv --directory apps/api tool run ruff==0.15.7 check .
  - corepack pnpm run check:docs
---

# 施工单 017（A2j）— 对齐 21 条原子事务、迟到输入、委托登记与契约断言测试（后端红叉 `35 → 14`）

> **状态：已合入并归档（PR #537，合并提交 `d5f1613f`）** — 分支 `weitongxucc-dev/017-a2j-atomic-tests`，代码提交 `2e16f765`。Tab 1 `claude` 施工（零生产代码改动、零削弱断言）→ 第 1 轮 Tab 2 `codex` 只读 QA 裁决 `BLOCK`（检出 `test_companion_commands_http.py:470` 待处理 `accepted` 输入掩盖 `conversation_repository.py:206` 旧 `last_turn_id` 校验）→ Tab 1 撤回待处理输入恢复真实空闲并解耦断言 → 第 2 轮主控宿主机 3 项硬门禁全绿（`verify1` `262 passed in 52.81s` / `elapsed=57.31s`、`ruff` `0.14s`、`check:docs` `0.36s`）→ 第 2 轮 Tab 2 `codex` 只读审查 `PASS WITH NOTES`（0 阻断项，本归档已收口第 117、144 行复跑与复审状态）；云端 Run `52675168316` 一次直通 **7/9 项全绿**（含 `CI/Frontend` 8m47s、`CI/Backend native macOS` 6m4s `0/369`、`CI/Backend (1/4)` 10m39s `0/416`、`CI/Backend (2/4)` 12m30s `0/719`），后端 5 分片完整 JUnit 差分（对比 PR #536 Run `52510822201`）：`Backend (3/4)` `18/3020 → 8/3020`（`-10 / +0`）、`Backend (4/4)` `17/3134 → 6/3134`（`-11 / +0`），总计 **`35/7658 → 14/7658`**（净降 `-21`，新增失败 `0`）。

> 本单是冲刺 `9/9` 全绿的**第 3 波**，**零生产代码改动、零削弱任何安全/授权/脱敏/幂等/CAS/并发断言**，覆盖 8 个测试文件中的 **21 条**失败（`Backend (3/4)` 10 条、`Backend (4/4)` 11 条）。全部 21 项均源于已合入生产契约演进（`54ca9355` 原子写事务与已结束轮次拒收追加输入、`004-r1a` PR #525 强 fail-closed 当前回合委托、`trace.py:145-149` 缺模型尝试证据标记、`host_resource_probes.py:132-133` 无方向画幅边界）后旧测试夹具或预期未同步对齐。后端总失败数已从 `35/7658` 降至 **`14/7658`**（`Backend (3/4)` `18 → 8`，`Backend (4/4)` `17 → 6`），三大已绿分片保持 `0 failed`。

## 目标

- 要达成的用户/工程结果（8 个测试文件 / 21 条失败的精确纯测试对齐）：
  1. **`apps/api/tests/test_clip_edit_use_cases.py`（6 项，`Backend (4/4)`）**：
     - `test_direct_change_rechecks_displaced_or_transition_source_in_original_scope`（第 184-205 行）：`54ca9355` 起 `confirm_direct` 全程运行在 `BEGIN IMMEDIATE` 原子写事务内（`kwargs["connection"]` 非 `None`），旧夹具 `if kwargs.get('connection') is not None: return commit(...)` 直接跳过了素材篡改逻辑导致返回 `200`。
     - 参照 `apps/api/tests/test_edit_change_sets.py:177-196`（`54ca9355` 自身同步方式）：改为取 `connection = kwargs["connection"]`、`assert connection.in_transaction`，文件变更分支保持追加写入 `neighbor.mp4`，元数据变更分支改用 `repo._material_assets.save_asset(..., connection=connection)`（或同事务写入），完整保留 `403`/`409`、版本不变与零 intent/proposal/operation 断言。
  2. **`apps/api/tests/test_assistant_direct_edits.py`（3 项，`Backend (4/4)`）**：
     - `test_common_exact_rechecks_guard_in_real_commit[ChangeCanvas / ChangeCrop]`（2 项，第 427-432 行）：`revoke_before_commit` 在持写锁的 `persist_*` 钩子内另开连接写 `task_authorization` 触发 `sqlite3.OperationalError: database is locked`。改为复用 `values["connection"]`（`save_task_authorization(..., connection=values["connection"])`），完整保留 `guard` 中 `assert conn.in_transaction`、`403` 与零修改断言。
     - `test_stale_canvas_save_records_definitive_refusal_for_original_request[before_commit]`（1 项，第 344-354 行）：`54ca9355` 起 `confirm` 在原子事务内调用（`connection` 非 `None`），旧断言 `assert kwargs['connection'] is None` 失败。改为在不死锁 SQLite 的前提下于进入 `confirm` 时推进版本（或在同一事务/独立非锁冲突时机触发真实 CAS 冲突，确保仍验证 `409`、`detail["error"] == "canvas_version_changed"`、`detail["submission_effect"] == "not_submitted"` 及原请求确定性拒绝回执，不得跳过或放宽 `before_commit` 场景）。
  3. **`apps/api/tests/test_first_source_subtitle.py`（2 项，`Backend (3/4)`）**：
     - `test_first_cue_http_concurrent_save_replay_undo_redo_and_add_again[False / True]`（第 71-80 行）：`54ca9355` 将 `persist_montage_edit` 移入 `BEGIN IMMEDIATE` 写锁内，两线程在锁内互等 `Barrier(2, timeout=10)` 必然触发 `threading.BrokenBarrierError`。
     - 将 `adoption_ready.wait()` 移至进入 SQLite `BEGIN IMMEDIATE` 写锁之前（例如包装 `ExactPreviewUseCase._apply_in_transaction` / 入口校验前或 `apply` 入口，保证两个 HTTP 请求真正并发竞争），完整保留 `200`/`409` `first_subtitle_rejected`、`not_submitted`、原请求回执、重放、撤销/重做及再次添加全部断言。
  4. **`apps/api/tests/test_assistant_goal_source_delivery.py`（3 项，`Backend (3/4)`）**：
     - `test_save_only_waits_for_append_then_reuses_original_event_after_withdrawal`（1 项）与 `test_source_delivery_does_not_commit_after_a_same_turn_append_is_accepted[False / True]`（2 项）：`54ca9355` 在 `apps/api/app/assistant/inputs.py:223` 禁止向已结束（`status != "running"`）的轮次追加输入（抛出 `AssistantInputTurnEnded`）。
     - 参照 `apps/api/tests/test_assistant_inputs.py:136-146`，在目标轮次处于 `running` 期间完成 `enqueue_input`（再视用例需要收尾原轮次状态），**严禁修改或放宽 `inputs.py:223`**，完整保留等待追加输入、撤回后复用原事件与提交前不误发断言。
  5. **`apps/api/tests/test_assistant_goal_continuation.py`（1 项，`Backend (3/4)`）**：
     - `test_slow_pending_input_does_not_block_other_goal_receipt_reconciliation`（第 1166 行）：同上 `inputs.py:223`，改为在 `turn` 仍为 `running` 时执行 `enqueue_input`（再推进原用例其余状态），完整保留慢输入不阻塞其他目标回执对账的全部断言。
  6. **`apps/api/tests/test_companion_commands_http.py`（3 项，`Backend (3/4)`）**：
     - `test_fresh_home_requires_the_same_idle_history_and_member`（1 项，第 429 行）：同上 `inputs.py:223`；`latest` 已完成时 `enqueue_input` 直接抛 `AssistantInputTurnEnded`，改为在真实 `running` 轮次（或先用 `pytest.raises(AssistantInputTurnEnded)` 验证已结束拒绝并在有效场景保持 `accepted` 阻塞断言）验证草稿保留与新首页切换被 `409` 拦截，零削弱保护断言。
     - `test_phone_instruction_uses_the_existing_host_job_admission_and_desktop_readback[False / True]`（2 项，第 819 行）：`004-r1a`（PR #525）强 fail-closed 要求当前回合具备有效制作委托才允许 `POST /execution/start`。在 `controlled_pi` 内调用真实 `record_input_understanding` / `input-understanding` 入口落盘当前回合 `goal_delegation` 后再调 `POST /execution/start`，**严禁直写 SQL 绕过或放宽权限**，完整保留 `202`、调度、回读与 `lost_receipt` 全部断言。
  7. **`apps/api/tests/test_assistant_turn_receipt_failure.py`（2 项，`Backend (4/4)`）**：
     - `test_rejected_final_receipt_persists_failed_turn_and_sdk_evidence[edit_request_status / media_job]`：生产 `apps/api/app/assistant/trace.py:145-149` 在回执声明 `provider_usage` / `usage_status='known'` 但缺少 `model_attempts` 时，刻意追加 `{'type': '_model_attempt_evidence_missing'}` 标记（供 `model_budget.py:141` 拦截隐性漏账）。
     - 核对断言：保留 `saved['status'] == 'failed'`、`reason == 'final_receipt_rejected'`、原 `response` 保留、脱敏（无 `foreign`）与 `provider_usage` 断言，对齐 `saved['result']['trace_events']` 包含原始 `turn_start` 事件及 `{'type': '_model_attempt_evidence_missing'}` 标记（不伪造 `model_attempts` 绕过审计）。
  8. **`apps/api/tests/test_creation_resource_contract.py`（1 项，`Backend (3/4)`）**：
     - `test_over_budget_facts_are_reported_as_over_budget_not_as_unknown[height_px-max_height_px]`（第 268 行）：默认夹具 `9:16`（`1080×1920`），仅将 `max_height_px` 设为 `1919` 而保留 `max_width_px = 4096` 时，无方向 `allows_picture_size`（`host_resource_probes.py:132-133`）按 `min/max` 判定仍合法放行（`True`）。
     - 针对 `height_px` / `max_height_px`（或对称边界）同步收紧长边上限（或使用 `1:1` 画幅），确保 `max_height_px` 低于实际画面尺寸时稳定返回 `verdict is False`（不改变其他 7 个参数化场景），完整保留三态判决语义。
- 基线分支与提交：立项快照 `main` @ `d5112da3`（docs: 归档 016-A2i（PR #536）并更新经验账本）；工作树实跑与门禁基线以 Frontmatter 的 `baseline_ref: origin/main` 解析结果为准。
- Worktree / 执行方式：`agy` + Orca 原生编排（轻量纯测试单，按 `AGENTS.md` §10 由 Tab 1 `claude` 施工 + 主控宿主机执行 3 条硬门禁并同步证据口径 + Tab 2 `codex` 只读审查 + 连续 2 轮 `BLOCK` 主控介入仲裁，人工审批闸口后合并）。纯测试调整，无需视觉走查。

## 关联 Issue

- 经验账本 `docs/lessons-inbox.md`（`2026-12-25 / 主干 CI 历史欠账`）：冲刺 `9/9` 全绿第 3 波（`35 → 14`）。
- 后续第 4 波（`018-A2k`，预计 `14 → 0`）：单独核查剩余 14 项离散/疑似生产回归项（`test_assistant_script` 2、`requested_effect: 'draft'` 4、`test_creation_task_knowledge_adoption` `IntegrityError` 1、`test_assistant_host_boundaries` 1、`test_assistant_media_script_consumers` 1、`test_assistant_pi::test_background_goal_turn_persists_the_same_finite_compaction_diagnostic` 1、`test_product_hunt` 1、`test_production_foundation` 1、`test_script_generation_runner` 1、`test_script_library` 1）。

## 拆单前只读摸底结论

- 2026-12-30 基于 PR #536 Run `52510822201` 5 分片 JUnit XML（`35/7658`）与源码核查：
  1. `test_clip_edit_use_cases.py`（6）、`test_assistant_direct_edits.py`（3）、`test_first_source_subtitle.py`（2）均因 `54ca9355` 原子写事务改造，旧夹具仍假定钩子运行在锁外或另开连接写库。
  2. `test_assistant_goal_source_delivery.py`（3）、`test_assistant_goal_continuation.py`（1）、`test_companion_commands_http.py:429`（1）均因 `54ca9355`（`inputs.py:223`）拦截向已结束轮次追加输入。
  3. `test_companion_commands_http.py:819`（2）因 `004-r1a`（PR #525）强 fail-closed 要求当前回合制作委托。
  4. `test_assistant_turn_receipt_failure.py`（2）与 `test_creation_resource_contract.py`（1）分别对应 `trace.py:145-149` 缺尝试证据标记与 `host_resource_probes.py:132-133` 无方向尺寸校验。
  5. 全部 21 项均属纯测试与现行生产契约对齐，零生产代码改动。

## 允许修改的文件目录

- `apps/api/tests/test_clip_edit_use_cases.py`
- `apps/api/tests/test_assistant_direct_edits.py`
- `apps/api/tests/test_first_source_subtitle.py`
- `apps/api/tests/test_assistant_goal_source_delivery.py`
- `apps/api/tests/test_assistant_goal_continuation.py`
- `apps/api/tests/test_companion_commands_http.py`
- `apps/api/tests/test_assistant_turn_receipt_failure.py`
- `apps/api/tests/test_creation_resource_contract.py`
- `docs/specs/active/017-a2j-atomic-edits-late-input-and-contract-tests.md`（完工后回填验收勾选与证据栏）

## 明确不做什么

- 严禁修改 `apps/api/app/`、`apps/api/agent_tools/`、`apps/api/agent_runtime/`、`apps/web/`、`apps/desktop/`、`apps/mobile/`、`AGENTS.md`、`GEMINI.md`、`docs/archive/`。
- 严禁直写 SQL 绕过 `record_input_understanding` / 生产委托入口，严禁放宽 `inputs.py:223` 或伪造 `model_attempts` 绕过审计标记。
- 严禁削弱、跳过或删除任何 CAS、并发、`403`/`409`、零写入、脱敏、回执或三态预算断言。
- 若对齐过程中暴露任何非上述根因的独立失败，立刻停止修改该条断言并如实上报主控。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 验收勾选清单

- [x] 第 1 条 `pytest` 命令（8 个完整测试文件）全绿（`0 failed`）
- [x] `uv --directory apps/api tool run ruff==0.15.7 check .` 输出 `All checks passed!`
- [x] `corepack pnpm run check:docs` 通过
- [x] `git diff --name-only origin/main -- apps/api/app/ apps/api/agent_tools/ apps/api/agent_runtime/ apps/web/ apps/desktop/ apps/mobile/ AGENTS.md GEMINI.md docs/archive/` 输出为空
- [x] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。第 2 轮主控宿主机 3 项硬门禁、Tab 2 只读复审（`PASS WITH NOTES`）与云端 CI 5 分片 JUnit 差分（`35/7658 → 14/7658`，`-21 / +0`）均已完成；PR #537 已合入 `main`（`d5f1613f`）。

- [x] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：21 条失败全部按现行生产契约纯测试对齐（`54ca9355` 原子写事务与 `inputs.py:223` 已结束轮次拒收追加输入、`004-r1a` PR #525 当前回合委托 `current_turn_delegation`、`trace.py:145-149` 缺模型尝试证据标记、`host_resource_probes.py:132-133` 无方向画幅边界）；生产代码零改动，受保护路径 `git diff --name-only origin/main` 为空；仅修改授权 8 个测试文件（另回填本施工单）。
- [x] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据（分轮如实记录）：
  - 第 1 轮施工方自检（2026-12-30 本机）：三条 verify_commands 全部 `exit=0`：① 8 文件完整 pytest `262 passed in 56.32s`（real 60.57s；基线 `21 failed, 241 passed`）；② `ruff==0.15.7 check .` `All checks passed!`（real 0.16s）；③ `check:docs` 通过（real 0.38s）。
  - 第 1 轮主控宿主机 3 项硬门禁实测（2026-12-30）：`verify1` `262 passed in 58.86s` / `elapsed=63.27s`；`ruff` `All checks passed!` / `elapsed=0.22s`；`check:docs` `[check-docs] 检查通过 ✓` / `elapsed=0.36s`；三项均 `exit=0`。
  - 第 2 轮返工施工方本机自检（2026-12-30；仅返工 `test_fresh_home_requires_the_same_idle_history_and_member` 与回填本施工单）：① `tests/test_companion_commands_http.py` `74 passed in 32.95s`（real 37.78s）；② `ruff==0.15.7 check .` `All checks passed!`（real 0.18s）；③ `check:docs` 通过（real 0.38s）；均 `exit=0`。
  - 第 2 轮主控宿主机 3 项硬门禁实测（2026-12-30）：`verify1` `262 passed in 52.81s` / `elapsed=57.31s`；`ruff` `All checks passed!` / `elapsed=0.14s`；`check:docs` `[check-docs] 检查通过 ✓` / `elapsed=0.36s`；三项均 `exit=0`。
  - Tab 2 第 2 轮只读复审（`codex`）：`PASS WITH NOTES`（0 阻断项，确认 `test_companion_commands_http.py:470-480` 解耦后可独立检出 `conversation_repository.py:206` 比较缺失）。
  - 云端 CI Run `52675168316` 一次直通 **7/9 绿灯**，5 分片完整 JUnit 差分 `35/7658 → 14/7658`（`-21 / +0`）。全部 CAS、并发、`403`/`409`、零写入、脱敏、回执与三态预算断言保留。
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据（纯测试对齐，未做桌面/手机真人交互）：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据（仅离线测试对齐，无生产持久化变更）：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据（纯测试对齐，无真实端到端产物）：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：云端 CI 5 分片 JUnit 差分已实证 `35/7658 → 14/7658`（`-21 / +0`）且 PR #537 已合入 `main`（`d5f1613f`）；但本单属纯离线测试对齐，未做真实桌面/手机端到端交互与导出验收，故此项保持未勾选。

### 验证命令与结果

```text
第 1 轮施工方自检（本机 2026-12-30）：

1) uv run --directory apps/api --locked python -m pytest -q tests/test_clip_edit_use_cases.py tests/test_assistant_direct_edits.py tests/test_first_source_subtitle.py tests/test_assistant_goal_source_delivery.py tests/test_assistant_goal_continuation.py tests/test_companion_commands_http.py tests/test_assistant_turn_receipt_failure.py tests/test_creation_resource_contract.py
   exit=0；262 passed in 56.32s；real 60.57s（基线 21 failed, 241 passed）

2) uv --directory apps/api tool run ruff==0.15.7 check .
   exit=0；All checks passed!；real 0.16s

3) corepack pnpm run check:docs
   exit=0；[check-docs] 检查通过 ✓；real 0.38s
   （活动 Markdown 73 个；292 条相对链接全部存在；131 处锚点可解析；归档隔离/README 登记/体积阈值/.env 入库检查均通过）

第 1 轮主控宿主机 3 项硬门禁实测（2026-12-30）：

1) verify1（8 文件完整 pytest）：exit=0；262 passed in 58.86s；elapsed=63.27s
2) ruff==0.15.7 check .：exit=0；All checks passed!；elapsed=0.22s
3) corepack pnpm run check:docs：exit=0；[check-docs] 检查通过 ✓；elapsed=0.36s

第 2 轮返工施工方本机自检（2026-12-30，历史记录）：

1) uv run --directory apps/api --locked python -m pytest -q tests/test_companion_commands_http.py
   exit=0；74 passed in 32.95s；real 37.78s

2) uv --directory apps/api tool run ruff==0.15.7 check .
   exit=0；All checks passed!；real 0.18s

3) corepack pnpm run check:docs
   exit=0；[check-docs] 检查通过 ✓；real 0.38s

第 2 轮主控宿主机 3 项硬门禁实测（2026-12-30，受保护路径与未跟踪文件均空）：

1) verify1（8 文件完整 pytest）：exit=0；262 passed in 52.81s；elapsed=57.31s
2) ruff==0.15.7 check .：exit=0；All checks passed!；elapsed=0.14s
3) corepack pnpm run check:docs：exit=0；[check-docs] 检查通过 ✓；elapsed=0.36s

云端 CI Run 52675168316（PR #537，一次直通 7/9 绿灯，对比 PR #536 基线 35/7658）：
- CI/Frontend: pass (8m47s)
- CI/Backend lint: pass (10s)
- CI/Desktop syntax: pass (6s)
- CI/Docs check: pass (11s)
- CI/Backend native macOS: pass (6m4s, 0/369)
- CI/Backend (1/4): pass (10m39s, 0/416)
- CI/Backend (2/4): pass (12m30s, 0/719)
- CI/Backend (3/4): 18/3020 -> 8/3020 (elim=10, added=0)
- CI/Backend (4/4): 17/3134 -> 6/3134 (elim=11, added=0)
- 合计: 7658 -> 7658 | fails 35 -> 14 (elim=21, added=0)

边界核对：
- 第 1 轮 git status --short：仅 8 个授权测试文件与本施工单
- 第 2 轮累计 git status --short：仍为 8 个授权测试文件与本施工单（本轮增量仅 test_companion_commands_http.py 与本施工单）
- git ls-files --others --exclude-standard：空
- 受保护路径 git diff --name-only origin/main：空
```
