---
spec_id: 015-a2h-portable-probes-and-fixture-alignment
baseline_ref: origin/main
executor_engine: claude
qa_engine: codex
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - apps/api/tests/test_media_canvas_acceptance.py
  - apps/api/tests/test_video_track_picture_output.py
  - apps/api/tests/test_timed_subtitle_render_input.py
  - apps/api/tests/test_source_revision_recovery.py
  - apps/api/tests/test_creation_render_specification.py
  - apps/api/tests/test_material_tag_navigation.py
  - docs/specs/active/015-a2h-portable-probes-and-fixture-alignment.md
forbidden_files:
  - apps/api/app/
  - apps/web/
  - apps/desktop/
  - apps/mobile/
  - AGENTS.md
  - GEMINI.md
  - docs/archive/
verify_commands:
  - uv run --directory apps/api --locked python -m pytest -q tests/test_media_canvas_acceptance.py tests/test_video_track_picture_output.py tests/test_timed_subtitle_render_input.py tests/test_source_revision_recovery.py tests/test_creation_render_specification.py tests/test_material_tag_navigation.py
  - uv --directory apps/api tool run ruff==0.15.7 check .
  - corepack pnpm run check:docs
---

# 施工单 015（A2h）— 非 Darwin 便携探针与 6 文件夹具对齐（后端红叉 `75 → 56`）

> **状态：已合入并归档（PR #535，合并提交 `0c556bd3`）** — 分支 `weitongxucc-dev/015-a2h-probes`，代码提交 `2af461e5`。Tab 1 `claude` 施工（零生产代码改动、317 条既有断言与 16 处 `pytest` 检查未变；中途经主控 `msg_77ab0fc18515` 裁决批准 `test_creation_render_specification.py:388` 夹具对齐并回写正文）→ 主控宿主机 3 条硬门禁全绿（`106 passed in 32.96s`、`ruff`、`check:docs`）→ Tab 2 `codex` 只读审查 `PASS WITH NOTES`（0 阻断项，本归档已收口第 102 行将来时措辞与 `35.12s` / `32.96s` 耗时分列）；云端 Run `52502220707` 中 **7/9 项全绿**（含 `CI/Frontend` 8m34s 一次直通），后端 5 分片 JUnit 差分（对比 PR #534 Run `52078662676`）：`Backend native macOS` 保持 `0/369`、`Backend (1/4)` 保持 `0/416`、`Backend (2/4)` 保持 `0/719`、`Backend (3/4)` `30/3020 → 24/3020`（`-6 / +0`）、`Backend (4/4)` `45/3142 → 32/3144`（`-13 / +0`，含新增 2 条 `sys.platform = "linux"` 双向单测），总计 **`75/7666 → 56/7668`**（净降 `-19`，新增失败 `0`）。

> 本单是冲刺 `9/9` 全绿的**第 1 波**，**零生产代码改动、零削弱任何断言或守卫**，覆盖 6 个测试文件中的 **19 条**失败（`Backend (3/4)` 6 条、`Backend (4/4)` 13 条）。预期使后端总失败数从 `75/7666` 降至 **`56/7666`**（`Backend (3/4)` `30 → 24`，`Backend (4/4)` `45 → 32`），三大已绿分片保持 `0 failed`。

## 目标

- 要达成的用户/工程结果（6 个测试文件 / 19 条失败的精确纯测试修法）：
  1. **`apps/api/tests/test_media_canvas_acceptance.py`（7 项，`Backend (4/4)`）**：
     - **根因**：Linux 下 `HostResourceProbe._sample`（`apps/api/app/host_resource_probes.py:1441`）遇到 `running_cpu_policy` 返回 `HostResourceDecision(None, ..., "cpu_policy_platform_unsupported")`，导致 5 项正常渲染拿不到 `grant`、2 项超限拒绝（`reject-over-long-edge` / `reject-over-pixel-budget`）拿不到 `verdict is False` 与 `declared_resources_exceed_budget`。
     - **修法**：参照 `012-A2e` 的 `_PortableFragmentProbe`（`apps/api/tests/test_picture_fragment_assembly.py:683-706`），新增非 Darwin 专用测试子类 `_PortableRenderProbe(HostResourceProbe)`：
       - `admit(self, request)` 先调用真实 `self.budget.cpu_render.exceeds_picture_limits(request.resources, request.resources["timeout_seconds"])`，超限返回 `HostResourceDecision(False, dict(request.resources), {}, "declared_resources_exceed_budget")`，否则返回 `HostResourceDecision(True, dict(request.resources), {}, None)`；
       - `continue_unit(self, grant)` 与 `released(self, grant)` 返回 `True`；
       - `scene_runtime_limits(self, grant, *, purpose=None)` 复用 `super().scene_runtime_limits(grant, purpose=purpose)` 保留真实进程与内存上限，仅将 Darwin 专属 `cpu_policy` 置为 `None`。
       - 仅在 `sys.platform != "darwin"` 时选用 `_PortableRenderProbe`，macOS 继续使用原样 `HostResourceProbe`。
       - 另补 1 条双向单测（使用 `monkeypatch.setattr(sys, "platform", "linux")` 在本机 macOS 实测证明 Linux 路径同时放行合法画幅、拒绝超长边/超像素预算且保留进程/内存限制）。
  2. **`apps/api/tests/test_video_track_picture_output.py`（4 项，`Backend (4/4)`）**：
     - **根因**：第 299 行构造 `HostResourceProbe` 时 `cap` 继承了 `_render_budget().running_cpu_policy`，Linux CI 上 `pick_and_grant()` 返回 `None`。
     - **修法**：同上，仅在 `sys.platform != "darwin"` 时选用 `_PortableRenderProbe(HostResourceProbe)`（保留 `exceeds_picture_limits` 与 `scene_runtime_limits` 进程/内存上限、仅剥离 `cpu_policy=None`，macOS 保持原样 `HostResourceProbe`），并补 1 条 `monkeypatch.setattr(sys, "platform", "linux")` 本地验证单测。
  3. **`apps/api/tests/test_timed_subtitle_render_input.py`（4 项，`Backend (3/4)`）**：
     - **根因**：`e3deca88` 将 `subtitles.srt` 改为 FFmpeg 渲染与校验通过后由 `atomic_write_subtitles` 写入暂存并原子 `os.replace` 至 `output_path.parent / "subtitles.srt"`（`apps/api/app/montage.py:1273-1280`）；而 `capture_render`（第 95 行）仍在伪造 FFmpeg 回调 `run()` 内读取 `Path(command[-1]).parent / "subtitles.srt"`（指向尚未写出的临时 `.subtitle-overlays-*` 目录）导致 `FileNotFoundError`。
     - **修法**：移除 `run()` 内第 95 行的 `captured["sidecar"]` 读取，改为在 `montage.MontageRenderer(...).render(...)` 返回后读取原子发布的 `(tmp_path / 'job' / 'subtitles.srt').read_text()`；全部字幕条目、透明度、尺寸、时序与 sidecar 断言零改动。
  4. **`apps/api/tests/test_source_revision_recovery.py`（2 项，`Backend (3/4)`）**：
     - **根因**：`test_evidence_recovery_requires_original_analysis_bytes_and_unblocks_fragment_render`（第 199-206 行）中 `fragment_facts()` 构造无 `cpu_render_limits` 且无 `budget` 的 `CreationJobOwnerVerifier(repo, picture_fragments=SimpleNamespace(...))`；因内存伪 `JobRun("job-fragments", ...)` 无 `picture_fragment_manifest` 事件（`keep_assembly == False`），在 `creation_execution.py:1224` 提前抛 `ValueError('当前设备尚未准备成片所需资源')`，未触达 `cpu_render_facts:669` 的源修订校验或 `picture_fragments.next_unit`。同时 `source_case` 禁止 `subprocess.Popen`，进入 `cpu_render_facts(..., probe_direct_encoder=True)` 会触发 `probe_original_video_copy` / `probe_export_hardware`。
     - **修法**：为该测试增加 `monkeypatch` 参数，stub `app.creation_execution.probe_export_hardware` 返回 `None` 且 `app.creation_execution.probe_original_video_copy` 返回 `False`（保留 `source_case` 的 `subprocess.Popen` 守卫）；在 `fragment_facts()` 中从 `test_host_resource_probes` 导入 `_render_budget`、从 `app.creation_execution` 导入 `CpuRenderLimits`，为 `SimpleNamespace` 补充 `budget=_render_budget()` 并传入 `cpu_render_limits=CpuRenderLimits(_render_budget().max_output_bytes + 1, 1, 60)`。修订变化前准确触发 `ValueError` 匹配 `"修订"`，恢复后稳定跳过 `DIRECT_EXPORT` 命中 `picture_fragments.next_unit` 返回 `"validated-fragment"`，全部断言零改动。
  5. **`apps/api/tests/test_creation_render_specification.py`（1 项，`Backend (4/4)`）**：
     - **根因**：`test_fragment_subtitle_preparation_keeps_the_original_job`（第 388 行）构造 `CreationJobOwnerVerifier(...)` 未传 `audio_mix_facts`，在 `creation_execution.py:695-697` 抛 `PermissionError: 音轨成片缺少当前成员或已许可来源解析器`；且 macOS 下 `source_case` 禁用 `subprocess.Popen`。按施工单补齐 `audio_mix_facts` 与 `probe_export_hardware` stub 后进一步暴露两处旧夹具漂移：① 第 388 行把 `CpuRenderBudget` 类型的 `budget` 传给 `cpu_render_limits`（该参数要求 `CpuRenderLimits`），在 `creation_execution.py:842` 求值 `limits.threads` 时抛 `AttributeError: 'CpuRenderBudget' object has no attribute 'threads'`；② `e3deca88` 新增 `DIRECT_EXPORT` 前置判定（`creation_execution.py:1216-1240`）后，`CpuRenderLimits.max_output_bytes` 若等于 `fragments.budget.max_output_bytes` 会直接命中 `direct_render` 捷径（`render_overlay_count` 仅计图形/视频叠层，见 `video_track_picture.py:166-168`），无法进入本用例要验证的 `PictureFragmentAssembly` 分片字幕准备路径（该路径才触发 `PictureLayerPreparationRequired`，见 `picture_fragment_assembly.py:193-197`）。
     - **修法**：在该测试中补 `monkeypatch.setattr("app.creation_execution.probe_export_hardware", lambda *_args: None)`，在 `CreationJobOwnerVerifier(...)` 传入 `audio_mix_facts=lambda *_args, **_kwargs: {'sources': [], 'resources': {}}`（参照 `test_source_task_goal_continuation.py:240` 与 `014-A2g`），并从 `app.creation_execution` 导入 `CpuRenderLimits`，将 `cpu_render_limits=budget` 改为 `cpu_render_limits=CpuRenderLimits(budget.max_output_bytes + 1, budget.max_threads, budget.max_timeout_seconds)`（与 `014-A2g` 的 `test_render_generation_reopen.py` 一致，单次直出上限略超 `budget.max_output_bytes`，且 `fragments.budget = replace(budget, max_overlay_count=2)` 保持 `max_output_bytes` 不变，首轮与二轮均稳定走分片路径）；零断言改动（主控裁决 `msg_77ab0fc18515`：选项 B 纯测试夹具对齐，非生产缺陷）。
  6. **`apps/api/tests/test_material_tag_navigation.py`（1 项，`Backend (4/4)`）**：
     - **根因**：`test_selected_material_assistant_rejects_credentials_in_user_message`（第 189-191 行）monkeypatch `_workspace_settings_for` 返回的 `SimpleNamespace(effective_llm_api_key="synthetic-secret-123")` 缺少 `home_plan_http_adapter.py:56-57` 读取的 `effective_llm_provider` 与 `effective_llm_model` 属性。
     - **修法**：仅为该局部 `SimpleNamespace` 补充 `effective_llm_provider="deepseek", effective_llm_model="deepseek-chat"`，保留第 205-207 行 422 拦截、`密钥或口令` 与 `called is False` 断言零改动。
- 基线分支与提交：立项快照 `main` @ `0a5cb087`（docs: 归档 014-A2g（PR #534）并更新经验账本）；工作树实跑与门禁基线以 Frontmatter 的 `baseline_ref: origin/main` 解析结果为准。
- Worktree / 执行方式：`agy` + Orca 原生编排（轻量纯测试单，按 `AGENTS.md` §10 由 Tab 1 `claude` 施工 + 主控宿主机执行 3 条硬门禁并同步证据口径 + Tab 2 `codex` 只读审查 + 连续 2 轮 `BLOCK` 主控介入仲裁，人工审批闸口后合并）。纯测试调整，无需视觉走查。

## 关联 Issue

- 经验账本 `docs/lessons-inbox.md`（`2026-12-25 / 主干 CI 历史欠账`）：冲刺 `9/9` 全绿第 1 波（`75 → 56`）。

## 拆单前只读摸底结论

- 2026-12-29 基于 PR #534 Run `52078662676` JUnit XML 与本机实测：
  1. 本机运行 `uv run --directory apps/api --locked python -m pytest -q tests/test_source_revision_recovery.py tests/test_creation_render_specification.py tests/test_material_tag_navigation.py tests/test_timed_subtitle_render_input.py` 结果：`8 failed, 66 passed in 12.00s`，与云端失败一一对应。
  2. 已核实 `apps/api/app/host_resource_probes.py:1441`（`cpu_policy_platform_unsupported`）、`apps/api/app/montage.py:1273-1280`（原子 `os.replace` 发布 `subtitles.srt`）、`apps/api/app/creation_execution.py:673,695-697,1224`、`apps/api/app/assistant/home_plan_http_adapter.py:56-57` 与 `apps/api/tests/test_picture_fragment_assembly.py:683-706`（既有 `_PortableFragmentProbe` 先例）。
  3. 全部 19 项均属非 Darwin 便携适配或测试夹具漂移，零生产代码缺陷；macOS 上 `test_media_canvas_acceptance.py` 与 `test_video_track_picture_output.py` 原样保留 `HostResourceProbe`，并各增补 1 条 `sys.platform = "linux"` 本地双向验证单测。

## 允许修改的文件目录

- `apps/api/tests/test_media_canvas_acceptance.py`
- `apps/api/tests/test_video_track_picture_output.py`
- `apps/api/tests/test_timed_subtitle_render_input.py`
- `apps/api/tests/test_source_revision_recovery.py`
- `apps/api/tests/test_creation_render_specification.py`
- `apps/api/tests/test_material_tag_navigation.py`
- `docs/specs/active/015-a2h-portable-probes-and-fixture-alignment.md`（完工后回填验收勾选与证据栏）

## 明确不做什么

- 严禁修改 `apps/api/app/`、`apps/web/`、`apps/desktop/`、`apps/mobile/`、`AGENTS.md`、`GEMINI.md`、`docs/archive/`。
- 严禁削弱、跳过或删除任何现有业务断言、错误码/正则校验、`subprocess.Popen` 守卫、进程/内存限制或 FFmpeg 输出校验。
- 严禁在 `sys.platform == "darwin"` 路径下绕过原样 `HostResourceProbe`。
- 若修复过程中暴露任何非上述根因的独立失败，立刻停止修改该条断言并如实上报主控。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 验收勾选清单

- [x] `uv run --directory apps/api --locked python -m pytest -q tests/test_media_canvas_acceptance.py tests/test_video_track_picture_output.py tests/test_timed_subtitle_render_input.py tests/test_source_revision_recovery.py tests/test_creation_render_specification.py tests/test_material_tag_navigation.py` 全绿（实测 `106 passed in 35.12s`，`0 failed`，含新增 2 条 `sys.platform = "linux"` 本地验证单测）
- [x] `uv --directory apps/api tool run ruff==0.15.7 check .` 输出 `All checks passed!`
- [x] `corepack pnpm run check:docs` 通过（`[check-docs] 检查通过 ✓`）
- [x] `git diff --name-only origin/main -- apps/api/app/ apps/web/ apps/desktop/ apps/mobile/ AGENTS.md GEMINI.md docs/archive/` 输出为空
- [x] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。本单已由主控在宿主机完成 3 条硬门禁实跑，并经 Tab 2 `codex` 只读审查（`PASS WITH NOTES`）与 PR #535 云端 CI（Run `52502220707`）全量 5 分片 JUnit 差分核验。

- [x] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：6 个测试文件均为纯测试改动（零 `apps/api/app/` 生产代码改动、既有断言零改动）；`test_media_canvas_acceptance.py` 与 `test_video_track_picture_output.py` 新增 `_PortableRenderProbe(HostResourceProbe)`，仅在 `sys.platform != "darwin"` 时选用（`admit` 复用真实 `CpuRenderBudget.exceeds_picture_limits`、超限返回 `declared_resources_exceed_budget`；`continue_unit`/`released` 返回 `True`；`scene_runtime_limits` 复用 `super()` 保留进程/内存上限、仅置 `cpu_policy=None`），macOS 保持原样 `HostResourceProbe`，并各补 1 条 `monkeypatch.setattr(sys, "platform", "linux")` 双向单测；`test_timed_subtitle_render_input.py` 移除伪造 FFmpeg 回调内 sidecar 读取，改为 `render(...)` 返回后读取 `(tmp_path / 'job' / 'subtitles.srt')`；`test_source_revision_recovery.py` 增加 `monkeypatch` 参数并 stub `probe_export_hardware`/`probe_original_video_copy`，`fragment_facts()` 补 `budget=_render_budget()` 与 `cpu_render_limits=CpuRenderLimits(_render_budget().max_output_bytes + 1, 1, 60)`；`test_creation_render_specification.py` 补 `probe_export_hardware` stub、`audio_mix_facts` 与 `cpu_render_limits=CpuRenderLimits(budget.max_output_bytes + 1, budget.max_threads, budget.max_timeout_seconds)`；`test_material_tag_navigation.py` 为局部 `SimpleNamespace` 补 `effective_llm_provider="deepseek", effective_llm_model="deepseek-chat"`。
- [x] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：施工方 `claude` 本机 macOS 自检 `106 passed in 35.12s`（`0 failed`）；主控宿主机硬门禁复跑 `106 passed in 32.96s`（`0 failed`，含新增 2 条 `sys.platform = "linux"` 双向验证单测）；`uv --directory apps/api tool run ruff==0.15.7 check .` 输出 `All checks passed!`；`corepack pnpm run check:docs` 输出 `[check-docs] 检查通过 ✓`；受保护路径 `git diff --name-only origin/main` 为空、`git status --short` 仅含授权测试文件与施工单。云端 Linux CI 分片实测见 PR #535 Run `52502220707`（`Backend (3/4)` `30 → 24`、`Backend (4/4)` `45 → 32`）。
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据（纯测试对齐，未做桌面/手机真人交互）：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据（仅离线测试夹具对齐，无生产持久化变更）：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据（纯测试对齐，无真实端到端产物）：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：留空——已完成宿主机硬门禁、跨引擎只读 QA 与云端 CI 全量 5 分片 JUnit 差分（`75/7666 → 56/7668`，`-19 / +0`），因属纯离线测试夹具与便携适配对齐，无真实交互/持久化/真实产物端到端验收。

### 验证命令与结果

```text
$ uv run --directory apps/api --locked python -m pytest -q tests/test_media_canvas_acceptance.py tests/test_video_track_picture_output.py tests/test_timed_subtitle_render_input.py tests/test_source_revision_recovery.py tests/test_creation_render_specification.py tests/test_material_tag_navigation.py
106 passed in 35.12s（施工方 claude 自检）；106 passed in 32.96s（主控宿主机硬门禁复跑）
$ uv --directory apps/api tool run ruff==0.15.7 check .
All checks passed!
$ corepack pnpm run check:docs
[check-docs] 检查通过 ✓
$ git diff --name-only origin/main -- apps/api/app/ apps/web/ apps/desktop/ apps/mobile/ AGENTS.md GEMINI.md docs/archive/
(空)
```
