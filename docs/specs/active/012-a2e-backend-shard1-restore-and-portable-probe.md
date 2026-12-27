---
spec_id: 012-a2e-backend-shard1-restore-and-portable-probe
baseline_ref: origin/main
executor_engine: codex
qa_engine: claude
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - apps/api/app/creation/section_timeline.py
  - apps/api/app/creation/editing/timeline_restore_use_case.py
  - apps/api/tests/test_creation_execution.py
  - apps/api/tests/test_picture_fragment_assembly.py
  - docs/specs/active/012-a2e-backend-shard1-restore-and-portable-probe.md
forbidden_files:
  - apps/api/app/host_resource_probes.py
  - apps/api/app/conversation_repository.py
  - apps/api/app/assistant/
  - apps/web/
  - apps/desktop/
  - apps/mobile/
  - scripts/run-backend-tests.py
  - AGENTS.md
  - GEMINI.md
  - docs/archive/
verify_commands:
  - uv run --directory apps/api --locked python -m pytest -q tests/test_picture_fragment_assembly.py
  - uv run --directory apps/api --locked python -m pytest -q tests/test_creation_execution.py -k restore
  - uv --directory apps/api tool run ruff==0.15.7 check .
  - corepack pnpm run check:docs
---

# 施工单 012（A2e）— 清零 `Backend (1/4)` 最后 3 项失败（修复撤销恢复回归 + Linux 可移植资源适配，冲刺 `7/9` 全绿）

> 本单修复 `CI/Backend (1/4)` 剩余全部 3 项失败（`3/413 → 0/413`），推动全仓 GitHub Actions 检查从 `6/9` 跃升至 **`7/9` 全绿**（仅剩 `Backend (3/4)` 与 `Backend (4/4)`），后端总失败 `139 → 136`（`-3 / +0`）。定向校验命令零历史噪音，无需 `baseline_known_failures_file`。

## 目标

- 要达成的用户/工程结果：
  1. **修复真实生产回归 — 撤销无关编辑后段落采用状态误失效（`apps/api/app/creation/section_timeline.py` & `apps/api/app/creation/editing/timeline_restore_use_case.py`）**：
     - 根因：提交 `0bc2bf62` 在 `timeline_restore_use_case.py:689-691` 为 `current_clips` / `expected_clips` / `desired_clips`（进而进入 `restored['clips']`）注入了默认字段 `compositing=clip.compositing` 与 `layout=clip.layout`；而历史保存的快照省略了默认值 `compositing='replace'` 与 `layout=None`。随后 `changed_stage_sections(desired_version.snapshot, restored, ...)` 调用 `section_timeline_dependencies(...)`，`section_timeline.py:469-473` 的 `clip_facts()` 直接比较原始 dict，导致未发生真实画面变化的 `section_2` 被误判为 `still_changed`、`stage_adoption_restore = {}`，撤销无关调色编辑后 `section_2['adopted']` 仍为 `False`。
     - **唯一推荐修法**：
       - 在 `apps/api/app/creation/section_timeline.py:469-473`（`section_dependency_facts` 内的 `clip_facts`）中，归一化默认序列化字段：`fact.setdefault('compositing', 'replace')` 与 `fact.setdefault('layout', None)`（与同函数 `:460-463` 归一化 `timeline_start_seconds` 的既有做法一致）；非默认 `compositing`（如 `'overlay'`）或非 `None` `layout` 的真实变化仍必须触发失效判定。
       - 在 `apps/api/app/creation/editing/timeline_restore_use_case.py:725-736` 中，先构造 `restored_plan = creation_task_montage_plan_from_payload(restored)`，并将规范化后的 `creation_task_montage_plan_to_payload(restored_plan)` 传给 `changed_stage_sections(desired_version.snapshot, restored_payload, tracks[2], merged_tracks)`，确保依赖比对与实际落盘快照口径一致。
       - **双向回归验证（`apps/api/tests/test_creation_execution.py`）**：原用例 `test_named_section_restore_keeps_later_user_edit_and_replays_original_request` 恢复通过（`section_2['adopted'] is True`）；同时新增反向（拦得住）测试（函数名含 `restore`，如 `test_section_restore_invalidates_when_compositing_or_layout_changes`），验证修改镜头 `compositing='overlay'` 或设置非 `None` `layout` 时，受影响段落仍会被严格判为失效。
  2. **修复便携套件 Linux 策略阻断 — `test_multisource_granted_fragment_recovery[False|True]`（`apps/api/tests/test_picture_fragment_assembly.py:769-773`）**：
     - 根因：`test_picture_fragment_assembly.py` 位于便携（Linux）测试套（`scripts/run-backend-tests.py:46`），同文件其余 26 项均走 `_leaf_case` → `_narration_units_case`（便携 `resources` 适配）；唯独 `test_multisource_granted_fragment_recovery` 直接构造带 `_render_budget()`（含 `running_cpu_policy`）的原始 `HostResourceProbe`，在 Linux CI 上命中 `host_resource_probes.py:1441-1442`（`cpu_policy_platform_unsupported`），导致 `:795` `scheduler.pick_and_grant()` 返回 `None`（本机 macOS 2/2 通过）。
     - **修法（严禁放宽 `apps/api/app/host_resource_probes.py` 或 `skip` 测试）**：
       - 在 `sys.platform == "darwin"` 上原样保留真实 `HostResourceProbe(...)` 准入覆盖；
       - 在非 darwin（`sys.platform != "darwin"`）上使用便携 `HostResourceProbe` 适配桩（与 `_narration_units_case` / `test_final_delivery_adoption.py:242-265` 约定一致：返回 `HostResourceDecision(True, dict(request.resources), {}, None)`，保留 `io_window_seconds`、`continue_unit`、`released`、`scene_runtime_limits`）；同时 100% 保留 `service.prepare` 的 `max_clip_count=1` → `ValueError('镜头')`、`render_granted_picture_fragment` 的 `PermissionError`、`owner.check_current`、`PacketCopyAssembly`、FFmpeg 实渲与像素断言。
       - 另补 1 条轻量的非 darwin 分支自检断言（如用 `monkeypatch` 将 `sys.platform` 临时设为 `'linux'` 校验便携适配分支返回可放行 `HostResourceDecision`），确保该分支在本机 macOS 上同样被真实执行到，而不是等到云端 Linux CI 才首次触达。
- 基线分支与提交：立项快照 `main` @ `b0632a3a`（docs: 归档 011-A2d（PR #531）并更新经验账本）；工作树实跑与门禁基线以 Frontmatter 的 `baseline_ref: origin/main` 解析结果为准。
- Worktree / 执行方式：`agy` + Orca 原生编排（含后端生产修复，按 `AGENTS.md` §10 由 Tab 1 `codex` 施工 + 主控在宿主机统一执行硬门禁并同步证据口径 + Tab 2 `claude` 只读审查 + 连续 2 轮 `BLOCK` 主控介入仲裁，人工审批闸口后合并）。纯后端与测试修复，无需视觉走查。

## 关联 Issue

- 经验账本 `docs/lessons-inbox.md`（`2026-12-25 / 主干 CI 历史欠账`）：清理 `Backend (1/4)` 最后 3 项失败（PR #531 后全仓已达 `6/9` 绿灯，后端总失败 `139`）。

## 拆单前只读摸底结论

- 2026-12-27 在 `main` 只读排查、动态复现与 Git 溯源结果：
  1. **CI 定位（PR #531 Run `52059928927`）**：`Backend (1/4)` 仅余 3 项：
     - `tests.test_creation_execution::test_named_section_restore_keeps_later_user_edit_and_replays_original_request`（`:4203` `assert False`）
     - `tests.test_picture_fragment_assembly::test_multisource_granted_fragment_recovery[False]`（`:795` `assert None is not None`）
     - `tests.test_picture_fragment_assembly::test_multisource_granted_fragment_recovery[True]`（`:795` `assert None is not None`）
  2. **动态诊断（`test_creation_execution.py:4203`）**：
     - `v_before_b` 与 `v_undo_b` 的 `stage_segments` 完全相同，`undo_b.operation.payload['stage_adoption_restore'] == {}`；
     - 对比 `v_des.snapshot['montage']['clips'][1]` 与 `cur_clip` 确认：除已被撤销的 `visual_effects`（`{}` vs `exposure: 0.1`）外，`restored['clips']` 被注入了默认 `compositing='replace'` / `layout=None`，而旧快照省略了这两键，触发 `section_timeline.py:469-473` 误判。
  3. **跨平台根因（`test_picture_fragment_assembly.py:795`）**：
     - 本机 macOS `2 passed in 11.30s`；
     - `host_resource_probes.py:1441-1442` 在 `sys.platform != "darwin"` 且 `running_cpu_policy is not None` 时按设计返回 `HostResourceDecision(None, "cpu_policy_platform_unsupported")`，不放宽生产策略。
  4. **验证命令收集核对**：`pytest --collect-only -q tests/test_picture_fragment_assembly.py tests/test_creation_execution.py -k "restore or test_picture_fragment or test_multisource"` 共命中 45 项用例（包含全部 8 条 `test_creation_execution.py` `restore` 相关测试）。

## 允许修改的文件目录

- `apps/api/app/creation/section_timeline.py`（仅 `section_dependency_facts` 中 `clip_facts` 的默认 `compositing` / `layout` 序列化归一化）
- `apps/api/app/creation/editing/timeline_restore_use_case.py`（仅 `:725-736` 规范化 `restored_payload` 后传给 `changed_stage_sections`）
- `apps/api/tests/test_creation_execution.py`（仅验证原用例并新增 `compositing`/`layout` 真实变更仍失效的双向回归用例）
- `apps/api/tests/test_picture_fragment_assembly.py`（仅 `test_multisource_granted_fragment_recovery` 的非 darwin 便携资源适配及该分支自检）
- `docs/specs/active/012-a2e-backend-shard1-restore-and-portable-probe.md`（完工后回填验收勾选与证据栏）

## 明确不做什么

- 严禁修改 `apps/api/app/host_resource_probes.py`（禁止放宽非 darwin CPU 调度策略拒绝逻辑）或 `scripts/run-backend-tests.py`。
- 严禁 `skip` / `xfail` `test_multisource_granted_fragment_recovery` 或削弱其任何准备、权限、渲染、像素断言。
- 严禁在 `section_timeline.py` 中忽略非默认 `compositing` 或非 `None` `layout` 的真实变化。
- 严禁修改 `apps/web/`、`apps/desktop/`、`apps/mobile/`、`AGENTS.md`、`GEMINI.md` 或任何其他未授权文件。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 验收勾选清单

- [ ] `uv run --directory apps/api --locked python -m pytest -q tests/test_picture_fragment_assembly.py` 全绿（0 failed，含新增非 darwin 分支自检）
- [ ] `uv run --directory apps/api --locked python -m pytest -q tests/test_creation_execution.py -k restore` 全绿（0 failed，含原 `:4203` 用例及新增 `compositing`/`layout` 双向失效用例）
- [ ] `uv --directory apps/api tool run ruff==0.15.7 check .` 输出 `All checks passed!`
- [ ] `corepack pnpm run check:docs` 通过
- [ ] `git diff --name-only origin/main -- apps/api/app/host_resource_probes.py apps/api/app/conversation_repository.py apps/api/app/assistant/ apps/web/ apps/desktop/ apps/mobile/ scripts/run-backend-tests.py AGENTS.md` 输出为空
- [ ] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。本单后续由主控在宿主机统一执行硬门禁并同步更新验收勾选与证据口径（同时客观保留施工方沙箱受限记录）。

- [ ] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：
- [ ] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据（纯后端与测试修复，未做桌面/手机真人交互）：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项（待云端 CI `Backend (1/4)` `0/413` 及全量分片差分确认）：

### 验证命令与结果

```text
命令：待施工完成后填写
结果：待施工完成后填写
```
