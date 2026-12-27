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

> **状态：已合入并归档（PR #532，合并提交 `a31a19b2`，合并时间 `2026-12-27T06:33:39Z`）** — 分支 `weitongxucc-dev/012-a2e-shard1-restore`，代码提交 `26713772`。Tab 2 `claude` 首审 `BLOCK`（拦截 `setdefault` 注入默认键破坏历史持久化依赖快照兼容）→ 第 1 轮改为剥离默认键并补旧事件回读测试后增量复审 `PASS WITH NOTES`（0 返工，本归档已收口 2 条文书微瑕）；云端 Run `52067110227` 中 `CI/Backend (1/4)` 首次实现 **0/416 全绿**（`3/413 → 0/416`），`CI/Backend (2/4)` 保持 `0/719`，`CI/Backend native macOS` 保持 `0/369`，后端 5 分片合计 `139/7653 → 136/7656`（`-3 / +0` 新增失败）。`CI/Frontend`（本单零前端改动）仅出现 1 条既有无关 5s 超时抖动（`CreationTaskWorkspace.test.tsx:1500:3`）。

> 本单修复 `CI/Backend (1/4)` 剩余全部 3 项失败（`3/413 → 0/413`），推动全仓 GitHub Actions 检查从 `6/9` 跃升至 **`7/9` 全绿**（仅剩 `Backend (3/4)` 与 `Backend (4/4)`），后端总失败 `139 → 136`（`-3 / +0`）。定向校验命令零历史噪音，无需 `baseline_known_failures_file`。

## 目标

- 要达成的用户/工程结果：
  1. **修复真实生产回归 — 撤销无关编辑后段落采用状态误失效（`apps/api/app/creation/section_timeline.py` & `apps/api/app/creation/editing/timeline_restore_use_case.py`）**：
     - 根因：提交 `0bc2bf62` 在 `timeline_restore_use_case.py:689-691` 为 `current_clips` / `expected_clips` / `desired_clips`（进而进入 `restored['clips']`）注入了默认字段 `compositing=clip.compositing` 与 `layout=clip.layout`；而历史保存的快照省略了默认值 `compositing='replace'` 与 `layout=None`。随后 `changed_stage_sections(desired_version.snapshot, restored, ...)` 调用 `section_timeline_dependencies(...)`，`section_timeline.py:469-473` 的 `clip_facts()` 直接比较原始 dict，导致未发生真实画面变化的 `section_2` 被误判为 `still_changed`、`stage_adoption_restore = {}`，撤销无关调色编辑后 `section_2['adopted']` 仍为 `False`。
     - **唯一推荐修法**：
       - 在 `apps/api/app/creation/section_timeline.py:469-478`（`section_dependency_facts` 内的 `clip_facts`）中，**经第 1 轮 QA 复审修订为剥离默认组合键**（原草案写 `setdefault`，审查发现 `section_inputs.py:229` 持久化依赖快照与旧数据严格相等比对会受影响）：当 `fact.get('compositing') == 'replace'` 时 `fact.pop('compositing', None)`，当 `fact.get('layout') is None` 时 `fact.pop('layout', None)`，与 `apps/api/app/montage.py:2450-2456`（`omit_default_composition`）及历史持久化快照保持完全一致；非默认 `compositing`（如 `'overlay'`）或非 `None` `layout` 的真实变化仍必须触发失效判定。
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

- [x] `uv run --directory apps/api --locked python -m pytest -q tests/test_picture_fragment_assembly.py` 全绿（0 failed，含新增非 darwin 分支自检）
- [x] `uv run --directory apps/api --locked python -m pytest -q tests/test_creation_execution.py -k restore` 全绿（0 failed，含原 `:4203` 用例及新增 `compositing`/`layout` 双向失效用例）
- [x] `uv --directory apps/api tool run ruff==0.15.7 check .` 输出 `All checks passed!`
- [x] `corepack pnpm run check:docs` 通过
- [x] `git diff --name-only origin/main -- apps/api/app/host_resource_probes.py apps/api/app/conversation_repository.py apps/api/app/assistant/ apps/web/ apps/desktop/ apps/mobile/ scripts/run-backend-tests.py AGENTS.md` 输出为空
- [x] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。本单后续由主控在宿主机统一执行硬门禁并同步更新验收勾选与证据口径（同时客观保留施工方沙箱受限记录）。

Codex 施工工作树 `weitongxucc-dev/012-a2e-shard1-restore`，基线 `origin/main` 与 HEAD 均为 `ec401811`，未提交。自检环境为 macOS arm64，未遇到系统探针或端口受限。Claude 首轮只读审查发现新增默认键会破坏历史依赖比对，主控据此将上文的 `setdefault` 方案修订为剥离默认键。

- [x] `STATIC_WIRING_CONFIRMED` 镜头依赖剥离默认 `compositing='replace'` / `layout=None`，与 `omit_default_composition` 及历史持久化依赖快照保持完全一致。局部撤销用恢复计划序列化后的快照比对并返回同一计划。便携探针仅用于非 Darwin 多源测试，继承 I/O 窗口和进程、内存限制，移除 Darwin 专属 CPU 策略。
- [x] `RUNTIME_CALL_CONFIRMED` 返工前新增兼容断言共 3 项失败。剥离默认 `replace` / `None` 后，旧镜头与显式默认值镜头的依赖严格相等，均不含这两个键，与 `omit_default_composition` 和历史持久化格式一致。`overlay` 和非空布局分别原样保留，均只使第二段失效。前轮模拟 Linux 的准入测试已验证放行及资源声明副本。
- [ ] `REAL_INTERACTION_CONFIRMED` 未验证桌面或手机真人交互。
- [x] `PERSISTED_EFFECT_CONFIRMED` 从测试数据库回读段落修订事件，确认保存的镜头依赖不含默认键。后续版本显式写入默认值并裁剪其他段落后，目标段依赖与旧格式事件严格相等，撤销、重做及同一请求重放通过，后续裁剪保留。原调色撤销用例也确认第二段恢复采用。使用测试生成的旧格式事件，未操作用户历史库。
- [x] `REAL_OUTPUT_CONFIRMED` 多源测试的两种尾帧场景均通过真实 FFmpeg 渲染、PacketCopyAssembly 拼接和解码后 30 帧及像素断言，保留镜头数限制、错用许可拒绝、所有者核验及源文件变化拒绝。仅覆盖测试素材，未验收用户成片播放。
- [ ] `END_TO_END_ACCEPTED` 真实 Linux 云端 `CI/Backend (1/4)` 已首次实现 `0/416` 全绿且全量后端 5 分片 `139/7653 → 136/7656`（`-3 / +0`）；桌面/移动端真实交互及无开发环境安装包端到端验收仍未执行。

### 验证命令与结果

```text
uv run --directory apps/api --locked python -m pytest -q tests/test_picture_fragment_assembly.py
29 passed in 31.10s（沿用主控提供的前轮宿主机结果，本轮未改此测试文件，未重跑）

uv run --directory apps/api --locked python -m pytest -q tests/test_creation_execution.py -k restore
19 passed, 225 deselected in 173.90s（本轮 Codex 自检）；19 passed, 225 deselected in 171.98s（主控宿主机硬门禁复核）

uv --directory apps/api tool run ruff==0.15.7 check .
All checks passed!

corepack pnpm run check:docs
检查通过

git diff --name-only origin/main -- apps/api/app/host_resource_probes.py apps/api/app/conversation_repository.py apps/api/app/assistant/ apps/web/ apps/desktop/ apps/mobile/ scripts/run-backend-tests.py AGENTS.md
无输出
```

前轮 Codex 自检画面分片 `29 passed in 34.87s`。前轮另在 macOS 上通过临时 pytest 钩子仅将测试模块的 `sys.platform` 设为 `linux`，重跑 `test_multisource_granted_fragment_recovery[False|True]`，便携分支实渲 `2 passed in 3.43s`。上述测试有 FastAPI `on_event` 弃用警告。

### 跨引擎 QA 与云端 CI Run `52067110227` 差分

- **Tab 2（`claude`）裁决**：首审（`msg_4a13ada9d29d`）`BLOCK`（拦截 `setdefault` 破坏历史持久化依赖快照兼容）→ 第 1 轮改为剥离默认键并补旧事件回读测试后增量复审（`msg_4259c7e6d7d4`）`PASS WITH NOTES`（0 返工；2 条文书微瑕已在本归档同步收口）。
- **云端 CI Run `52067110227`（HEAD `26713772`）对比基线 PR #531（Run `52059928927`）JUnit 差分**：
  - `CI/Backend (1/4)`：`3/413 → 0/416`（`fixed=3, added=0`，首次全绿）
  - `CI/Backend (2/4)`：`0/719 → 0/719`（`+0`，保持全绿）
  - `CI/Backend native macOS`：`0/369 → 0/369`（`+0`，保持全绿）
  - `backend-tests-3`：`69/3020 → 69/3020`（`+0`）
  - `backend-tests-4`：`67/3132 → 67/3132`（`+0`）
  - 后端合计：`139/7653 → 136/7656`（`delta=-3`，`+0` 新增失败）
  - `CI/Backend lint` / `CI/Desktop syntax` / `CI/Docs check`：通过
  - `CI/Frontend`（零前端改动）：`2656/2657 passed`，仅 `src/components/__tests__/CreationTaskWorkspace.test.tsx:1500:3` 偶发 5000ms 超时。
