---
spec_id: 010-a2c-source-task-render-output-refs
baseline_ref: origin/main
executor_engine: codex
qa_engine: claude
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - apps/api/app/creation_execution.py
  - apps/api/tests/test_source_task_render.py
  - docs/specs/active/010-a2c-source-task-render-output-refs.md
forbidden_files:
  - apps/api/app/conversation_repository.py
  - apps/api/app/assistant_goal_continuation.py
  - apps/api/app/assistant/
  - apps/web/
  - apps/desktop/
  - apps/mobile/
  - AGENTS.md
  - GEMINI.md
  - docs/archive/
verify_commands:
  - uv run --directory apps/api --locked python -m pytest -q tests/test_source_task_render.py tests/test_source_task_goal_continuation.py
  - uv --directory apps/api tool run ruff==0.15.7 check .
  - corepack pnpm run check:docs
---

# 施工单 010（A2c）— 修复标准全片渲染提交检查点漏写 `job_runs.output_refs_json`（冲刺 `CI/Backend native macOS` 首个全绿）

> 本单修复 GitHub Actions `CI/Backend native macOS` 最后 2 项失败（`tests/test_source_task_render.py::test_source_video_renders_requested_sound_without_script_or_narration[evidence-True]` 与 `[evidence_both-True]`），推动苹果端检查首次实现 **0 failed 全绿**。定向校验命令均零历史噪音，无需 `baseline_known_failures_file`。

## 目标

- 要达成的用户/工程结果：
  1. **修复生产根因（`apps/api/app/creation_execution.py:2809-2878`）**：
     - 在 `CreationJobUnitExecutor._checkpoint()` 中，当 `status == "succeeded" and stage == "render"` 时，同一事务内已读取并校验 `version_row["snapshot_json"]` 的 `output_refs`；
     - 现行代码在 `:2864` 仅当调用方显式传入 `final_output_refs` 时才调用 `finish_job_run(..., output_refs=final_output_refs, connection=conn)` 落盘 `job_runs.output_refs_json`。分段合片路径（`:3934-3940`）传入了该参数，而标准全片 CPU 渲染路径（`:4169-4170`，含 `published_retry`）漏传，导致外层 `creation_task_execution` 作业的 `job_runs.output_refs_json` 永久保持 `'[]'`；
     - **唯一推荐修法**：在 `_checkpoint()` 的 `status == "succeeded" and stage == "render"` 校验块中，提取当前已校验的 `snapshot_output_refs = json.loads(version_row["snapshot_json"]).get("output_refs", [])`；若调用方显式传入 `final_output_refs` 则校验其与 `snapshot_output_refs` 一致（不一致抛 `ValueError`），否则默认取 `snapshot_output_refs`，确保**所有** `stage="render", status="succeeded"` 入口（含标准全片渲染、`published_retry` 与分段合片）均通过 `finish_job_run(..., output_refs=resolved_output_refs, connection=conn)` 原子落盘 `job_runs.output_refs_json`。非 `render` 阶段（如 `:3398` `montage_plan`）行为保持不变。
  2. **严禁放宽消费端护栏**：严禁修改 `apps/api/app/conversation_repository.py`（`_source_delivery_settlement` 对 `job_runs.output_refs_json`、`timeline_versions.snapshot_json.output_refs` 与 `artifact_records` 的三方一致校验必须原样保留）。
  3. **补齐双向回归断言（`apps/api/tests/test_source_task_render.py`）**：
     - 原 13 项用例（含 `[evidence-True]` 与 `[evidence_both-True]`）全部通过，并在原用例中补充断言确认 `finished.output_refs` 包含当前成片 `logical_ref`；
     - 新增 1 条反向（拦得住）回归测试：构造已生成成片版本但外层 `job_runs.output_refs_json` 为空（`'[]'`）或不含该成片 `logical_ref` 的异常记录，验证 `_source_delivery_settlement` 仍严格拒绝并停在 `waiting_unknown / read_original_request_result`（`service.reconcile() == 0`），证明本单只修生产落盘而不弱化消费端守卫。
- 基线分支与提交：立项快照 `main` @ `722f6752`（docs: 归档 009-T2（PR #529）并沉淀宿主机门禁证据同步教训）；工作树实跑与门禁基线以 Frontmatter 的 `baseline_ref: origin/main` 解析结果为准。
- Worktree / 执行方式：`agy` + Orca 原生编排（主控自动拉子 Worktree + Tab 1 `codex` 施工 + 主控在宿主机统一执行硬门禁并同步证据口径 + Tab 2 `claude` 硬只读审查 + 连续 2 轮 `BLOCK` 主控介入仲裁，人工审批闸口后合并）。纯后端执行与测试修复，无需视觉走查。

## 关联 Issue

- 经验账本 `docs/lessons-inbox.md`（2026-12-25 / 主干 CI 历史欠账）：`Backend native macOS` 剩余最后 2 处失败（PR #527 / `007-A2a` 已从 `5 → 2`）。

## 拆单前只读摸底结论

- 2026-12-27 在 `main` 只读排查与实测结果：
  1. `uv run --directory apps/api --locked python -m pytest -q tests/test_source_task_render.py -k "evidence" --tb=short` → **8.21s** 稳定复现全部 2 项失败（`[evidence-True]` / `[evidence_both-True]`，均卡在 `test_source_task_render.py:338` `service.reconcile() == 1` 返回 `0`）；
  2. `uv run --directory apps/api --locked python -m pytest -q tests/test_source_task_goal_continuation.py` → **43 passed in 7.07s**，零历史噪音，可作为相邻回归保护；
  3. 动态追踪 `GoalContinuationService._reconcile` → `ConversationRepository.claim_goal_event` → `_source_delivery_settlement` 确认：
     - `matches: True`、`input_digest eq: True`、`version.parent == event.base`、`timeline_versions.snapshot_json.output_refs` 与 `artifact_records` 均已落盘；
     - 唯一不匹配项为外层 `job_runs.output_refs_json == '[]'`，触发 `SELECT 1 ... AND a.logical_ref IN (SELECT value FROM json_each(?))` 为空，按规矩进入 `waiting_unknown / read_original_request_result`；
  4. 核查 `apps/api/app/creation_execution.py` 全部 `_checkpoint(` 调用点确认：`:3934-3940`（分段合片）已传 `final_output_refs`，`:4169-4170`（标准全片渲染，含 `published_retry`）是唯一漏传 `final_output_refs` 的 `stage="render", status="succeeded"` 入口。

## 允许修改的文件目录

- `apps/api/app/creation_execution.py`（仅 `CreationJobUnitExecutor._checkpoint()` 中 `status == "succeeded" and stage == "render"` 的 `output_refs` 校验与落盘逻辑）
- `apps/api/tests/test_source_task_render.py`（在原用例补 `finished.output_refs` 断言，并新增 1 条外层 `output_refs` 为空/缺失时的消费端拒绝回归测试）
- `docs/specs/active/010-a2c-source-task-render-output-refs.md`（完工后回填验收勾选与证据栏）

## 明确不做什么

- 严禁修改 `apps/api/app/conversation_repository.py`、`apps/api/app/assistant_goal_continuation.py`、`apps/api/app/assistant/`（禁止削弱 `_source_delivery_settlement` 三方一致校验）。
- 严禁修改 `apps/web/`、`apps/desktop/`、`apps/mobile/`、`AGENTS.md`、`GEMINI.md` 或任何其他测试文件。
- 不顺手处理 `Backend (1/4..4/4)` 中的其他历史失败。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 验收勾选清单

- [ ] `uv run --directory apps/api --locked python -m pytest -q tests/test_source_task_render.py tests/test_source_task_goal_continuation.py` 全绿（0 failed，含原 13 项 + 新增反向拒绝用例 + 43 项相邻回归）
- [ ] `uv --directory apps/api tool run ruff==0.15.7 check .` 输出 `All checks passed!`
- [ ] `corepack pnpm run check:docs` 通过
- [ ] `git diff --name-only origin/main -- apps/api/app/conversation_repository.py apps/api/app/assistant_goal_continuation.py apps/api/app/assistant/ apps/web/ AGENTS.md` 输出为空
- [ ] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。本单后续由主控在宿主机统一执行硬门禁并同步更新验收勾选与证据口径（同时客观保留施工方沙箱受限记录）。

- [ ] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：
- [ ] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：

### 验证命令与结果

```text
命令：
  1. uv run --directory apps/api --locked python -m pytest -q tests/test_source_task_render.py tests/test_source_task_goal_continuation.py
  2. uv --directory apps/api tool run ruff==0.15.7 check .
  3. corepack pnpm run check:docs
结果：（施工后填写，由主控同步宿主机硬门禁实测结果）
```
