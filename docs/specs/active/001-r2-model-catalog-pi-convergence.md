# 施工单 001（R2）— 模型目录与手写调用收敛到 Pi

> 按 `docs/specs/_template.md` 填写。本单属于第 1 波，与 002、003 并行。

## 目标

- 要达成的用户/工程结果：内置厂商、型号与价格以本机 Pi 1.10.0 目录为唯一真相源，删除前后端各自硬编码的矛盾型号清单，并把四处手写 HTTP 模型调用统一走 Pi/pi-ai；保留用户/管理员手动添加“自定义/聚合中转/本地连接”的高级入口，权限、费用预占账本与跨平台仍受控。
- 基线分支与提交：`main` @ `f39eeae2`（docs: streamline governance for multi-worktree Orca workflow）
- Worktree / 负责引擎：`codex`（核心架构、跨模块改造）
- 跨会话质检：代码只读质检 `claude`（按 `.agents/roles/qa.md`）；设置页与模型选择视觉走查 `antigravity`

## 关联 Issue

- WIL-142（模型/费用/预算对账）、WIL-10、WIL-23（对话模型连接入口）；主线“对话台 + 剪辑台 → 第一条视频完整闭环”的模型一致性与费用前提。

## 允许修改的文件目录

- `apps/api/app/topics.py`（仅收敛 `OpenAICompatibleCreationTaskTopicGenerator` / `OpenAICompatibleCreationTaskScriptGenerator` 的手写 httpx 调用）
- `apps/api/app/subtitle_tracks.py`（字幕翻译手写 httpx 客户端）
- `apps/api/app/creation/skills/semantic_trim.py`（口播精剪手写 httpx 客户端）
- `apps/api/app/assistant/provider_catalog.py`（24 家内置厂商硬编码目录）
- `apps/api/app/assistant/pi_model_catalog.py`（`protocol → api` 映射依赖硬编码 `provider_spec`，改为从 Pi 快照推导）
- `apps/api/app/assistant/runtime_checks.py`（`PI_SDK_VERSION = "1.10.0"` 硬编码，收敛为单一版本来源）
- `apps/api/app/assistant/model_budget.py`（仅 `_PROVIDER_RESPONSE_MODEL_ALIASES` 硬编码别名；账本/预占机制本身保留）
- `apps/api/app/assistant/turn.py`（第 1 波部分：`lmstudio` 分支与 `("deepseek","minimax")` 厂商名单门控；`subtitle_only` 正则接线留给 004-R1）
- `apps/web/src/lib/llm-providers.ts`（前端预设硬编码型号清单）
- 上述文件对应的后端测试，以及 `apps/web/src/components/__tests__/LlmProviderFields.test.tsx`

## 明确不做什么

- 不修改上述清单之外的文件，尤其 `subtitle_completion.py`、`local_edit.py`、`compound_edits.py` 等 004-R1 专属文件。
- 不删除 `topics.py` 中旧 Episode 生成器（自主选题冻结区），仅收敛新建 CreationTask 生成器的模型调用。
- 不删除 Pi 会话主路径 `apps/api/agent_runtime/session.mjs`、`apps/api/agent_runtime/pi-model-catalog.mjs` 的现有能力。
- 不处理 Windows 跨平台（Y1 留待 Windows 里程碑）。
- 不 commit / push，合并等待主控放行。

## 验收勾选清单

- [ ] 内置目录唯一来自 Pi 1.10.0，前后端不再各写一套型号/价格清单（真实入口验证，不接受 mock 单测宣布完工）
- [ ] 选题/文案/字幕翻译/口播精剪的模型调用统一经 Pi/pi-ai，四处手写 httpx 客户端退役（见旧路径退役核验）
- [ ] 权限、费用预占账本、模型一致性在替换后仍受控（按 `model_budget.py` 账本核对）
- [ ] “自定义/聚合中转/本地连接”高级入口仍可新增（双向验证：内置目录干净 + 自定义仍可用）
- [ ] 设置页模型选择与后端实际调用模型一致（真实连接走查）
- [ ] 未越界修改非授权文件
- [ ] 未硬编码示例数据或把示例句当规则
- [ ] 已运行施工单要求的验证命令（见验证命令）
- [ ] 未验证项与剩余风险已明确写出
- [ ] 若涉及 UI，已按 `DESIGN.md` 核对视觉、交互与文案

## 完工证据栏（按 6 级证据链如实填写）

- [ ] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：
- [ ] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：

### 旧路径退役核验（R2 专属）

- [ ] 四处手写 httpx 客户端的静态引用已清零（`rg` 无遗留 import 与调用）
- [ ] 前端硬编码型号清单已由 Pi 目录数据替换，无残留 `gpt-5.4` / `gpt-6.3-astra` / `qwen4-max` 等矛盾写死值
- [ ] `_PROVIDER_RESPONSE_MODEL_ALIASES` 不再硬编码，改为 Pi 能力或业务账本单一来源

### 验证命令与结果

```text
命令：corepack pnpm test:web && corepack pnpm test:api
结果：（施工后填写）
```
