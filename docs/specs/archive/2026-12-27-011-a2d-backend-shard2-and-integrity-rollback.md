---
spec_id: 011-a2d-backend-shard2-and-integrity-rollback
baseline_ref: origin/main
executor_engine: claude
qa_engine: codex
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - apps/api/tests/test_twenty_two_cut_delivery.py
  - apps/api/tests/test_creation_task_script_grounding.py
  - apps/api/tests/test_narration_voice_selection_receipts.py
  - apps/api/tests/test_reply_script_transfer.py
  - apps/api/tests/test_script_library.py
  - apps/api/tests/test_topic_evidence_provenance.py
  - apps/api/tests/test_production_foundation.py
  - docs/specs/active/011-a2d-backend-shard2-and-integrity-rollback.md
forbidden_files:
  - apps/api/app/
  - apps/web/
  - apps/desktop/
  - apps/mobile/
  - AGENTS.md
  - GEMINI.md
  - docs/archive/
verify_commands:
  - uv run --directory apps/api --locked python -m pytest -q tests/test_twenty_two_cut_delivery.py tests/test_creation_task_script_grounding.py tests/test_narration_voice_selection_receipts.py tests/test_reply_script_transfer.py tests/test_topic_evidence_provenance.py tests/test_script_library.py::test_library_use_case_reuse_rolls_back_receipt_failure_and_retries_original_request tests/test_production_foundation.py::test_execution_records_borrow_pending_job_and_rollback_artifact_event_tail
  - uv --directory apps/api tool run ruff==0.15.7 check .
  - corepack pnpm run check:docs
---

# 施工单 011（A2d）— 清零 `Backend (2/4)` 与同源 `IntegrityError` 回滚测试（冲刺 `6/9` 全绿）

> **状态：已合入并归档（PR #531，合并提交 `ca6130d3`，合并时间 `2026-12-27T05:18:15Z`）** — 分支 `weitongxucc-dev/011-a2d-shard2-rollback`，代码提交 `223a4cec`（7 个测试文件 + 施工单，零生产代码改动）。Tab 2 `codex` 首审 `BLOCK`（仅退回施工单证据口径，7 个 `.py` 测试文件零返工）→ 第 1 轮修正后增量复审 `PASS`；云端 Run `52059928927` 达到 **`6/9` 绿灯**，`CI/Backend (2/4)` 首次实现 **0/719 全绿**（`2/719 → 0/719`），`CI/Backend native macOS` 保持 `0/369`，`CI/Frontend`（12m14s）一次直通，后端 5 分片合计 `146/7653 → 139/7653`（`-7 / +0` 新增失败）。

> 本单仅对齐 7 条因既有合法生产升级而过期的测试断言，**零生产代码改动**：一举将 `CI/Backend (2/4)`（719 项）推至 **0 failed 全绿（全仓 `6/9` 绿）**，并顺手清零 `Backend (3/4)`（-4）与 `Backend (4/4)`（-1）中同源的 5 条仓储层回滚断言，使 Linux 后端总失败从 `146 → 139`（`-7 / +0`）。定向校验命令零历史噪音，无需 `baseline_known_failures_file`。

## 目标

- 要达成的用户/工程结果：
  1. **对齐内嵌字幕 sidecar 交付断言（`apps/api/tests/test_twenty_two_cut_delivery.py`）**：
     - 生产代码自提交 `e3deca88` / `94948863` 起，`PictureFragmentAssembly.prepare(..., independent_sidecar=True)` 已将字幕 sidecar 写入并入已有画面单元（通过 `sidecar['embedded_unit_id']` / `subtitle-sidecar/v3` 计账，不再额外入队独立 `subtitle-sidecar` 单元）；同类测试 `apps/api/tests/test_final_delivery_adoption.py:223,455-489` 已同步更新。
     - 更新 `:135` 的 `counts`，移除 `'subtitle-sidecar': 1`（总计 `27` 个单元）；同步更新 `:146` `len(receipts) == 27` 与 `:148` `usage['unit_count']-baseline['unit_count'] == 27`。
     - **增强等价校验**（对齐 `test_final_delivery_adoption.py:464-489`）：通过 `version.snapshot['audio_delivery']['picture_fragment_manifest_event_id']` 回读持久化的 `picture_fragment_manifest`，断言 `embedded_unit_id = picture['sidecar']['embedded_unit_id']` 存在，并校验对应 `render:picture-fragment:v1:{embedded_unit_id}` 的 `device_work_requests` 记录满足 `subtitle_sidecar_bytes == len(sidecar_bytes)`、`picture_video_output_bytes + subtitle_sidecar_bytes == max_output_bytes` 及 `subtitle_sidecar_sha256 == hashlib.sha256(sidecar_bytes).hexdigest()`（按需补 `import hashlib`）。原 `.srt` 文件存在性、内容、下载、血缘与 QC 断言全部保留。
  2. **对齐 6 条仓储层 `sqlite3.IntegrityError` 触发器回滚断言**：
     - 生产代码自提交 `54ca9355` 起，`apps/api/app/creation/execution_records.py:233` 在非竞态存储/触发器拒绝 `INSERT` 时有意原样抛出 `sqlite3.IntegrityError`（不再误包装为 `ValueError("任务事件 ID 已存在")`）；较新测试 `apps/api/tests/test_knowledge_original_files.py:182` 已采用新契约。
     - 将以下 6 处 `pytest.raises(ValueError, ...)` + `__cause__` 断言统一更新为 `with pytest.raises(sqlite3.IntegrityError, match=...)`：
       1. `apps/api/tests/test_creation_task_script_grounding.py:3102`（`match='synthetic receipt failure'`）
       2. `apps/api/tests/test_narration_voice_selection_receipts.py:151`（`match='receipt failure'`；需补 `import sqlite3`）
       3. `apps/api/tests/test_reply_script_transfer.py:189`（`match='isolated plan confirmation event refusal'`）
       4. `apps/api/tests/test_script_library.py:409`（`match='receipt failure'`）
       5. `apps/api/tests/test_topic_evidence_provenance.py:209`（`match='isolated topic event refusal'`）
       6. `apps/api/tests/test_production_foundation.py:4787`（`match='isolated execution event tail refusal'`）
     - **完整保留** 100% 的事务回滚、零孤儿行、`DROP TRIGGER` 与原请求重试/幂等断言。
- 基线分支与提交：立项快照 `main` @ `cf42c3da`（docs: 归档 010-A2c（PR #530）并更新经验账本）；工作树实跑与门禁基线以 Frontmatter 的 `baseline_ref: origin/main` 解析结果为准。
- Worktree / 执行方式：`agy` + Orca 原生编排（轻量纯测试施工单，按 `AGENTS.md` §10 三引擎分工由 Tab 1 `claude` 施工 + 主控在宿主机统一执行硬门禁并同步证据口径 + Tab 2 `codex` 只读审查 + 连续 2 轮 `BLOCK` 主控介入仲裁，人工审批闸口后合并）。纯测试调整，无需视觉走查。

## 关联 Issue

- 经验账本 `docs/lessons-inbox.md`（`2026-12-25 / 主干 CI 历史欠账`）：清理 `Backend (2/4)` 剩余 2 处及同源 `IntegrityError` 回滚失败。

## 拆单前只读摸底结论

- 2026-12-27 在 `main` 只读排查、Git 溯源与本机复现结果：
  1. **CI 分片定位（PR #530 Run `51985821705`）**：
     - `Backend (2/4)` 仅剩 2 项：`test_twenty_two_cut_delivery.py` 与 `test_creation_task_script_grounding.py:3103`；
     - 其余 5 个同源 `IntegrityError` 失败：`Backend (3/4)` 4 项（`test_narration_voice_selection_receipts`、`test_reply_script_transfer`、`test_script_library`、`test_topic_evidence_provenance`）与 `Backend (4/4)` 1 项（`test_production_foundation`）。
  2. **Git 溯源**：
     - `e3deca88`（Add bounded FFmpeg hardware export and atomic subtitle writes）与 `94948863`（Admit qualified hardware exports beyond CPU picture limits）将字幕 sidecar 并入画面单元并更新了 `test_final_delivery_adoption.py`，但遗漏了 `test_twenty_two_cut_delivery.py`；
     - `54ca9355`（fix(wave-1a): make exact edits atomic and recover late chat inputs）在 `execution_records.py:233` 有意改为原样 `raise` 存储/触发器 `sqlite3.IntegrityError`。
  3. **本机复现耗时**：
     - `test_twenty_two_cut_delivery.py` → 1 failed in **14.81s**（精确命中缺失 `'subtitle-sidecar': 1`）；
     - `test_creation_task_script_grounding.py::test_library_save_original_request_is_atomic_and_does_not_create_a_second_version` → 1 failed in **0.78s**（`sqlite3.IntegrityError: synthetic receipt failure`）；
     - 其余 5 项仓储层回滚 + HTTP 路由用例 → 全部稳定复现 `sqlite3.IntegrityError`（6 项合跑 **1.95s**）；
     - 4 个整文件排除目标用例复核 → `301 passed, 3 failed in 17.69s`（失败均为本单纳入的 3 项，零基线噪音）。
  4. **有意留给后续单的项（不纳入 `011-a2d`）**：
     - `Backend (1/4)` 3 项：`test_picture_fragment_assembly.py:795` `[False|True]` 在本机 macOS `2 passed in 11.30s`、仅在 Linux CI 因 `HostResourceProbe` 策略失败；`test_creation_execution.py:4203`（`assert False`）属独立恢复逻辑问题，均另立单排查；
     - `test_creation_task_knowledge_adoption.py:372`（`Backend (4/4)`）为 HTTP 路由遇到 `IntegrityError` 后返回 500 而非旧断言 409，涉及接口错误码语义取舍，不在本单纯测试对齐范围内。

## 允许修改的文件目录

- `apps/api/tests/test_twenty_two_cut_delivery.py`
- `apps/api/tests/test_creation_task_script_grounding.py`
- `apps/api/tests/test_narration_voice_selection_receipts.py`
- `apps/api/tests/test_reply_script_transfer.py`
- `apps/api/tests/test_script_library.py`
- `apps/api/tests/test_topic_evidence_provenance.py`
- `apps/api/tests/test_production_foundation.py`
- `docs/specs/active/011-a2d-backend-shard2-and-integrity-rollback.md`（完工后回填验收勾选与证据栏）

## 明确不做什么

- 严禁修改 `apps/api/app/`、`apps/web/`、`apps/desktop/`、`apps/mobile/`、`AGENTS.md`、`GEMINI.md` 或任何未授权测试文件。
- 不修改 `test_script_library.py` 与 `test_production_foundation.py` 中与 `IntegrityError` 无关的其余失败用例（验证命令已精确指定节点）。
- 不处理 `test_creation_task_knowledge_adoption.py:372` 的 HTTP 409 vs 500 语义，也不处理 `Backend (1/4)` 的 3 项失败。
- 不得删除或削弱任何回滚、零孤儿行、`DROP TRIGGER`、幂等重试、字幕内容、血缘或 QC 断言。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 验收勾选清单

- [x] `uv run --directory apps/api --locked python -m pytest -q tests/test_twenty_two_cut_delivery.py tests/test_creation_task_script_grounding.py tests/test_narration_voice_selection_receipts.py tests/test_reply_script_transfer.py tests/test_topic_evidence_provenance.py tests/test_script_library.py::test_library_use_case_reuse_rolls_back_receipt_failure_and_retries_original_request tests/test_production_foundation.py::test_execution_records_borrow_pending_job_and_rollback_artifact_event_tail` 全绿（0 failed）
- [x] `test_twenty_two_cut_delivery.py` 已补齐 `embedded_unit_id` 及 `device_work_requests` 字节/SHA 校验，未削弱原有下载、字幕内容、血缘与 QC 断言
- [x] 6 条 `IntegrityError` 回滚测试均完整保留 `sqlite3.IntegrityError` 触发后的事务回滚与零孤儿行断言；其中 `test_reply_script_transfer.py:188-201` 与 `test_script_library.py:408-416` 另保留 `DROP TRIGGER` 后原请求重放/幂等断言，`test_topic_evidence_provenance.py:208-230` 另保留 `DROP TRIGGER` 后重试及后续撤权拒绝断言；`test_creation_task_script_grounding.py:3090-3106`、`test_narration_voice_selection_receipts.py:147-154`、`test_production_foundation.py:4783-4794` 仅验证回滚与状态不变，本身不含 `DROP TRIGGER`/失败后重试断言
- [x] `uv --directory apps/api tool run ruff==0.15.7 check .` 输出 `All checks passed!`
- [x] `corepack pnpm run check:docs` 通过
- [x] `git diff --name-only origin/main -- apps/api/app/ apps/web/ apps/desktop/ apps/mobile/ AGENTS.md` 输出为空
- [x] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。本单后续由主控在宿主机统一执行硬门禁并同步更新验收勾选与证据口径（同时客观保留施工方沙箱受限记录）。

- [x] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：只读核对 `apps/api/app/creation/picture_fragment_assembly.py:212-215`（将 `embedded_unit_id` 写入清单 `sidecar`）、`apps/api/app/creation/subtitle_delivery_sidecar.py:39-47,61,83`（按内嵌单元核验字节/SHA）、`apps/api/app/creation/execution_records.py:228-238`（非竞态存储/触发器拒绝原样重抛 `sqlite3.IntegrityError`）；`git diff --stat` 仅本次允许的 7 个测试文件有改动（另含本施工单回填）。
- [x] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：施工方（`claude`）自检：施工单定向 pytest → `308 passed in 35.86s`（退出码 0）；主控宿主机硬门禁复核：同一命令 `308 passed in 32.39s`（退出码 0）、`ruff==0.15.7` 输出 `All checks passed!`、`check:docs` 通过。其中 `test_twenty_two_cut_delivery.py` 实跑完成 22 切分交付并回读持久化清单与 `device_work_requests`；6 条触发器回滚用例均在真实 SQLite 触发器拒绝路径上命中 `sqlite3.IntegrityError` 并验证事务回滚与零孤儿行，其中 `test_reply_script_transfer.py:188-201` 与 `test_script_library.py:408-416` 另验证 `DROP TRIGGER` 后原请求重放/幂等，`test_topic_evidence_provenance.py:208-230` 另验证 `DROP TRIGGER` 后重试及后续撤权拒绝；`test_creation_task_script_grounding.py:3090-3106`、`test_narration_voice_selection_receipts.py:147-154`、`test_production_foundation.py:4783-4794` 仅验证回滚与状态不变，无 `DROP TRIGGER`/失败后重试断言。
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据（纯测试对齐，未做桌面/手机真人交互）：未验证：本单为纯测试对齐，未做桌面/手机真人交互。
- [x] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：`test_twenty_two_cut_delivery.py` 经 `version.snapshot['audio_delivery']['picture_fragment_manifest_event_id']` 回读 `task_events` 中持久化的 `picture_fragment_manifest`，并按 `render:picture-fragment:v1:{embedded_unit_id}` 回读持久化 `device_work_requests.resources_json`，核对 `subtitle_sidecar_bytes == len(sidecar_bytes)`、`picture_video_output_bytes + subtitle_sidecar_bytes == max_output_bytes`、`subtitle_sidecar_sha256 == sha256(sidecar_bytes)`（`sidecar_bytes` 为下载落盘 `.srt` 的实读字节）；6 条触发器回滚用例均验证事务回滚后无孤儿行与状态不变，其中 `test_reply_script_transfer.py:188-201` 与 `test_script_library.py:408-416` 另验证 `DROP TRIGGER` 后原请求重放/幂等，`test_topic_evidence_provenance.py:208-230` 另验证 `DROP TRIGGER` 后重试及后续撤权拒绝；`test_creation_task_script_grounding.py:3090-3106`、`test_narration_voice_selection_receipts.py:147-154`、`test_production_foundation.py:4783-4794` 仅验证回滚与状态不变，无 `DROP TRIGGER`/失败后重试断言。
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：未验证：仅在测试夹具内校验 `.srt` 落盘字节与 SHA，未执行真实成片导出/播放探针（纯测试对齐单，待云端 CI 与主控判定）。
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：远端云端 CI `CI/Backend (2/4)` 已首次实现 `0/719` 全绿且后端合计 `146 → 139`（`-7 / +0`）；桌面/移动端真实交互及无开发环境安装包端到端验收仍未执行。

### 验证命令与结果

```text
命令：uv run --directory apps/api --locked python -m pytest -q tests/test_twenty_two_cut_delivery.py tests/test_creation_task_script_grounding.py tests/test_narration_voice_selection_receipts.py tests/test_reply_script_transfer.py tests/test_topic_evidence_provenance.py tests/test_script_library.py::test_library_use_case_reuse_rolls_back_receipt_failure_and_retries_original_request tests/test_production_foundation.py::test_execution_records_borrow_pending_job_and_rollback_artifact_event_tail
结果：施工方（claude）自检：308 passed in 35.86s（退出码 0，仅 FastAPI on_event DeprecationWarning 噪音）；主控宿主机硬门禁复核：308 passed in 32.39s（退出码 0）
命令：uv --directory apps/api tool run ruff==0.15.7 check .
结果：施工方（claude）自检与主控宿主机硬门禁复核均输出 All checks passed!
命令：corepack pnpm run check:docs
结果：施工方（claude）自检与主控宿主机硬门禁复核均通过（活动 Markdown 67 个；相对链接 292 条、锚点 131 处全部可解析；归档隔离/README 登记/体积阈值/.env 入库检查均通过）
命令：git status --short && git diff --name-only origin/main -- apps/api/app/ apps/web/ apps/desktop/ apps/mobile/ AGENTS.md
结果：受保护路径输出为空（退出码 0）；工作树仅修改 7 个允许测试文件与施工单本身，未 commit、未 push

跨引擎 QA 裁决（Tab 2 `codex`）：
  - 首审（`msg_facc77a53429`）：`BLOCK`（7 个 `.py` 测试文件零返工；仅退回本施工单 L100/L111/L113/L121 证据口径过度概括与耗时未区分）。
  - 第 1 轮增量复审（`msg_58fb20b2bdb5`）：`PASS`（两项退回均已消除，0 返工）。

云端 CI Run `52059928927`（HEAD `223a4cec`）对比基线 PR #530（Run `51985821705`）JUnit 差分：
  - `CI/Backend (2/4)`：`2/719 → 0/719`（`-2 / +0`，首次全绿）
  - `CI/Backend native macOS`：`0/369 → 0/369`（`+0`，保持全绿）
  - `CI/Frontend`：通过（12m14s，一次直通）
  - `CI/Backend lint` / `CI/Desktop syntax` / `CI/Docs check`：通过
  - `backend-tests-1`：`3/413 → 3/413`（`+0`）
  - `backend-tests-3`：`73/3020 → 69/3020`（`-4 / +0`）
  - `backend-tests-4`：`68/3132 → 67/3132`（`-1 / +0`）
  - 后端合计：`146/7653 → 139/7653`（`delta=-7`，`+0` 新增失败）
```
