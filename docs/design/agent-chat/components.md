# A6 组件复用与尺度

[整屏](../baselines/agent-chat/A6/workspace.png) · [原型源码](../prototypes/agent-chat/A6/) · [全局组件](../components.md) · [复测入口](acceptance.md)

## 按状态查看原件

| 回答与追问 | 编辑与引用 | 选择与执行 | 历史与恢复 |
| --- | --- | --- | --- |
| [默认回答](../baselines/agent-chat/A6/default.png) · [追问草稿](../baselines/agent-chat/A6/follow.png) | [句中搜索](../baselines/agent-chat/A6/filter.png) · [双对象](../baselines/agent-chat/A6/inline.png) | [常规浮层](../baselines/agent-chat/A6/picker-451.png) · [窄浮层](../baselines/agent-chat/A6/picker-317.png) | [轮次检索](../baselines/agent-chat/A6/directory.png) · [回查旧版](../baselines/agent-chat/A6/history-version.png) |
| [整屏与细节对照](../baselines/agent-chat/A6/对照.png) | [窄栏聚合](../baselines/agent-chat/A6/compact-draft.png) · [深色引用](../baselines/agent-chat/A6/draft-dark.png) | [深色浮层](../baselines/agent-chat/A6/night.png) · [运行](../baselines/agent-chat/A6/running.png) | [附件失效](../baselines/agent-chat/A6/offline-file.png) |

## 复用顺序

1. 先从[作品对话入口](../../../apps/web/src/components/AssistantConversationPanel.tsx)和[会话状态](../../../apps/web/src/components/useAssistantConversation.ts)查调用方。跨入口检查[首页输入器](../../../apps/web/src/components/HomeCommandComposer.tsx)与[作品会话](../../../apps/web/src/components/creation-task/TaskConversation.tsx)。共享外观和键盘行为，各自保留提交对象与权限。
2. 先复用表中已有组件。宿主确认有能力缺口才补适配。A6 源码中引用示例目录、计时器、会话缓存和假媒体的部分只留在原型。组件只接收当前对象、状态和事件回调，不自行决定写入、费用或授权。
3. 按[验收表](acceptance.md)复测原任务和已有消费者。先在对话台验证特有组合，第二个使用方确有相同语义时再下沉公共层。

## 可直接沿用的项目基础

| 用途 | 已有入口 | 沿用与补齐 | 复测 |
| --- | --- | --- | --- |
| 发送、复制、轨迹和试听 | [Button](../../../apps/web/src/components/ui/button.tsx)、[IconButton](../../../apps/web/src/components/ui/icon-button.tsx)、[Tooltip](../../../apps/web/src/components/ui/tooltip.tsx) | 接收名称、状态、禁用原因与动作。纯图标保留辅助名称，复制结果可感知 | review、verify |
| 输入外壳与搜索头 | [InputGroup](../../../apps/web/src/components/ui/input-group.tsx) | 共用边界、聚焦和错误关联。搜索保留原生输入，正文另适配结构化编辑，普通文本框不能保存句中对象 | controls-test、verify |
| 菜单与锚定浮层 | [Popover](../../../apps/web/src/components/ui/popover.tsx)、[菜单](../../../apps/web/src/components/ui/dropdown-menu.tsx) | 沿用定位、关闭与焦点。复用搜索头和列表行，模型、素材、技能各自提供权威目录与选中行为 | controls-test、fit |
| 用户消息与公开步骤 | [ConversationMessage](../../../apps/web/src/components/ui/conversation-message.tsx)、[ChainOfThought](../../../apps/web/src/components/ui/chain-of-thought.tsx) | 区分长消息截断与成功过程收起。沿用现有 Markdown 渲染，工具按身份更新。折叠只放公开信息 | verify、review |

## 从样板提取的组合

| 组合与潜在使用方 | A6 可阅读源码 | 宿主提供的数据和动作 | 复测 |
| --- | --- | --- | --- |
| 对话编辑器与命令补全。作品、管理态呼出输入器 | [Editor、Body、Library](../prototypes/agent-chat/A6/Editor.jsx) | 输入有序文本与行内对象、选区和可用目录，回传编辑、选择和提交意图。样板使用 ProseMirror。接入前验证现有纯文本草稿、序列化、输入法和撤销兼容性 | review、verify |
| 引用条、溢出列表和来源查看。草稿、已发消息、队列 | [References、ObjectView](../prototypes/agent-chat/A6/references.jsx) | 适配 [ReferenceChips](../../../apps/web/src/components/ui/reference-chips.tsx) 和 [ReferencePicker](../../../apps/web/src/components/ui/reference-picker.tsx)。输入有序引用、可用宽度、权限和范围。只回传打开、移除或重选的对象，历史禁改 | refs-test、rail-test |
| 单行工具栏与复合选择浮层 | [Toolbar、Panel、Models、Effort、Capacity](../prototypes/agent-chat/A6/Controls.jsx) | 用[模型选择](../../../apps/web/src/components/TaskLlmConnectionPicker.tsx)、[连接状态](../../../apps/web/src/components/useTaskLlmConnection.ts)、[上下文容量](../../../apps/web/src/components/AssistantContextUsage.tsx)。只绑定真实能力、可选档位及回执，排除示例目录和语音脚本 | controls-test、fit |
| 制作模式滑轨。仅剪辑模式选择 | [ModeRail](../prototypes/agent-chat/A6/ModeRail.jsx) | 受控的当前档位与选择回调。沿用按键、拖动、吸附和取消。快捷、Auto、专业的含义及视图切换归剪辑宿主。与模型强度不共享选中值 | rail-test |
| 消息流、轮次、过程与查找 | [Feed、Turn、Process、Directory](../prototypes/agent-chat/A6/app.jsx) | 接收当前会话的顺序、轮次与公开事件，复用[执行记录](../../../apps/web/src/components/AssistantTurnExecutionRecord.tsx)。返回定位、展开、复制及追问。滚动状态随会话隔离，不能触发执行 | review、verify |
| 候选镜头、队列与失效项 | [Candidates、Queue、Reconnect](../prototypes/agent-chat/A6/app.jsx) | 分别绑定[候选比较](../../../apps/web/src/components/assistant-cards/AssistantComparisonCard.tsx)、原排队请求、失效引用。试看、采用、撤回、提前与重选是独立意图，交给已有业务入口处理 | review、refs-test、verify |

不要把整份 app.jsx 或 [style.css](../prototypes/agent-chat/A6/style.css) 引进正式页面。原型含全局选择器、示例时序与本地缓存。保留 [NOTICE](../prototypes/agent-chat/A6/NOTICE.txt) 和[依赖锁](../prototypes/agent-chat/A6/package-lock.json)，依赖选型按项目实际版本另核。

## 局部尺度与主题

下表记录 A6 对话栏的有效样式和实测尺寸，单位为 CSS px。Chrome 在 1380×832 窗口下复查 317、451、600 三种栏宽，正文、输入、回复间距及工具栏以实际渲染为准。映射[全局语义变量](../foundations.md#现有代码映射)时优先使用宿主已有语义。新值先限定在对话栏。截图按设备倍率还原，不以截图像素直接定字号。

| 角色 | A6 基准 | 检查点 |
| --- | --- | --- |
| 正文、输入与表格 | 14/22，常规字重 400。次级 12–13，小标题 16 | 中文和长英文可换行。标题与强调按内容层级出现 |
| 垂直间距 | 回答内部 12，用户到回答 20，轮间 32 | 使用对话栏最终层叠值。不要叠加子项外边距 |
| 输入与工具 | 空输入器实测高 94，圆角 19，工具栏 32，普通工具约 30。编辑区上限取 204 与视口高 25% 较小者 | 附件和队列另行测量。操作栏不随正文滚动 |
| 回复操作 | 16 图标，热区实测复制 32×28、轨迹 28×28，间距 4 | 桌面键盘可达，触屏另验目标大小 |
| 顶部引用 | 单行高 24，宽 120。可用行宽小于 330 且多项时宽 108 | 按宿主内容宽度计算余量与 +N，完整信息可展开 |
| 文字、工作面、用户气泡 | 浅色 #20242B、#FFFFFF、#F3F5F7。深色 #F3F5F7、#212225、#2E3035 | 正文、表面与气泡分别映射。按钮、焦点和警示另验对比度 |
| 当前活动 | 浅色 #505B69 → #276FD6，深色 #BAC1CE → #88BEFF | 仅字形流光，渐变宽 240%，42/50/58% 三站。每 3 秒前 0.6 秒扫过。结束、失联或待决定立即停止，减少动态和强制颜色用静态字 |
