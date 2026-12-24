# 施工单 004（R1）— 自然语言理解旁路彻底收敛

> 按 `docs/specs/_template.md` 填写。本单属于第 2 波，需在 001-R2 合回 `main` 后启动。

## 目标

- 要达成的用户/工程结果：彻底摘除自然语言编辑的正则、关键词与固定词表快路径，不留文本兜底开关；用户点击按钮/控件的手动编辑继续零模型确定性执行；工具内部权限、费用、版本、幂等与参数校验全部保留；凡通过对话框输入的自然语言请求，统一交由 Pi 模型理解与追问。
- 基线分支与提交：`main`（001-R2 合回后的最新提交）
- Worktree / 负责引擎：`codex`（核心状态机、跨模块改造）
- 跨会话质检：代码只读质检 `claude`（按 `.agents/roles/qa.md`）；对话与编辑表达走查 `antigravity`

## 关联 Issue

- WIL-28（双入口共享同一真实状态）、WIL-25、WIL-29、WIL-36（剪辑链路）、WIL-205（收尾编辑）

## 允许修改的文件目录

- `apps/api/app/creation/editing/command_compile.py`
- `apps/api/app/creation/editing/bound_commands.py`
- `apps/api/app/compound_edits.py`
- `apps/api/app/subtitle_style.py`
- `apps/api/app/audio_timeline.py`
- `apps/api/app/visual_effects.py`
- `apps/api/app/assistant/subtitle_completion.py`
- `apps/api/app/assistant/local_edit.py`
- `apps/api/app/assistant/local_edit_completion.py`
- `apps/api/app/creation/intent_use_case.py`
- `apps/api/app/assistant/home_plan_turn_use_case.py`
- `apps/api/app/assistant/turn.py`（仅 `subtitle_only` / `standalone_subtitle_context` 正则接线，第 2 波部分；第 1 波厂商门控已由 001-R2 处理）
- 上述文件对应的测试

## 明确不做什么

- 不删参数/权限/版本/幂等/费用校验：EditCompiler 类型化操作、`model_budget.py` 账本、任务授权、版本 CAS 全部保留。
- 不碰 `topics.py` / `subtitle_tracks.py` / `semantic_trim.py` 的模型调用（001-R2 专属）。
- 不新增任何中文句式、关键词或正则意图匹配。
- 不 commit / push，合并等待主控放行。

## 验收勾选清单

- [ ] 自然语言编辑统一由模型理解，正则/词表快路径退役（见旧路径退役核验）
- [ ] 手动控件编辑仍零模型调用（真实入口验证，不接受 mock 单测宣布完工）
- [ ] 复合/自然口语指令不再被正则拆错或直接拒收（真实对话走查）
- [ ] 权限/费用/版本/幂等/参数校验仍“拦得住且不误拦”（双向验证）
- [ ] 已运行施工单要求的验证命令（见验证命令）
- [ ] 若涉及 UI，已按 `DESIGN.md` 核对视觉、交互与文案

## 完工证据栏（按 6 级证据链如实填写）

- [ ] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：
- [ ] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：

### 旧路径退役核验（R1 专属）

- [ ] `rg` 确认 `local_edit.py`、`subtitle_completion.py`、`bound_commands.py`、`compound_edits.py`、`intent_use_case.py` 等不再有中文句式/关键词/正则意图匹配
- [ ] `home_plan_turn_use_case.py` 的 `save_only` 正则已移除
- [ ] `turn.py` 的 `subtitle_only` 正则接线已移除

### 验证命令与结果

```text
命令：corepack pnpm test:web-contract && corepack pnpm test:api && node --test scripts/yaohe.test.mjs
结果：（施工后填写）
```
