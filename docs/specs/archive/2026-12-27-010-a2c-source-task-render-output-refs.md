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

> **状态：已合入并归档（PR #530，合并提交 `13d276e1`，合并时间 `2026-12-26T18:10:26Z`）** — 分支 `weitongxucc-dev/010-a2c-output-refs`，代码提交 `85f033fc`（主修复）与 `02a831ad`（第 1 轮 CI 自愈防护）。Tab 2 `claude` 首审 `PASS WITH NOTES`（0 阻断返工）、增量复审 `PASS`；云端 Run `51985821705` 中 `CI/Backend native macOS` 首次实现 **0/369 全绿**（`2/368 → 0/369`），`CI/Frontend`（8m27s）一次直通，后端 5 分片合计 `148 → 146`（`-2 / +0` 新增失败）。

> 本单修复 GitHub Actions `CI/Backend native macOS` 最后 2 项失败（`tests/test_source_task_render.py::test_source_video_renders_requested_sound_without_script_or_narration[evidence-True]` 与 `[evidence_both-True]`），推动苹果端检查首次实现 **0 failed 全绿**。定向校验命令均零历史噪音，无需 `baseline_known_failures_file`。

## 目标

- 要达成的用户/工程结果：
  1. **修复生产根因（`apps/api/app/creation_execution.py:2809-2878`）**：
     - 在 `CreationJobUnitExecutor._checkpoint()` 中，当 `status == "succeeded" and stage == "render"` 时，同一事务内已读取并校验 `version_row["snapshot_json"]` 的 `output_refs`；
     - 现行代码在 `:2864` 仅当调用方显式传入 `final_output_refs` 时才调用 `finish_job_run(..., output_refs=final_output_refs, connection=conn)` 落盘 `job_runs.output_refs_json`。分段合片路径（`:3934-3940`）传入了该参数，而标准全片 CPU 渲染路径（`:4169-4170`，含 `published_retry`）漏传，导致外层 `creation_task_execution` 作业的 `job_runs.output_refs_json` 永久保持 `'[]'`；
     - **唯一推荐修法（施工中经主控批准调整为保留真实 `producer_job_id` 的受限更新，见 `msg_283bc252f965`）**：原计划在 `_checkpoint()` 的 `status == "succeeded" and stage == "render"` 中统一调用 `finish_job_run(..., output_refs=resolved_output_refs, connection=conn)`；实际运行发现全片成片与字幕由内层 `creation_task_montage_render` 作业登记，`creation/job_records.py:317` 拒绝以外层 `job_id` 写入。因此改为：分段合片仍沿用 `finish_job_run` 并校验与快照一致；全片与已发布重试在同一事务内通过 `published_render_request`（仅当 `snapshot.get("montage")` 为 `dict` 且 `snapshot.get("transform_run_id")` 为 `str`）绑定原请求、内层作业与转换记录，并用 `registered_job_output_refs(..., inner_job_id)` 核验内层产物后，按 `(workspace_id, id, status='running')` 原子更新外层 `job_runs` 的成功状态、进度与 `output_refs_json`。非 `render` 阶段（如 `:3398` `montage_plan`）行为保持不变。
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

- [x] `uv run --directory apps/api --locked python -m pytest -q tests/test_source_task_render.py tests/test_source_task_goal_continuation.py` 全绿（0 failed，含原 13 项 + 新增反向拒绝用例 + 43 项相邻回归）
- [x] `uv --directory apps/api tool run ruff==0.15.7 check .` 输出 `All checks passed!`
- [x] `corepack pnpm run check:docs` 通过
- [x] `git diff --name-only origin/main -- apps/api/app/conversation_repository.py apps/api/app/assistant_goal_continuation.py apps/api/app/assistant/ apps/web/ AGENTS.md` 输出为空
- [x] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。本单后续由主控在宿主机统一执行硬门禁并同步更新验收勾选与证据口径（同时客观保留施工方沙箱受限记录）。

施工方本机 macOS，工作树 `weitongxucc-dev/010-a2c-output-refs`，基线 `origin/main` 与 HEAD 均为 `ba0a032879bea7b8a54493a5614860cc07384b61`。上方勾选仅代表施工方自检。

**主控批准的实现调整（Orca 回信 `msg_283bc252f965`）**。初次统一调用 `finish_job_run` 时，`[evidence-True]` 在 `creation/job_records.py:317` 被拒绝。该方法只认可本作业登记的产物，全片视频与字幕实际由内层作业生产。保留真实 `producer_job_id`，不修改作业仓库及消费端。

- [x] `STATIC_WIRING_CONFIRMED` — `_checkpoint` 在同一事务校验当前版本、成片路径与引用。分段合片要求显式引用与快照一致，沿用 `finish_job_run`。全片与已发布重试通过 `published_render_request` 绑定原请求、内层作业、版本和转换记录，再用 `registered_job_output_refs` 逐条核验内层产物。缺登记抛错，匹配时按工作区、作业及运行状态一次更新成功状态、进度和引用，要求恰好命中一行。无匹配发布请求时沿用原状态更新，不补造引用。
- [x] `RUNTIME_CALL_CONFIRMED` — 两项原失败用例均经调度、渲染、结果投影及结算，首次处理 1 项，再次处理 0 项。`published_retry` 复用原成片版本且未再次渲染。
- [ ] `REAL_INTERACTION_CONFIRMED` — 未验证桌面或移动端真人交互。测试从后端业务入口发起，设备准备和部分依赖由测试环境控制。
- [x] `PERSISTED_EFFECT_CONFIRMED` — 测试库回读外层作业引用与版本快照一致，含成片逻辑引用。重开会话仓库后正例为 `production_completed`。反例仅清空外层引用，保留版本、产物与投影事件，结算返回 0，回读为 `waiting_unknown / read_original_request_result`。
- [x] `REAL_OUTPUT_CONFIRMED` — 测试素材经 FFmpeg 实际生成成片，核对文件 SHA-256、ffprobe 音视频流和时长、解码音频及画面取样。清空外层引用的反例也通过媒体检查。未验证桌面播放器或用户导出。
- [ ] `END_TO_END_ACCEPTED` — 远端 GitHub Actions `CI/Backend native macOS` 已首次实现 `0/369` 全绿，但尚未跑桌面/移动端真人交互及无开发环境安装包端到端验收。

### 验证命令与结果

```text
命令：
  1. uv run --directory apps/api --locked python -m pytest -q tests/test_source_task_render.py tests/test_source_task_goal_continuation.py
  2. uv --directory apps/api tool run ruff==0.15.7 check .
  3. corepack pnpm run check:docs
  4. uv run --directory apps/api --locked python -m pytest -q tests/test_creation_execution.py tests/test_final_delivery_adoption.py -k 'render or confirmed_script_only_runs_all_queue_stages or automatic_original_job_leaf' --tb=short --show-capture=no
施工方结果（无沙箱权限阻塞）
  1. 57 passed in 34.40s，0 failed，0 skipped。另有 FastAPI on_event 弃用警告。
  2. All checks passed!
  3. [check-docs] 检查通过
  4. 32 passed, 215 deselected in 204.78s。按 -k 筛选渲染、队列和分段合片相关用例，未跑这两个文件的全部用例。
  5. 验收清单所列受保护路径 git diff 为空，git diff --check 通过。仅三个授权文件有改动，未提交或推送。

第 1 轮 CI 自愈返工（提交 `02a831ad`）与宿主机门禁复核：
  - PR #530 首跑（Run `51982927051`，HEAD `85f033fc`）在 `Backend (4/4)` 暴露 1 项真实回归：`tests.test_render_pressure_recovery::test_post_publication_pressure_keeps_driver_and_reuses_output`（测试夹具 `test_render_pressure_recovery.py:115` 写入 `creation_render_request_id` 但无 `montage` / `transform_run_id`，触发 `render_generation.py:206` `KeyError: 'montage'`）。
  - 在 `apps/api/app/creation_execution.py:2844-2845`（`+2/-1`）补充 `isinstance(snapshot.get("montage"), dict) and isinstance(snapshot.get("transform_run_id"), str)` 守卫后再调用 `published_render_request`。
  - 宿主机门禁实测（HEAD `02a831ad`）：
    1. `uv run --directory apps/api --locked python -m pytest -q tests/test_render_pressure_recovery.py` → `8 passed in 1.90s`（exit 0）
    2. `uv run --directory apps/api --locked python -m pytest -q tests/test_source_task_render.py tests/test_source_task_goal_continuation.py` → `57 passed in 34.68s`（exit 0）
    3. `uv --directory apps/api tool run ruff==0.15.7 check .` → `All checks passed!`（exit 0）
    4. `corepack pnpm run check:docs` → 通过（exit 0）

跨引擎 QA 裁决（Tab 2 `claude`）：
  - 首审（`85f033fc`）：`PASS WITH NOTES`（0 阻断返工；2 条非阻断备注：同步施工单目标段与已批 SQL 调整口径、后续可将内联 `UPDATE` 收敛为 `JobRunRecordStore` 窄方法）。
  - 增量复审（`02a831ad`）：`PASS`（0 返工）。

云端 CI Run `51985821705`（HEAD `02a831ad`）对比基线 PR #527（Run `51949747112`）JUnit 差分：
  - `CI/Backend native macOS`：`2/368 → 0/369`（`-2 / +0`，首次全绿；原 2 项 `evidence-True` / `evidence_both-True` 已消除）
  - `CI/Frontend`：通过（8m27s，一次直通）
  - `CI/Backend lint` / `CI/Desktop syntax` / `CI/Docs check`：通过
  - `backend-tests-1`：`3/413 → 3/413`（`+0`）
  - `backend-tests-2`：`2/719 → 2/719`（`+0`）
  - `backend-tests-3`：`73/3020 → 73/3020`（`+0`）
  - `backend-tests-4`：`68/3132 → 68/3132`（`+0`）
  - 后端合计：`148 → 146`（`-2`，7,653 项中 `+0` 新增失败）
```
