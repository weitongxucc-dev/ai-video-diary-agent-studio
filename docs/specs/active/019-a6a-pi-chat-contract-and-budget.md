# 施工单 019（A6a）— 作品主对话 Pi 契约补齐与预算预占修复

> 按 `docs/specs/_template.md` 填写。本单与 `020-a6b-agent-chat-ui.md` 并行施工，写入范围 100% 互斥；共享字段契约见下方「共享前后端契约」。

## 目标

- 要达成的用户/工程结果：基于 Pi 1.10.0 补齐主理人已确认的 A6 作品主对话栏所需的后端与运行时契约，包括「仅预览（`preview_only`）」程序硬约束、句中行内结构化引用有序持久化与 Pi 透传、流式最终回答明确阶段标记与双工具发现路径一致性，并按 `PRD.md §12.2` 修复整窗 `context_window` 费用预占误拦。
- 基线分支与提交：`main` @ `8370b0b5`
- Worktree / 负责引擎：`codex`（跨模块运行时、契约与费用账本）
- 跨会话质检：代码只读质检 `claude`（按 `.agents/roles/qa.md` 输出红黄牌三级裁决与两段式汇报）

## 关联 Issue 与权威依据

- 权威依据：[PRD.md §4.2](../../../PRD.md#42-对话与操作习惯)、[PRD.md §12.2](../../../PRD.md#122-自主制作的费用边界)、[A6 专项](../../design/agent-chat/README.md)（[输入器](../../design/agent-chat/composer.md)、[消息与阅读](../../design/agent-chat/conversation.md)、[结构化引用](../../design/agent-chat/references.md)、[执行状态](../../design/agent-chat/states.md)）、[系统架构 §3.14–§3.15](../../system-architecture.md#314-调用预算与失败语义)
- 关联 Issue：#494、#276、#520（预算预占误拦与运行状态真实性）

## 共享前后端契约（与 `020-a6b` 严格对齐）

1. **`execution_mode`（仅预览硬约束）**：
   - 请求体可选字段：`execution_mode: Literal["normal", "preview_only"] = "normal"`（未传默认为 `"normal"`，向后兼容）。
   - 轮次记录/投影回传该字段以便历史回读与恢复核对。
2. **`content_parts`（句中行内结构化引用有序分段）**：
   - 请求体可选字段：`content_parts: list[{"type": "text", "text": str} | {"type": "reference", "ref_index": int}] | None = None`。
   - `ref_index` 必须指向同次请求 `selected_references` 的合法索引（`0 <= ref_index < len(selected_references)`），越界或非法结构返回 `422` / `400` 校验错误。
   - 持久化保存并原样回读；纯文本 `message` 与 `selected_references` 保持向后兼容，未传 `content_parts` 时行为不变。
3. **`final_answer`（最终回答阶段标记）**：
   - 流式与持久化事件中，仅当 Pi 明确进入最终交付且无后续工具调用（如 `message_end` 且 `stopReason == "stop"`，或确认完结的 `agent_end`）时发出明确标记：`final_answer: true`（在 `message_end` / `agent_end` 事件对象及对应投影摘要中透出；绝不靠措辞猜测）。
   - 工具调用事件保持按 `toolCallId` 原位更新结构一致，同时覆盖 `codemode` 与 `tool_search`（Anthropic）两条工具发现路径。

## 4 项核心交付

1. **「仅预览（`preview_only`）」程序双保险**：
   - 在 `CreationTaskAssistantTurnRequest`（`apps/api/app/schemas.py`）及 `task_turn_routes.py`、`task_turn_use_case.py`、`conversation_routes.py`、`inputs.py`、`session.mjs`、`agent_tools/diary_tools.ts`（及 `agent_tools/diary/`）贯通 `execution_mode`。
   - 当 `execution_mode == "preview_only"` 时：① Pi 会话从 `activeTools` 剔除写入/采用/删除/执行提交类工具，仅保留只读查询与 `preview_*` 类工具；② 宿主工具调用/写入口在服务端复核 `execution_mode` 并硬拒绝任何写入操作，即使正文写着“直接换掉”也不得写入。
2. **句中行内结构化引用持久化与 Pi 透传**：
   - 校验并持久化 `content_parts` 到对话轮次记录（含追加输入 `inputs.py`），重开与历史回读保持精确顺序与 `ref_index`。
   - 组装发给 Pi 的上下文时，按有序 `content_parts` 附带各引用对象的精确身份、版本与区间信息，确保“把［对象A］换成［对象B］”顺序不颠倒、两项不互换。
3. **Pi 流式最终回答阶段标记与双发现路径一致**：
   - 更新 `apps/api/app/assistant/projection.py`（必要时联动 `host.mjs` 透传 `stopReason`），确保 `message_end`（`stopReason == "stop"` 且无待处理工具调用）或 `agent_end` 明确携带 `final_answer: true`，过渡说明、工具返回、空增量均不触发该标记。
   - 核验 `codemode` 与 `tool_search`（Anthropic）两条路径的工具事件经 `projection.py` 后均按 `toolCallId` 原位更新且字段结构一致。
4. **修复整窗费用预占误拦（按 `PRD.md §12.2`）**：
   - 检查并修改 `apps/api/agent_runtime/session.mjs`、`apps/api/agent_runtime/model-attempts.mjs`、`apps/api/app/assistant/model_budget.py`、`apps/api/app/config.py`。
   - 停止按模型完整 `context_window` 粗暴全额预占，改为基于本次实际输入规模（消息/上下文估算）与合理输出缓冲估算预占；
   - 默认无管理员显式额度配置时不以硬编码 $5（`5_000_000` micros）阻断合法请求；管理员显式配置限额时，继续执行原子核验、超额拦截与清晰可恢复错误提示。

## 允许修改的文件目录

- `apps/api/agent_runtime/session.mjs`
- `apps/api/agent_runtime/host.mjs`
- `apps/api/agent_runtime/input-delivery.mjs`
- `apps/api/agent_runtime/model-attempts.mjs`
- `apps/api/agent_runtime/tests/`
- `apps/api/agent_tools/diary_tools.ts`
- `apps/api/agent_tools/diary/`
- `apps/api/app/assistant/task_turn_use_case.py`
- `apps/api/app/assistant/task_turn_routes.py`
- `apps/api/app/assistant/conversation_routes.py`
- `apps/api/app/assistant/projection.py`
- `apps/api/app/assistant/references.py`
- `apps/api/app/assistant/inputs.py`
- `apps/api/app/assistant/model_budget.py`
- `apps/api/app/assistant/catalogue.py`
- `apps/api/app/assistant/model_context.py`
- `apps/api/app/schemas.py`
- `apps/api/app/config.py`
- `apps/api/app/conversation_repository.py`
- 对应后端与 Node SDK 桥测试文件（严禁新增高 `monkeypatch` 内部契约单测，使用真实仓储/路由/SDK 桥单测）

## 明确不做什么

- 不修改 `apps/web/`、`apps/desktop/`、`apps/mobile/`、`AGENTS.md` 或任何设计文档。
- 不碰 `004-r1b` 剪辑台旧文字解析器与 `edit_scope.py::clip_tail_blocker`。
- 不新增中文句式、关键词或正则意图匹配。
- 不弱化权限、版本 CAS、幂等或显式管理员额度校验。
- 不向 `main` 提交或合并，不推送远端；改动保留在独立子 Worktree 分支上等待审查。

## 验收勾选清单

- [ ] `execution_mode: "preview_only"` 双向验证通过：正例（文本要求“直接换掉”仍只可读取/预览，写工具被移除且服务端拒绝写入）；反例（`"normal"` 及缺省保持既有行为）。
- [ ] `content_parts` 双向验证通过：正例（有序多对象引用经真实仓储写入并回读顺序不变，越界 `ref_index` 被拒）；反例（未传 `content_parts` 的纯文本请求完全兼容）。
- [ ] `projection.py` 对 `final_answer: true` 的判定严格依据 Pi 阶段事实（过渡说明/工具返回/空增量不误标），且 `codemode` 与 `tool_search` 事件按 `toolCallId` 原位更新结构一致。
- [ ] 预算预占双向验证通过：长上下文旗舰模型正常短请求不被整窗预占或固定默认 $5 误拦；管理员显式配置小额度时仍原子拦截超额请求。
- [ ] 未越界修改非授权文件；未新增高 `monkeypatch` 内部契约单测。
- [ ] 已运行下方全部验证命令并如实记录结果与未验证项。

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。

- [ ] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：
- [ ] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：

### 验证命令与结果

注意：`apps/api/.venv/bin/pytest` 在迁移工作树可能失效，统一用 `.venv/bin/python -m pytest`；Ruff 从仓库根目录用 `uv --directory apps/api tool run ruff==0.15.7 check .`。

```bash
cd apps/api && node --test tests/test_installed_pi_sdk_resolver.mjs tests/test_assistant_sdk.mjs agent_runtime/tests/*.test.mjs
cd apps/api && .venv/bin/python -m pytest -q tests/test_model_budget.py tests/test_assistant_pi.py tests/test_assistant_trace.py tests/test_api_contract.py
uv --directory apps/api tool run ruff==0.15.7 check .
```
