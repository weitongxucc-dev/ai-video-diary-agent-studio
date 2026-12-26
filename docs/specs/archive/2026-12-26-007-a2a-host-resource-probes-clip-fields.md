---
spec_id: 007-a2a-host-resource-probes-clip-fields
baseline_ref: origin/main
executor_engine: codex
qa_engine: claude
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - apps/api/tests/test_host_resource_probes.py
  - docs/specs/active/007-a2a-host-resource-probes-clip-fields.md
forbidden_files:
  - apps/api/app/
  - apps/web/
  - apps/desktop/
  - apps/mobile/
  - AGENTS.md
  - GEMINI.md
  - docs/archive/
verify_commands:
  - uv run --directory apps/api --locked python -m pytest -q tests/test_host_resource_probes.py
  - uv --directory apps/api tool run ruff==0.15.7 check .
  - corepack pnpm run check:docs
---

# 施工单 007（A2a）— 修复 `test_host_resource_probes.py` 3 项画布预览夹具缺字段失败（Agent Loop v1 首单试水）

> **已完成归档**：2026-12-26 通过 PR #527 合入 `main`（合并提交 `16695391` / 代码提交 `6cd041e0`，跨引擎 Claude 只读 QA `PASS WITH NOTES`；云端 `Backend native macOS` 失败由 5/367 降至 2/368，`-3 / +0`）。
> 本单作为 `Agent Loop v1`（`scripts/agent-loop.mjs`）的第一张真实业务自循环试水单，聚焦清零 GitHub Actions `Backend native macOS` 中 `test_host_resource_probes.py` 的 3 项确定性基线红叉；定向测试文件本身即可做到 **0 历史噪音**，无需配置 `baseline_known_failures_file`。

## 目标

- 要达成的用户/工程结果：
  1. 修复 `apps/api/tests/test_host_resource_probes.py:354-360` 中 `test_canvas_pair_declares_one_actual_largest_cpu_frame` 的 3 组参数化失败（`9:16-16:9`、`16:9-9:16`、`1:1-16:9`），使整份 `test_host_resource_probes.py` 恢复 0 失败全绿，直接削减云端 `Backend native macOS` 5 处失败中的 3 处；
  2. **绝不放宽生产校验**：保持 `apps/api/app/media/video_track_picture.py::needs_composition` 对 `MontageClip.compositing` / `layout` 的严格属性读取不变（不加猜测式 `getattr` 兼容），只将测试内过期 `SimpleNamespace(person_render_id=None)` 夹具对齐到真实 `MontageClip` 的默认字段（`compositing='replace', layout=None`）；
  3. 在同一测试文件中补充 1 条双向回归断言：确认缺少 `video_tracks` 却标记 `compositing='overlay'`（或非全画幅 `layout`）的片段仍被 `picture_resources` / `track_picture_spans` 严格拒绝（`ValueError`），验证“拦得住且不误拦”。
- 基线分支与提交：立项快照 `main` @ `315cd83c`（docs: 归档 006-T1（PR #526）并沉淀基线解析与证据纪律）；实跑与门禁基线 `origin/main` @ `516ef6b7`（docs: 修正 007-A2a 施工单根目录 Ruff 校验命令）
- Worktree / 负责引擎：`codex`（施工）；`claude`（硬只读跨引擎代码 QA）；纯后端单测修复，无需视觉走查。

## 关联 Issue

- 第 1 波收口建账项 #1（`docs/lessons-inbox.md`）：A2 重型 CI 专项拆出的首张轻量切块（`Backend native macOS` `test_host_resource_probes.py` 3 处 `AttributeError: 'types.SimpleNamespace' object has no attribute 'compositing'`）。

## 拆单前只读摸底结论

- 2026-12-26 在 `main` 实跑三组候选单测对比结果：
  - `test_host_resource_probes.py`：仅 3 项失败且全部同根因——第 355 行 `SimpleNamespace(person_render_id=None)` 缺少 `video_track_picture.py:29` 读取的 `compositing` / `layout` 字段；零环境抖动、零红灯交互争议、直接对应云端 `Backend native macOS` 3 处红叉，且无需 `baseline_known_failures_file`。
  - 另两组候选（`test_companion_commands_http.py` 实测 3 项失败含家庭空闲历史检查；`test_assistant_goal_source_delivery.py` 3 项涉及并发/追加生命周期）留待后续 A2 子单处理。

## 允许修改的文件目录

- `apps/api/tests/test_host_resource_probes.py`（仅对齐第 355 行过期夹具字段并补 1 条双向拦截回归断言，不削弱任何既有断言）
- `docs/specs/active/007-a2a-host-resource-probes-clip-fields.md`（完工后回填证据栏）

## 明确不做什么

- **严禁修改 `apps/api/app/` 下任何生产代码**（尤其是 `apps/api/app/media/video_track_picture.py` 与 `picture_preview.py`，禁止用 `getattr` 掩盖过期测试夹具）。
- 严禁修改 `apps/web/`、`apps/desktop/`、`apps/mobile/`、`AGENTS.md`、`GEMINI.md` 或任何其他测试文件。
- 不顺手处理 `test_companion_commands_http.py`、`test_assistant_goal_source_delivery.py` 或其他 A2 失败项。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 验收勾选清单

- [x] `uv run --directory apps/api --locked python -m pytest -q tests/test_host_resource_probes.py` 全绿（0 failed，含原 3 组 `test_canvas_pair_declares_one_actual_largest_cpu_frame` 与新增双向断言；宿主机 Agent Loop GATE 与云端 `Backend native macOS` 均实测通过，Codex 沙箱内因 macOS `sysctl` 受限仅通过定向 4 项）
- [x] `uv --directory apps/api tool run ruff==0.15.7 check .` 输出 `All checks passed!`
- [x] `corepack pnpm run check:docs` 通过
- [x] `git diff --name-only origin/main -- apps/api/app/ apps/web/ AGENTS.md` 输出为空
- [x] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。

- [x] `STATIC_WIRING_CONFIRMED`：本轮 HEAD 与 origin/main 均为 `516ef6b71e2530e3c22a0106d690a330804c463c`。夹具与 `app/montage.py` 的默认值一致（`compositing='replace', layout=None`）。`picture_resources` 经 `render_picture_count` 调用 `track_picture_spans`，缺轨时仍由 `needs_composition` 严格读取片段属性。生产代码无变更。
- [x] `RUNTIME_CALL_CONFIRMED`：Codex 沙箱内 pytest 定向验证 4 项通过（三组普通片段均保留原帧尺寸与预算断言，缺少视频轨道的 `overlay` 片段在同一资源计算入口抛出 `ValueError`）；宿主机 Agent Loop 门禁实跑整份 `tests/test_host_resource_probes.py` 通过（`exit 0`）；云端 CI `Backend native macOS`（Run `51949747112`）失败由 `5/367` 降至 `2/368`（`-3 / +0`，原 3 项画布失败消除，新增 `test_picture_resources_rejects_overlay_without_video_tracks` 通过）。
- [ ] `REAL_INTERACTION_CONFIRMED`：未验证，本单仅调用后端资源计算方法，未操作真实预览界面。
- [ ] `PERSISTED_EFFECT_CONFIRMED`：未验证，测试夹具在内存中构造，未写入或回读作品版本。
- [ ] `REAL_OUTPUT_CONFIRMED`：未验证，未生成、播放或导出预览视频。
- [ ] `END_TO_END_ACCEPTED`：未验收：已完成宿主机门禁整文件复验与云端 `Backend native macOS`（`5/367 → 2/368`）验证，但未涵盖真实端到端视频创作与成片导出流程。

### 验证命令与结果

```text
命令：
  1. uv run --directory apps/api --locked python -m pytest -q tests/test_host_resource_probes.py
  2. uv --directory apps/api tool run ruff==0.15.7 check .
  3. corepack pnpm run check:docs
  4. git diff --name-only origin/main -- apps/api/app/ apps/web/ AGENTS.md
结果：
  1. 47 failed, 100 passed, 5 errors。多处 psutil.boot_time() 调用 sysctl 被沙箱拒绝。
     另有子进程信息为空、临时文件缺失等报错，未逐项归因。沙箱外执行申请未获批准。
     同命令追加 -k 'canvas_pair_declares_one_actual_largest_cpu_frame or picture_resources_rejects_overlay_without_video_tracks' -v
     选中 4 项，退出码 0。整文件仍须在允许读取 macOS 系统资源的环境复验。
  2. All checks passed!（uv 使用临时目录和本机已缓存的 Ruff 0.15.7 离线运行）
  3. 检查通过，退出码 0。
  4. 输出为空。

宿主机 Agent Loop GATE 与云端 CI 复验结果（归档时补录）：
  - 宿主机 Agent Loop 门禁：pytest 整份 tests/test_host_resource_probes.py 通过（exit 0），Ruff 与 check:docs 全绿；跨引擎 Claude 只读 QA 输出 PASS WITH NOTES。
  - 云端 CI（PR #527，Run 51949747112，HEAD 6cd041e0）：
    - Backend native macOS：5/367 → 2/368（-3 / +0，3 项 test_canvas_pair_declares_one_actual_largest_cpu_frame 清零，新增 test_picture_resources_rejects_overlay_without_video_tracks 通过；余 2 项 test_source_task_render.py 为既有基线）；
    - Backend (1/4..4/4)：3/413、2/719、73/3020、68/3132（均 +0 新增失败）；
    - Backend lint / Desktop syntax / Docs check：全部通过；
    - Frontend：首跑 3 条、单重跑（Job 160627249502）2 条均为既有 CreationTaskWorkspace.test.tsx 5000ms 超时（:4321、:5050；原 :5713 重跑通过），本单未触碰 apps/web/。
```
