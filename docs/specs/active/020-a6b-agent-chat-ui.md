# 施工单 020（A6b）— 作品主对话栏 A6 基准正式落地（apps/web）

> 按 `docs/specs/_template.md` 填写。本单与 `019-a6a-pi-chat-contract-and-budget.md` 并行施工，写入范围 100% 互斥；共享字段契约见下方「共享前后端契约」。

## 目标

- 要达成的用户/工程结果：以主理人已确认的 A6 对话栏基准为唯一设计依据，将作品主对话栏正式落地到 `apps/web`，完整对接真实宿主数据、权限、会话隔离、草稿保护与错误恢复，严禁引入原型假脚本、示例目录、假计时器或全局原型样式。
- 基线分支与提交：`main` @ `8370b0b5`
- Worktree / 负责引擎：`codex`（复杂组件重构、ProseMirror 编辑器与样式契约）
- 跨会话质检：代码只读质检 `claude`（按 `.agents/roles/qa.md`）；视觉走查 `antigravity`（对照 `docs/design/baselines/agent-chat/A6/` 与 `DESIGN.md`）

## 关联权威依据

- 主入口：[A6 专项总览](../../design/agent-chat/README.md)
- 分项规格：[组件复用与尺度](../../design/agent-chat/components.md)、[输入器](../../design/agent-chat/composer.md)、[消息与阅读](../../design/agent-chat/conversation.md)、[结构化引用](../../design/agent-chat/references.md)、[选择器与浮层](../../design/agent-chat/pickers.md)、[执行状态](../../design/agent-chat/states.md)、[验收](../../design/agent-chat/acceptance.md)
- 只读参考源码与视觉基准：`docs/design/prototypes/agent-chat/A6/`、`docs/design/baselines/agent-chat/A6/`（禁止直接 import 或复制整份 `app.jsx` / `style.css`）
- 产品与设计权威：[PRD.md §4.2](../../../PRD.md#42-对话与操作习惯)、[DESIGN.md](../../../DESIGN.md)

## 共享前后端契约（与 `019-a6a` 严格对齐）

1. **`execution_mode`**：请求体可选字段 `execution_mode?: "normal" | "preview_only"`（默认 `"normal"`）。仅当存在明确修改对象/选区时在对象旁提供键盘可达的「仅预览」提交入口，传 `"preview_only"`，不占默认工具栏。
2. **`content_parts`**：请求体可选字段 `content_parts?: Array<{ type: "text"; text: string } | { type: "reference"; ref_index: number }>`，`ref_index` 指向同次请求 `selected_references` 数组索引；向后兼容纯文本 `message` + `selected_references`（当后端返回 `content_parts` 时按序还原行内对象位置）。
3. **`final_answer`**：流式/持久化事件中 `final_answer === true` 表示 Pi 已确认进入最终回答阶段且无后续工具调用；仅在此时自动收起前置成功过程一次（用户手动展开、选中文本或焦点在详情内时保原位，缺标记保原序）。

## 5 项核心交付

1. **模块化拆分与样式预算达标**：
   - 在 `apps/web/src/components/agent-chat/` 下拆分清晰的模块化组件（编辑器、引用条与溢层、单行工具栏与模式滑轨、模型/容量浮层、单流轮次与过程折叠、队列与查找），由 `AssistantConversationPanel.tsx` 与 `useAssistantConversation.ts` 组装接入真实业务。
   - 严格通过 `apps/web/scripts/check-style-budget.mjs` 与 `modern-desktop-contract-check.mjs`，复用现有 `DESIGN.md` 语义 token 和 `apps/web/src/components/ui/` 基础控件（`Button`、`IconButton`、`Tooltip`、`InputGroup`、`Popover`、`DropdownMenu`、`ConversationMessage`、`ChainOfThought`）。
2. **A6 输入器与单行工具栏（317–600px 全宽单行不挤出）**：
   - 一层外边界 + 透明编辑区（无双框/独立光环），多行向上增高限高内部滚动；
   - 底部单行从左到右：`＋`（附件 / `@` 引用 / `/` 技能 / 剪辑设置）、当前制作模式下拉（浮层内三档渐变滑轨：`快捷 / Auto / 专业`，支持点击、拖动吸附、方向键、`Home/End`，无偏好默认 `Auto`，与思考强度解耦）、弹性留白、容量环+真实模型与思考强度整合入口（支持搜索、真实供应商分类、离散档位、目录失败重试与未知容量不伪装零）、语音输入、实心圆发送/停止。
3. **ProseMirror 结构化句中与顶部引用**：
   - 在 `apps/web/package.json`（及根目录 `pnpm-lock.yaml`）仅引入 A6 选定的轻量 ProseMirror 依赖（与 `docs/design/prototypes/agent-chat/A6/package.json` 一致：`prosemirror-commands`、`prosemirror-history`、`prosemirror-keymap`、`prosemirror-model`、`prosemirror-state`、`prosemirror-view`）。
   - 支持行内原子对象引用（`@` 检索插入、`/` 技能选择、`＋` 菜单、反向选区引用），正确处理中文 IME 合成（合成确认不误发送）、Enter 发送 / Shift+Enter 换行、撤销重做、多行粘贴、顶部紧凑引用条按可用宽度折叠 `+N`；失效引用阻止误发并保留输入与修复入口；提交序列化为有序 `content_parts` + `selected_references` + 兼容纯文本 `message`。
4. **「仅预览」、候选动作与衍生追问**：
   - 有明确选中对象/选区时在对象旁提供键盘可达的「仅预览」提交（`execution_mode: "preview_only"`），不占默认工具栏；
   - 候选镜头紧凑展示缩略图/名称/范围/差异，试看试听不重发不写入，采用前说明影响；
   - 回答末尾仅在有零额外模型调用的确定性衍生追问数据时渲染纯文字点击项（填入草稿换行追加，不自动发送，无数据则省略）。
5. **单流阅读、过程自动折叠、排队与查找**：
   - 用户右对齐轻气泡 + 助手左侧单阅读流，不逐条重复产品名/Logo/头像/时间戳/外框；
   - 流式正文按 `final_answer === true` 自动折叠一次前置成功过程（手动展开/选中/聚焦保持原位，待决定项与失败持续可见，缺标记保持原序）；
   - 回答结束后左下放复制（仅复制最终正文和可公开引用，排除过程）与右侧轨迹定位纯图标；
   - 输入器上沿紧贴可展开排队列表（撤回、行内「立即发送」仅提前原消息不夹带新草稿）；
   - 保留/升级「回到最新」防抢滚与当前对话范围搜索定位返回；严禁在普通界面透出任何工程语言。

## 允许修改的文件目录

- `apps/web/package.json`
- `pnpm-lock.yaml`（仅上述 6 个 ProseMirror 包变更）
- `apps/web/src/components/agent-chat/`（新建拆分模块及对应测试）
- `apps/web/src/components/AssistantConversationPanel.tsx`
- `apps/web/src/components/AssistantConversation.css`
- `apps/web/src/components/useAssistantConversation.ts`
- `apps/web/src/components/AssistantTurnExecutionRecord.tsx`
- `apps/web/src/components/AssistantContextUsage.tsx`
- `apps/web/src/components/TaskLlmConnectionPicker.tsx`
- `apps/web/src/components/useTaskLlmConnection.ts`
- `apps/web/src/components/ui/reference-chips.tsx`
- `apps/web/src/components/ui/reference-picker.tsx`
- `apps/web/src/components/ui/input-group.tsx`
- `apps/web/src/components/ui/conversation-message.tsx`
- `apps/web/src/components/ui/chain-of-thought.tsx`
- `apps/web/src/lib/api/assistant.ts`
- `apps/web/src/lib/api/creation-tasks.ts`
- `apps/web/src/lib/api/creation-transport.ts`（黄灯补充放行：仅限透传流式事件中的 `final_answer?: boolean` 明确布尔标记，不改无关解析逻辑）
- `apps/web/src/lib/api/__tests__/`（黄灯补充放行：仅限新增/更新上述 `final_answer` 透传单测）
- `apps/web/src/lib/types/assistant.ts`
- `apps/web/src/lib/types/creation-tasks.ts`
- `apps/web/scripts/style-budget.json`（仅登记必要新模块 CSS 并严守预算）
- `apps/web/src/components/__tests__/AssistantConversationPanel.test.tsx` 及新增 A6 单测文件
- `apps/web/src/components/__tests__/CreationTaskWorkspace.test.tsx`（黄灯补充放行：仅限将旧 `<textarea>` 的等待、输入、粘贴、读取辅助函数与断言迁移至 ProseMirror `contenteditable`，100% 保留原有业务断言，不得削弱覆盖）

## 明确不做什么

- 不修改 `apps/api/`、`apps/desktop/`、`apps/mobile/`、`AGENTS.md` 或任何权威/原型文档。
- 不把原型目录里的 `app.jsx`、`style.css`、`scenarios.js`、示例媒体或模拟计时器引入正式代码。
- 不新增“展开对话”演示按钮或第二排顶栏。
- 不改变既有会话隔离、权限核验、身份切换清草稿与本地成员边界。
- 暂不修改 `apps/web/src/components/CreationTaskWorkspace.tsx`；由 `AssistantConversationPanel` 对外暴露受控制作模式（`"simple" | "auto" | "pro"`）与轮次轨迹定位（`onOpenTurnTrace`）回调接口，无宿主传入时局部受控可用，宿主接线留待下一波剪辑台/轨迹施工。
- 黄灯补充放行修复 `apps/web/src/components/agent-chat/ComposerEditor.tsx`（第 36–45 行 `insertObject` 在 `start === 0` 或句首非折叠选区插入行内引用时只删不插的缺陷），需补对应单测确认不吞文字且正确插入引用节点。
- 不向 `main` 提交或合并，不推送远端；改动保留在独立子 Worktree 分支上等待审查。

## 验收勾选清单

- [ ] A6 模块已接入真实宿主状态、API 与现有基础控件，未引入原型脚本/假数据。
- [ ] ProseMirror 行内引用、中文 IME 合成保护、撤销重做、顶部 `+N` 折叠、失效项拦截与 `content_parts` 序列化均已通过测试。
- [ ] 317–600px 单行工具栏布局、三档模式滑轨、模型与容量浮层、浅深主题均对照 `DESIGN.md` 与 A6 基准实现。
- [ ] 「仅预览」提交（传 `execution_mode: "preview_only"`）、`final_answer` 自动折叠前置成功过程一次（手动展开保原位）、复制排除过程、排队列表与查找返回均已验证。
- [ ] `lint:web`（0 error）、`test:design-system`、`test:web-contract`、相关 Vitest 单测与 `build:web` 全部通过。
- [ ] 未越界修改非授权文件；如实列出未验证项（真实在线模型/真机 IME/桌面打包态/跨引擎视觉走查）。

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。

- [ ] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：
- [ ] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：

### 验证命令与结果

```bash
corepack pnpm run lint:web
corepack pnpm run test:design-system
corepack pnpm run test:web-contract
corepack pnpm --dir apps/web exec vitest run src/components/__tests__/AssistantConversationPanel.test.tsx
corepack pnpm run build:web
```
