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

- [x] A6 模块已接入真实宿主状态、API 与现有基础控件，未引入原型脚本/假数据。
- [x] ProseMirror 行内引用、中文 IME 合成保护、撤销重做、顶部 `+N` 折叠、失效项拦截与 `content_parts` 序列化均已通过测试。
- [x] 317–600px 单行工具栏布局、三档模式滑轨、模型与容量浮层、浅深主题均对照 `DESIGN.md` 与 A6 基准实现。
- [x] 「仅预览」提交（传 `execution_mode: "preview_only"`）、`final_answer` 自动折叠前置成功过程一次（手动展开保原位）、复制排除过程、排队列表与查找返回均已验证。
- [x] `lint:web`（0 error）、`test:design-system`、`test:web-contract`、相关 Vitest 单测与 `build:web` 全部通过。
- [x] 未越界修改非授权文件；如实列出未验证项（真实在线模型/真机 IME/桌面打包态/跨引擎视觉走查）。

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。

- [x] `STATIC_WIRING_CONFIRMED`　作品面板按工作区、成员、作品和会话恢复编辑器，发送时由会话与请求双标识绑定内容，任务、素材和排队请求复用原有提交路径。流式和历史事件只认显式布尔阶段标记。候选使用原有预览媒体、复核采用及宿主撤销入口。收尾修复让句首和句中的插入走同一笔编辑事务，引用占一个文档位置，光标落在引用之后。
- [ ] `RUNTIME_CALL_CONFIRMED`　未验证真实服务调用。Vitest 覆盖前端请求体、跨请求隔离和模拟流式响应，未联调 019 的接收、回传和预览只读保护。
- [ ] `REAL_INTERACTION_CONFIRMED`　工作台测试在 jsdom 中运行。正式客户端、真机中文输入法、麦克风与读屏未验证。隔离组件只检查了几何与键盘，跨引擎复审及整屏视觉走查待主控执行。
- [ ] `PERSISTED_EFFECT_CONFIRMED`　未验证真实草稿跨重启、队列回读、权限变化、旧版回查与采用后撤销。句中位置只在当前浏览器会话缓存，对象须与宿主回读的身份和版本一致，历史行内位置依赖后端回传。
- [ ] `REAL_OUTPUT_CONFIRMED`　未连接真实媒体生成服务，未核验播放、导出及成片。
- [ ] `END_TO_END_ACCEPTED`　未验收。真实在线模型、费用、桌面打包态、跨平台真机与跨引擎视觉走查均待后续核验。

### 补充放行与交接

- 实际派工基线为 `origin/main@9f64f19c`，分支 `weitongxucc-dev/020-a6b-chat-ui`。黄灯申请 `msg_c958648e40ab` 经 `msg_d752846211a1` 批准，仅在 `apps/web/src/lib/api/creation-transport.ts` 重建两种文本事件时透传布尔 `final_answer`，对应测试为 `apps/web/src/lib/api/__tests__/creation-transport-final.test.ts`。
- 主理人已于 `7765a569` 补充放行 `apps/web/src/components/__tests__/CreationTaskWorkspace.test.tsx` 对话输入迁移，以及 `apps/web/src/components/agent-chat/ComposerEditor.tsx` 的 `insertObject` 修复与同目录 `ComposerEditor.test.tsx` 回归用例。收尾从本分支 `ae5d7df6` 开始，未合并主分支。
- 工作台测试等待成员与会话就绪后的可编辑节点，通过粘贴事件录入，替换已有草稿时先全选，按完整文本核对结果。独立入口保留原生输入框及原值断言。未移除业务用例、变更超时或改动宿主。
- 未修改 `CreationTaskWorkspace.tsx`。面板提供 `productionMode`、`onProductionModeChange` 与 `onOpenTurnTrace`，缺少宿主时由对话栏保留本作品模式、打开本轮轨迹。剪辑视图接管与外部轨迹定位留给下波接线。附件服从原有宿主权限，作品对话仅可选已有资料。追问仅使用可选的 `follow_up_questions`，缺数据时不生成。
- 以上清单的勾选仅表示前端接线、组件及模拟契约检查。基准原件完整性校验 50 项通过。隔离 Chrome 组件使用正式工具栏、编辑器与测试目录和容量数据，浅深两种主题、空闲和运行两种状态逐像素测量 317–600 px，共 1,136 组，未发现按钮跨行或水平溢出。实测三档键盘选择、换行及撤销重做，未据此判定整屏视觉通过。

### 验证命令与结果

前一轮冻结安装、原型原件校验（50 项）和相关 11 个测试文件（529 项）通过。以下单列本轮收尾，未使用临时配置、过滤器或内存转换。

```bash
corepack pnpm --dir apps/web exec vitest run src/components/__tests__/CreationTaskWorkspace.test.tsx
corepack pnpm --dir apps/web exec vitest run src/components/__tests__/AssistantConversationPanel.test.tsx
corepack pnpm --dir apps/web exec vitest run src/components/agent-chat
corepack pnpm run lint:web
corepack pnpm run test:design-system
corepack pnpm run test:web-contract
corepack pnpm run build:web
corepack pnpm run check:docs
```

- `CreationTaskWorkspace.test.tsx` 最终全量 355/355 通过，0 失败、0 跳过，用时 385.74 秒。此前两次默认环境全量分别为 347 通过、8 失败（6 超时、2 断言失败）和 350 通过、5 失败（3 超时、2 断言失败）。首轮失败的 8 项单独复查均通过。最后一次只在运行工作台测试的子进程设置 `NODE_OPTIONS='--max-semi-space-size=32 --max-old-space-size=1536'`，未调整超时或仓库配置。机器负载也有变化，默认环境稳定性仍待复核。
- `AssistantConversationPanel.test.tsx` 全量 327/327 通过，0 失败、0 跳过。
- `agent-chat` 共 4 个文件，15 项通过，0 失败。修复前新增 7 项中 5 项失败，修复后均通过，覆盖空稿、段首、正反向句首选区、句中插入及两处 `@` 替换。逐项核对引用节点、对象身份、正文、序列化顺序与光标位置。
- 设计系统 2 项通过，含桌面契约和样式预算。Web 契约 2 项通过，含工作流和工作台静态检查。
- 三组最终全量共 697 项通过，0 失败、0 跳过。jsdom 报告媒体暂停及加载方法未实现，未据此判定真实播放通过。
- ESLint 0 错误、65 警告。Web 生产构建成功，静态页面生成 15/15。文档校验和差异空白检查通过。
