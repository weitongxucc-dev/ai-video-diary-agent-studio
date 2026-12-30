---
spec_id: 016-a2i-copy-and-schema-contract-alignment
baseline_ref: origin/main
executor_engine: claude
qa_engine: codex
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - apps/api/tests/test_assistant_media_preview_host.py
  - apps/api/tests/test_assistant_typed_tools.py
  - apps/api/tests/test_typography_observation.py
  - apps/api/tests/test_material_read_tools.py
  - apps/api/tests/test_assistant_business_continuation.py
  - apps/api/tests/test_assistant_edit_control_tools.py
  - apps/api/tests/test_pi_instruction_closure.py
  - apps/api/tests/test_agent_planning_contract.py
  - apps/api/tests/test_assistant_pi.py
  - docs/specs/active/016-a2i-copy-and-schema-contract-alignment.md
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
  - uv run --directory apps/api --locked python -m pytest -q tests/test_assistant_media_preview_host.py tests/test_assistant_typed_tools.py tests/test_typography_observation.py tests/test_material_read_tools.py tests/test_assistant_business_continuation.py tests/test_assistant_edit_control_tools.py tests/test_pi_instruction_closure.py tests/test_agent_planning_contract.py
  - uv run --directory apps/api --locked python -m pytest -q tests/test_assistant_pi.py::test_observation_job_is_an_actual_receipt_and_never_a_completed_visual_judgment tests/test_assistant_pi.py::test_output_observation_terminal_failure_never_claims_newly_arranged tests/test_assistant_pi.py::test_pi_stream_projects_only_text_and_safe_business_tool_status tests/test_assistant_pi.py::test_script_save_summary_does_not_invent_zero_sections_from_identity_only_result
  - uv --directory apps/api tool run ruff==0.15.7 check .
  - corepack pnpm run check:docs
---

# 施工单 016（A2i）— 对齐 21 条去工程词文案、紧凑 Schema 与工具目录契约测试（后端红叉 `56 → 35`）

> **状态：已合入并归档（PR #536，合并提交 `bc7a5bbe`）** — 分支 `weitongxucc-dev/016-a2i-copy-schema`，代码提交 `b2e949d1`。Tab 1 `claude` 施工（零生产代码改动、零削弱断言；中途经主控 `msg_b08e85c0315f` 批准 3 处补充对齐）→ 第 1 轮 Tab 2 `codex` 只读 QA 裁决 `BLOCK`（检出 `test_assistant_typed_tools.py:249` 缺少 `len(rate["anyOf"]) == 2`）→ Tab 1 就地补齐并收口文书 → 第 2 轮主控宿主机 4 项硬门禁全绿（`verify1` `201 passed in 84.30s` / `elapsed=96.42s`、`verify2` `7 passed in 0.12s` / `elapsed=6.53s`、`ruff` `0.18s`、`check:docs` `0.57s`）→ 第 2 轮 Tab 2 `codex` 只读审查 `PASS WITH NOTES`（0 阻断项，本归档已收口 `:250 → :249` 行号与第 2 轮门禁/复审状态）；云端 Run `52510822201` 中 **7/9 项全绿**（含 `CI/Frontend` 11m47s 一次直通、`CI/Backend native macOS` 排队超时重跑 Job `162455877579` 后 7m0s 全绿 `0/369`），后端 5 分片完整 JUnit 差分（对比 PR #535 Run `52502220707`）：`Backend native macOS` 保持 `0/369`、`Backend (1/4)` 保持 `0/416`、`Backend (2/4)` 保持 `0/719`、`Backend (3/4)` `24/3020 → 18/3020`（`-6 / +0`）、`Backend (4/4)` `32/3134 → 17/3134`（`-15 / +0`），总计 **`56/7658 → 35/7658`**（净降 `-21`，新增失败 `0`）。

> 本单是冲刺 `9/9` 全绿的**第 2 波**，**零生产代码改动、零削弱任何安全/脱敏/幂等/不虚报成功断言**，覆盖 9 个测试文件中的 **21 条**失败（云端实际分布 `Backend (3/4)` 6 条、`Backend (4/4)` 15 条；立项预估 `7 / 14`）。其中 16 条为早期去工程词文案润色后旧测试锁死老文案导致的漂移，5 条为 `typedEditSchema` 紧凑折叠（`schemas.ts:32-38`）与口播精剪工具注册（`catalogue.py:24`）后的正常契约演进。后端总失败数已从 `56/7658` 降至 **`35/7658`**（`Backend (3/4)` `24 → 18`，`Backend (4/4)` `32 → 17`），三大已绿分片保持 `0 failed`。

## 目标

- 要达成的用户/工程结果（9 个测试文件 / 21 条失败的精确纯测试对齐）：
  1. **`apps/api/tests/test_assistant_media_preview_host.py`（5 项，`Backend (4/4)`）**：
     - 对齐 `apps/api/app/assistant/projection.py:68-72` 去工程词文案：
       - `queued` / `running` 与 `test_run_task_turn_returns_media_job_without_restarting_model`：断言 `"正在准备预览"` 与 `"完成后可以查看并决定是否采用"`（保留不虚报预览完成的反例断言）；
       - `interrupted`：断言 `"素材处理未完成"`；
       - `succeeded`：断言 `"素材处理已完成"`（保留不宣称成片完成的反例断言）。
  2. **`apps/api/tests/test_assistant_typed_tools.py`（5 项，`Backend (4/4)`）**：
     - 第 25 行（1 项）：对齐 `projection.py:69` 断言 `"素材处理已完成"`（保留不宣称待处理预览或成片完成的反例断言）；
     - 第 247 行（1 项）与第 298 行（3 项）：对齐 `apps/api/agent_tools/diary/schemas.ts:32-38`（`typedEditSchema` 刻意经 `compactField` 剥离 `title`/`default`/`description` 并折叠 `$ref`，因此 `preview_typed_edit` 工具参数不含顶层 `$defs`，完整操作级 `$defs` 归属 `read_task_edit_capabilities` / `operationEditCapabilities`）。
       - 第 247 行改为核对 `schema["properties"]["playback_rate"]` 保留真实数值约束（`anyOf` 含 `number` 上下界与 `null`，已剥离 `title`/`default`）且 `"$defs" not in schema`；
       - 第 298 行改为核对 `"$defs" not in seen["parameters"]` 且 `audio_edit` / `effects` 字段保持 `object` 声明（完全保留 `CreationTaskExactEditRequest.model_validate`、HTTP POST body 与 `"尚未应用修改"` 等全部核心契约断言）。
  3. **`apps/api/tests/test_typography_observation.py`（2 项，`Backend (4/4)`）**：
     - 第 154 行对齐 `projection.py:85` 与字体观察去工程词文案：`False` 断言 `"所选字体无法显示部分文字。"`、`True` 断言 `"这次字体查询未完成。"`（保留不覆盖同轮成片观察的断言）。
  4. **`apps/api/tests/test_material_read_tools.py`（1 项，`Backend (4/4)`）**：
     - 第 310 行对齐 `AGENTS.md` 去工程词要求（`projection.py` 返回 `"已查看素材库，共 151 条素材。"`，移除英文缩写 `OCR`），改为断言 `"151" in summary`、`"OCR" not in summary`、`"就绪" not in summary`（保留下一行失败不冒称成功断言）。
  5. **`apps/api/tests/test_assistant_business_continuation.py`（1 项，`Backend (4/4)`）**：
     - 第 114 行对齐当前去工程词草稿保存文案 `"修改已保存到草稿，可撤销。"`。
  6. **`apps/api/tests/test_assistant_edit_control_tools.py`（1 项，`Backend (3/4)`）**：
     - 第 271 行对齐 `transport.ts` 5xx 服务异常文案 `"这一步因服务异常中止。"`；第 272 行对齐 `1b6d7547` 后的 5xx 契约（`AGENTS.md` 架构红线 #3：不得把 5xx 包装为 `unknown`）：`transport.ts:403-409` 输出 `error: "server_error"`（不含 `submission_effect`），再由 `runtime.ts:73` 为 `BusinessRequestError` 补写 `submission_effect: "rejected"`（`test_assistant_business_failure_receipts.py:136-137,146,158-161` 锁定 transport 输出 `server_error` 且无 `submission_effect`；主控 2026-12-29 批准），断言 `failure["error"] == "server_error"` 且 `failure["submission_effect"] == "rejected"`，完整保留 `not out["steps"][0]["ok"] and not out["steps"][1]["ok"]` 与 `len(posts(out)) == 1` 不重放断言。
  7. **`apps/api/tests/test_pi_instruction_closure.py`（1 项，`Backend (3/4)`）**：
     - 第 305 行对齐 `projection.py:80-81` 与 `AGENTS.md` 红线 #4（严禁普通界面暴露 `DEVICE_CPU_RENDER_BYTES_PER_PIXEL` 工程变量名），改为断言 `summary == "这台电脑还没准备好，导出没有开始。"` 且 `"DEVICE_CPU_RENDER_BYTES_PER_PIXEL" not in summary`、`"/private/" not in summary`、`"secret-token" not in summary`。
  8. **`apps/api/tests/test_agent_planning_contract.py`（1 项，`Backend (4/4)`）**：
     - 第 12 行对齐 `apps/api/app/assistant/catalogue.py:24`（`dcc933af` 引入口播精剪后 `task_edit` 头部为 `("run_semantic_trim", "build_compact_speech_document", "record_input_understanding", ...)`），改为断言 `ASSISTANT_BUSINESS_TOOLS["task_edit"][:3] == ("run_semantic_trim", "build_compact_speech_document", "record_input_understanding")`，保留其余跨阶段工具与隔离断言零改动。
  9. **`apps/api/tests/test_assistant_pi.py`（仅以下 4 条目标，`Backend (3/4)`）**：
     - 第 410 行：对齐 `label: "查看当前作品"`、`activity_label: "正在查看当前作品"`；同函数 `test_pi_stream_projects_only_text_and_safe_business_tool_status` 的 `ended` 事件同步对齐 `label: "查看当前作品"`、`activity_label: "这一步已完成"`、`summary: "已查看当前作品和选中的内容。"`（对齐 `catalogue.py:98` 与 `projection.py:186,727`；主控 2026-12-29 批准）；
     - 第 542 行：对齐 `"已按你的要求采用文案，尚未生成成片。"`；同函数第 544 行失败分支旧文案 `"这一步没有完成"` 同步对齐 `projection.py:90` 的 `"这一步没完成。"`（主控 2026-12-29 批准）；
     - 第 827 行：对齐 `projection.py:67` `"成片检查已安排，还没有结果。"`（保留不宣称视觉检查通过的反例断言）；
     - 第 857 行：对齐 `projection.py:64` `stale` 分支 `"之前的检查不再适用，请重新检查当前成片。"`（保留不冒称新安排的反例断言）。
     - **严禁触碰** `test_assistant_pi.py` 中无关的 `test_background_goal_turn_persists_the_same_finite_compaction_diagnostic`（留待第 4 波单独核实）。
- 基线分支与提交：立项快照 `main` @ `197e17a3`（docs: 归档 015-A2h（PR #535）并更新经验账本）；工作树实跑与门禁基线以 Frontmatter 的 `baseline_ref: origin/main` 解析结果为准。
- Worktree / 执行方式：`agy` + Orca 原生编排（轻量纯测试单，按 `AGENTS.md` §10 由 Tab 1 `claude` 施工 + 主控宿主机执行 4 条硬门禁并同步证据口径 + Tab 2 `codex` 只读审查 + 连续 2 轮 `BLOCK` 主控介入仲裁，人工审批闸口后合并）。纯测试调整，无需视觉走查。

## 关联 Issue

- 经验账本 `docs/lessons-inbox.md`（`2026-12-25 / 主干 CI 历史欠账`）：冲刺 `9/9` 全绿第 2 波（`56 → 35`）。

## 拆单前只读摸底结论

- 2026-12-29 基于 PR #535 Run `52502220707` JUnit XML 与本机实测：
  1. 本机运行上述 2 条 pytest 验证命令（8 整文件 + 4 精确节点），结果：`21 failed, 187 passed in 69.09s`，与云端失败完全一一对应。
  2. 已逐一核实 `apps/api/app/assistant/projection.py:61-89`、`apps/api/app/assistant/catalogue.py:24`（引入自 `dcc933af`）与 `apps/api/agent_tools/diary/schemas.ts:11-38`（`typedEditSchema` 刻意折叠 `$ref` 与剥离元数据字段），全部 21 项均属正常产品演进与去工程词后的旧断言漂移，零生产缺陷。
  3. 同步修正 `test_pi_instruction_closure.py:305` 与 `test_material_read_tools.py:310` 中与 `AGENTS.md` 红线 #4 冲突的旧断言（改为负向验证工程变量名/`OCR` 不泄露给普通用户）。

## 允许修改的文件目录

- `apps/api/tests/test_assistant_media_preview_host.py`
- `apps/api/tests/test_assistant_typed_tools.py`
- `apps/api/tests/test_typography_observation.py`
- `apps/api/tests/test_material_read_tools.py`
- `apps/api/tests/test_assistant_business_continuation.py`
- `apps/api/tests/test_assistant_edit_control_tools.py`
- `apps/api/tests/test_pi_instruction_closure.py`
- `apps/api/tests/test_agent_planning_contract.py`
- `apps/api/tests/test_assistant_pi.py`
- `docs/specs/active/016-a2i-copy-and-schema-contract-alignment.md`（完工后回填验收勾选与证据栏）

## 明确不做什么

- 严禁修改 `apps/api/app/`、`apps/api/agent_tools/`、`apps/api/agent_runtime/`、`apps/web/`、`apps/desktop/`、`apps/mobile/`、`AGENTS.md`、`GEMINI.md`、`docs/archive/`。
- 严禁触碰 `test_assistant_pi.py` 中与本单无关的 `test_background_goal_turn_persists_the_same_finite_compaction_diagnostic` 或任何其他未列入目标的用例。
- 严禁削弱、跳过或删除任何反例断言、权限断言、脱敏断言、幂等不重放断言或“不虚报成功”断言。
- 若对齐过程中暴露任何非上述根因的独立失败，立刻停止修改该条断言并如实上报主控。
- 未经主理人拍板不合并 `main`、不主动推送远端。

## 验收勾选清单

- [x] 第 1 条 `pytest` 命令（8 个完整测试文件）全绿（`0 failed`）
- [x] 第 2 条精确节点 `pytest` 命令（`test_assistant_pi.py` 4 个目标函数）全绿（`0 failed`）
- [x] `uv --directory apps/api tool run ruff==0.15.7 check .` 输出 `All checks passed!`
- [x] `corepack pnpm run check:docs` 通过
- [x] `git diff --name-only origin/main -- apps/api/app/ apps/api/agent_tools/ apps/api/agent_runtime/ apps/web/ apps/desktop/ apps/mobile/ AGENTS.md GEMINI.md docs/archive/` 输出为空
- [x] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。第 2 轮主控宿主机 4 项硬门禁、Tab 2 只读复审（`PASS WITH NOTES`）与云端 CI 5 分片 JUnit 差分（`56/7658 → 35/7658`，`-21 / +0`）均已完成；PR #536 已合入 `main`（`bc7a5bbe`）。

- [x] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：9 个测试文件 21 条目标断言逐项对齐现行生产文案与契约（`projection.py:61-90` 媒体状态/字体/素材/导出文案、`catalogue.py:24,98` 工具目录与标签、`schemas.ts:11-38` 紧凑 Schema、`transport.ts:403-409` + `test_assistant_business_failure_receipts.py:136-137,146,158-161` 输出 `server_error`（无 `submission_effect`）且由 `runtime.ts:73` 补写 `submission_effect: "rejected"`、`result_projection.py`）；零生产代码改动，受保护路径 `git diff --name-only origin/main` 为空；经主控 2026-12-29 绿灯批准同步 3 处补充对齐：`test_assistant_edit_control_tools.py:272` 5xx 契约 `server_error`/`rejected`、`test_assistant_pi.py:544` 失败分支 `这一步没完成。`、`test_pi_stream_projects_only_text_and_safe_business_tool_status` 的 ended 事件（`查看当前作品` / `这一步已完成` / `已查看当前作品和选中的内容。`）；第 2 轮按 Tab 2 首轮 QA 裁决在 `test_assistant_typed_tools.py:249` 补 `assert len(rate["anyOf"]) == 2`，防止 `anyOf` 多出无界或非数值分支仍误通过（Tab 2 第 2 轮内存实证正常与倒序放行，额外无界 `number`/`string`/缺 `null` 在 `:249` 拦截，缺上界在 `:255` 拦截）。
- [x] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：第 1 轮施工方本地自检实跑施工单 4 条 `verify_commands`（verify 1 `201 passed in 43.93s`、verify 2 `7 passed in 0.10s`、ruff `All checks passed!`、check:docs `[check-docs] 检查通过 ✓`）；第 1 轮主控宿主机 4 项硬门禁实测（均 `exit=0`）：verify1 `201 passed in 50.04s`（`elapsed=54.28s`）、verify2 `7 passed in 0.07s`（`elapsed=3.58s`）、ruff `All checks passed!`（`elapsed=0.13s`）、check:docs `[check-docs] 检查通过 ✓`（`elapsed=0.33s`）；第 2 轮返工后施工方本地自检：`test_assistant_typed_tools.py` `60 passed in 20.75s`（`elapsed=28.16s`，`exit=0`）、ruff `All checks passed!`（`elapsed=0.59s`，`exit=0`）、check:docs `[check-docs] 检查通过 ✓`（`exit=0`）；第 2 轮主控宿主机 4 项硬门禁复跑实测（均 `exit=0`）：verify1 `201 passed in 84.30s (0:01:24)`（`elapsed=96.42s`）、verify2 `7 passed in 0.12s`（`elapsed=6.53s`）、ruff `All checks passed!`（`elapsed=0.18s`）、check:docs `[check-docs] 检查通过 ✓`（`elapsed=0.57s`）；云端 Run `52510822201` 全部 9 项完成（`7/9` 绿灯，`Backend (3/4)` `24 → 18`、`Backend (4/4)` `32 → 17`，总计 `56/7658 → 35/7658`，`-21 / +0`）；其中测试直接调用真实 Python 投影/宿主函数与 Node/QuickJS 工具夹具（HTTP 为合成夹具）。
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据（纯测试对齐，未做桌面/手机真人交互）：未验证，纯测试对齐，未做桌面/手机真人交互。
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据（仅离线测试对齐，无生产持久化变更）：未验证，仅离线测试对齐，无生产持久化变更。
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据（纯测试对齐，无真实端到端产物）：未验证，纯测试对齐，无真实端到端产物。
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：云端 CI 5 分片 JUnit 差分已实证 `56/7658 → 35/7658`（`-21 / +0`）且 PR #536 已合入 `main`（`bc7a5bbe`）；但本单属纯离线测试对齐，未做真实桌面/手机端到端交互与导出验收，故此项保持未勾选。

### 验证命令与结果

```text
# 第 1 轮主控宿主机 4 项硬门禁实测（主控回传，均 exit=0）
1) verify1（8 个测试文件）：201 passed in 50.04s（elapsed=54.28s）
2) verify2（test_assistant_pi.py 4 个精确节点）：7 passed in 0.07s（elapsed=3.58s）
3) uv --directory apps/api tool run ruff==0.15.7 check .：All checks passed!（elapsed=0.13s）
4) corepack pnpm run check:docs：[check-docs] 检查通过 ✓（elapsed=0.33s）

# 第 1 轮施工方本地自检（历史记录）
1) verify1（8 个测试文件）：201 passed in 43.93s
2) verify2（4 个精确节点）：7 passed in 0.10s
3) ruff：All checks passed!
4) check:docs：[check-docs] 检查通过 ✓

# 第 2 轮返工后施工方本地自检（历史记录）
1) uv run --directory apps/api --locked python -m pytest -q tests/test_assistant_typed_tools.py
   60 passed in 20.75s（elapsed=28.16s，exit=0）
2) uv --directory apps/api tool run ruff==0.15.7 check .
   All checks passed!（elapsed=0.59s，exit=0）
3) corepack pnpm run check:docs
   [check-docs] 检查通过 ✓（回填前自检 elapsed=0.86s，exit=0；回填施工单后最终复跑 exit=0）

# 第 2 轮主控宿主机 4 项硬门禁实测（均 exit=0，受保护路径与未跟踪文件均空）
1) verify1（8 个测试文件）：201 passed in 84.30s (0:01:24)（elapsed=96.42s）
2) verify2（test_assistant_pi.py 4 个精确节点）：7 passed in 0.12s（elapsed=6.53s）
3) uv --directory apps/api tool run ruff==0.15.7 check .：All checks passed!（elapsed=0.18s）
4) corepack pnpm run check:docs：[check-docs] 检查通过 ✓（elapsed=0.57s）

# 云端 CI Run 52510822201（PR #536，7/9 绿灯，对比 PR #535 基线 56/7658）
- CI/Frontend: pass (11m47s)
- CI/Backend lint: pass (9s)
- CI/Desktop syntax: pass (6s)
- CI/Docs check: pass (7s)
- CI/Backend native macOS: 首次排队 15m01s cancelled (steps: [])，单重跑 Job 162455877579 后 pass (7m0s, 0/369)
- CI/Backend (1/4): pass (9m39s, 0/416)
- CI/Backend (2/4): pass (12m17s, 0/719)
- CI/Backend (3/4): 24/3020 -> 18/3020 (elim=6, added=0)
- CI/Backend (4/4): 32/3134 -> 17/3134 (elim=15, added=0)
- 合计: 7658 -> 7658 | fails 56 -> 35 (elim=21, added=0)
```
