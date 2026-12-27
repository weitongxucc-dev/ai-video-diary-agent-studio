---
spec_id: 014-a2g-backend-test-fixtures-reopen-packaging-effects
baseline_ref: origin/main
executor_engine: claude
qa_engine: codex
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - apps/api/tests/test_render_generation_reopen.py
  - apps/api/tests/test_packaging_modules.py
  - apps/api/tests/test_worker_resource_closure.py
  - apps/api/tests/test_visual_effects.py
  - docs/specs/active/014-a2g-backend-test-fixtures-reopen-packaging-effects.md
forbidden_files:
  - apps/api/app/
  - apps/api/pyinstaller.spec
  - apps/desktop/
  - apps/web/
  - apps/mobile/
  - AGENTS.md
  - GEMINI.md
  - docs/archive/
verify_commands:
  - uv run --directory apps/api --locked python -m pytest -q tests/test_render_generation_reopen.py tests/test_packaging_modules.py tests/test_worker_resource_closure.py tests/test_visual_effects.py
  - uv --directory apps/api tool run ruff==0.15.7 check .
  - corepack pnpm run check:docs
---

# 施工单 014（A2g）— 对齐 21 条渲染重开、打包清单与特效夹具测试（后端红叉 `97 → 76`）

> 本单**零生产代码改动、零削弱任何断言或守卫**，仅修复 4 个测试文件中的 **3 类**同源测试夹具漂移（共 **21 条**失败）：`test_render_generation_reopen.py`（11 条，`Backend (3/4)`）、`test_packaging_modules.py` + `test_worker_resource_closure.py`（1 + 5 条，`Backend (3/4)`）、`test_visual_effects.py`（4 条，`Backend (4/4)`）。预期使后端总失败数从 `97/7666` 降至 **`76/7666`**（`Backend (3/4)` `47 → 30`，`Backend (4/4)` `50 → 46`），三大已绿分片保持 `0 failed`。

## 目标

- 要达成的用户/工程结果（3 类根因与精确纯测试修法）：
  1. **`apps/api/tests/test_render_generation_reopen.py`（11 项，`Backend (3/4)`）**：
     - **根因**：`e3deca88` / `94948863` 在 `CreationJobOwnerVerifier._render_facts`（`apps/api/app/creation_execution.py:1215-1240`）新增 `DIRECT_EXPORT` 前置判定，要求配置 `cpu_render_limits`，在未超单次成片上限时优先走直出、超限时回落 `picture_fragments`；而 `reopened` 夹具（`test_render_generation_reopen.py:37`）仍未传入 `cpu_render_limits`，导致全部 11 项在 `creation_execution.py:1224` 抛 `ValueError('当前设备尚未准备成片所需资源')`。同时 `source_case` 将 `subprocess.Popen` 设为 `forbidden`（`test_source_task_use_case.py:29`），而 `cpu_render_facts(..., probe_direct_encoder=True)` 在 macOS 下会调用 `app.creation_execution.probe_export_hardware` 拉起 `ffmpeg` 子进程。
     - **修法**：仅修改 `reopened` 夹具（增加 `monkeypatch` 参数）：① 调用 `monkeypatch.setattr("app.creation_execution.probe_export_hardware", lambda *_args: None)`，确保纯元数据重开测试不拉起外部媒体探测进程（保留原 `subprocess.Popen` 守卫不动）；② 从 `app.creation_execution` 导入 `CpuRenderLimits`，构造 `CreationJobOwnerVerifier` 时传入 `cpu_render_limits=CpuRenderLimits(budget.max_output_bytes + 1, 1, 60)`，使 `self.cpu_render_limits` 非空且在 macOS/Linux 上均因 `declared["max_output_bytes"] > budget.max_output_bytes` 稳定判定超过单次直出上限而回落至 `picture_fragments` 分段重开路径。保持 `PictureFragmentAssembly.budget` 与全部 11 条业务/事务/回滚断言零改动；`test_scripted_reopen_rejects_duration_drift_before_device_planning` 与 `test_admission_failure_without_timeline_uses_execution_retry` 不动。
  2. **`apps/api/tests/test_packaging_modules.py`（1 项）+ `apps/api/tests/test_worker_resource_closure.py`（5 项，`Backend (3/4)`）**：
     - **根因 A（5 项）**：`001-r2` 在 `apps/api/pyinstaller.spec:29,42` 新增 `_REPO_ROOT = _SPEC_DIR.parent.parent` 与 `(str(_REPO_ROOT / "scripts" / "fixtures" / "pi-model-snapshot-1.10.0.json"), "scripts/fixtures")`，而 `test_packaging_modules.py:41` 的 `declared_data_inputs()` 执行 `eval` 时仅提供 `{"_SPEC_DIR": api_root}` 触发 `NameError: name '_REPO_ROOT' is not defined`，且第 50-56 行使用 `relative_to(Path(__file__).parents[1])` 未包含该仓库根资源项。
     - **修法 A**：在 `test_packaging_modules.py:41` 的 `eval` 命名空间补充 `"_REPO_ROOT": api_root.parent.parent`；在第 50-56 行改为相对仓库根 `repo_root = Path(__file__).parents[3]` 比对全部 6 项 `_ASSET_DIRS`（新增 `(Path("scripts/fixtures/pi-model-snapshot-1.10.0.json"), Path("scripts/fixtures"))`，其余 5 项同步补 `apps/api/` 前缀），保留既有逐文件字节/SHA-256 与缺失失败断言不削弱。
     - **根因 B（1 项，`test_worker_resource_closure.py:72-109`）**：`002-r3` 在 `apps/desktop/scripts/generate-build-identity.js:27-28` 新增必需输入 `apps/desktop/dist/node` 与 `apps/desktop/dist/pi`，而测试内合成 `candidate-inputs` 夹具字典缺少这两项，导致 `listFiles` 抛缺文件错误返回 `exit 1`。
     - **修法 B**：在 `test_worker_resource_closure.py:80-91` 的合成夹具字典中补齐 `"apps/desktop/dist/node/node": b"fixture-node"` 与 `"apps/desktop/dist/pi/pi": b"fixture-pi"`，不修改 `generate-build-identity.js` 或原 `model-workers` 变更检测断言。
  3. **`apps/api/tests/test_visual_effects.py`（4 项，`Backend (4/4)`）**：
     - **根因**：`0bc2bf62` 引入多轨叠层后，`app/media/video_track_picture.py:29`（`needs_composition(clip)`）读取 `clip.compositing` 与 `clip.layout`，而本文件 4 条传给 `MontageRenderer.build_command` 的旧局部 `SimpleNamespace` 片段夹具（`test_local_color_preview_and_export_apply_same_effects`、`test_geometry_preview_and_export_match_without_stretching_or_clock_change`、`test_many_fractional_shots_do_not_accumulate_frames_or_drop_the_last_shot`、`test_fade_preview_includes_tail_and_matches_export`）未声明这两个默认字段，抛出 `AttributeError: 'types.SimpleNamespace' object has no attribute 'compositing'`。
     - **修法**：仅为上述 4 处局部 `SimpleNamespace(...)` 补充 `compositing="replace", layout=None`（与 `MontageClip` 默认值一致），零改动生产代码与全部 FFmpeg/帧采样/时长断言。
- 基线分支与提交：立项快照 `main` @ `97792d8a`（docs: 归档 013-A2f（PR #533）并更新经验账本）；工作树实跑与门禁基线以 Frontmatter 的 `baseline_ref: origin/main` 解析结果为准。
- Worktree / 执行方式：`agy` + Orca 原生编排（轻量纯测试单，按 `AGENTS.md` §10 由 Tab 1 `claude` 施工 + 主控宿主机执行 3 条硬门禁并同步证据口径 + Tab 2 `codex` 只读审查 + 连续 2 轮 `BLOCK` 主控介入仲裁，人工审批闸口后合并）。纯测试调整，无需视觉走查。

## 关联 Issue

- 经验账本 `docs/lessons-inbox.md`（`2026-12-25 / 主干 CI 历史欠账`）：继 PR #533（`136 → 97`）之后继续清理 `Backend (3/4)` 与 `(4/4)` 头部同源测试夹具集群。

## 拆单前只读摸底结论

- 2026-12-27 基于 PR #533 Run `52072193389` JUnit XML 与本机实测：
  1. 本机运行 `uv run --directory apps/api --locked python -m pytest -q tests/test_visual_effects.py tests/test_packaging_modules.py tests/test_worker_resource_closure.py tests/test_render_generation_reopen.py` 结果：`21 failed, 24 passed in 6.46s`，与云端失败一一对应。
  2. 已逐一核实 `apps/api/app/creation_execution.py:837-843,1215-1240`、`apps/api/pyinstaller.spec:29,42`、`apps/desktop/scripts/generate-build-identity.js:27-28` 与 `apps/api/app/media/video_track_picture.py:29`，全部 21 项均属生产契约演进后旧测试夹具未同步更新，零生产代码缺陷。
  3. 本单不混入 `test_media_canvas_acceptance.py`（7 项）/ `test_video_track_picture_output.py`（4 项，Darwin 专属 `running_cpu_policy` 便携问题）与 `test_timed_subtitle_render_input.py`（4 项，待单独摸底）。

## 允许修改的文件目录

- `apps/api/tests/test_render_generation_reopen.py`
- `apps/api/tests/test_packaging_modules.py`
- `apps/api/tests/test_worker_resource_closure.py`
- `apps/api/tests/test_visual_effects.py`
- `docs/specs/active/014-a2g-backend-test-fixtures-reopen-packaging-effects.md`（完工后回填验收勾选与证据栏）

## 明确不做什么

- 严禁修改 `apps/api/app/`、`apps/api/pyinstaller.spec`、`apps/desktop/`、`apps/web/`、`apps/mobile/`、`AGENTS.md`、`GEMINI.md`、`docs/archive/`。
- 严禁削弱、跳过或删除任何现有业务断言、错误码校验、字节/SHA-256 校验、`subprocess.Popen` 守卫或 FFmpeg 像素/时长校验。
- 严禁混入 `test_media_canvas_acceptance.py`、`test_video_track_picture_output.py` 或 `test_timed_subtitle_render_input.py`。
- 若修复过程中暴露任何非夹具漂移的独立真实失败，立刻停止修改该条断言并如实上报主控。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 验收勾选清单

- [ ] `uv run --directory apps/api --locked python -m pytest -q tests/test_render_generation_reopen.py tests/test_packaging_modules.py tests/test_worker_resource_closure.py tests/test_visual_effects.py` 全绿（`45 passed, 0 failed`）
- [ ] `uv --directory apps/api tool run ruff==0.15.7 check .` 输出 `All checks passed!`
- [ ] `corepack pnpm run check:docs` 通过
- [ ] `git diff --name-only origin/main -- apps/api/app/ apps/api/pyinstaller.spec apps/desktop/ apps/web/ apps/mobile/ AGENTS.md` 输出为空
- [ ] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。本单后续由主控在宿主机统一执行硬门禁并同步更新验收勾选与证据口径。

- [ ] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：
- [ ] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据（纯测试对齐，未做桌面/手机真人交互）：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据（仅离线测试夹具对齐，无生产持久化变更）：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据（纯测试对齐，无真实端到端产物）：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项（待云端 CI `Backend (3/4)` 与 `(4/4)` 全量分片差分确认 `97 → 76`）：

### 验证命令与结果

```text
待执行
```
