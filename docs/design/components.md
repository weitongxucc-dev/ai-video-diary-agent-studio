# 公共组件的选择与边界

作品主对话先查 [A6 组件复用表](agent-chat/components.md)，按现有控件、可提取交互、业务状态划分职责。其他页面先看[整页原型与任务](prototypes/README.md)，再按动作找现有控件。只复用适用的行为和语义，旧控件的外观不能反向决定设计。以下链接是当前源码入口，能否完成任务仍按[实际入口](../../DESIGN.md#6-验收与候选边界)验证。业务模块负责提供对象、权限、动作与布局。控件拥有视觉状态、焦点和键盘行为。

| 意图 | 首选入口 | 状态与例外 |
| --- | --- | --- |
| 提交、次操作、低频、危险、文本动作 | [Button](../../apps/web/src/components/ui/button.tsx) | 一组突出一个操作。默认、轮廓、次级、轻量、危险、链接式按影响选择。跳转保留链接语义，用[同源样式](../../apps/web/src/components/ui/button-styles.ts) |
| 纯图标动作 | [IconButton](../../apps/web/src/components/ui/icon-button.tsx) 与 [Tooltip](../../apps/web/src/components/ui/tooltip.tsx) | Lucide 同一动作同一图形，光学尺寸和描边由宿主控件统一。悬停与聚焦能读到名称，按下态可查。不可用原因不只藏在提示里 |
| 搜索、长文本、附件 | [InputGroup](../../apps/web/src/components/ui/input-group.tsx) | 标签常在，清空按钮有名称，错误与输入关联。多行、合成输入和拖放共用一层边界 |
| 从值中选择、触发命令 | [AppSelect](../../apps/web/src/components/AppSelect.tsx)、[菜单](../../apps/web/src/components/ui/dropdown-menu.tsx) | 值能看见当前选择，命令表达后果。多选和开关保留原生勾选、半选、键盘及标签语义，不把命令伪装成选项 |
| 同级内容切换 | [Tabs](../../apps/web/src/components/ui/tabs.tsx) | 当前项、焦点、关闭分别可辨。关闭动态标签后焦点回相邻标签，固定标签不可删 |
| 就近查看、短操作、重要决定 | [Popover](../../apps/web/src/components/ui/popover.tsx)、[Overlay](../../apps/web/src/components/ui/overlay.tsx) | 短暂浮层可退回触发点；对话框有标题、退出和焦点约束。持续调参留在工作区 |
| 消息、活动和选区引用 | [消息](../../apps/web/src/components/ui/conversation-message.tsx)、[公开步骤](../../apps/web/src/components/ui/chain-of-thought.tsx)、[引用](../../apps/web/src/components/ui/reference-chips.tsx) | 步骤、用户决定与成果分开。引用能回到版本和位置。只展示有依据的动作 |
| 长列表、网格、数据表 | [滚动区](../../apps/web/src/components/ui/scroll-area.tsx)和[素材结果](../../apps/web/src/components/material-library/MaterialResults.tsx) | 素材结果是业务参考。结构化数据保留表头与行列关系，数字右对齐；网格共享筛选和选中项。区分无数据、无匹配、加载、局部错误与无权 |
| 时间线、播放器、录音 | [剪辑](../product/editing.md#手动编辑能力)、[录音](../product/workbench.md#录音的用途) | 专用轨道和拖柄允许定制。播放、试听、保存、取消仍复用普通操作。键盘与非拖动方式可达 |

### 变更与退役

1. 查现有组件、全部使用方与当前样式。只要排列不同就组合使用；状态或尺寸确有通用缺口才扩展共享组件。不要给单个页面复制主按钮或通过全局覆盖改形态。
2. 核对旧入口的提交、可用条件、等待、错误、快捷键与焦点。替换原生按钮时显式核对表单类型与禁用行为，保留链接、文件输入和媒体控件的语义。
3. 在同一候选逐个核对现有消费者，把已失去调用方的旧样式随迁移移除。可访问性、尺寸或主题变化须对照[样板状态](README.md#样板与验收依据)和实际窗口复验。
