# T1 · 制作轨迹检查器

[打开离线样板](../prototypes/trace/T1/曜核-轨迹-T1.html) · [整屏与复测](acceptance.md) · [施工单](../../specs/active/021-t1-trace-inspector-design.md) · [A6 原件](../agent-chat/README.md)

桌面设计候选。主理人已选定四条业务泳道，具体交互和视觉待试走。适用[工作台 §4](../../product/workbench.md#4-轨迹回答这条片为什么这样做)。数据和权限切换均为本地示例，正式产品没有接入本样板。

## 先沿一次换镜回查

运营同事要确认结尾为什么用了近景、手调音量是否保留。常用入口是回答前的工作摘要，审片有疑问时点回答下方轨迹图标或右侧「轨迹」。在琥珀条选换镜，核对前后画面，再查绿色条的手册依据。切第 3 版看原镜头，回剪辑仍在第 4 版。遇到导出中断只查原回执，避免再次提交。撤权后只解释影响。

| 问题 | 维护位置 |
| --- | --- |
| 并发用了多久，如何放大细节 | [时间轴与统计](timeline.md) |
| 如何从消息找到步骤再返回 | [宿主、列表与联动](list-and-linking.md) |
| 已经做了什么，还差什么 | [详情与业务状态](inspector.md) |
| 谁能看哪些依据 | [来源与权限](provenance-and-security.md) |
| 后端能提供哪些事实 | [字段与缺口](mapping.md) |

## 取舍依据

2027-01-02 桌面调研。以下公开资料为官方说明，未亲测竞品。项目与外接盘材料为本机源码核对。

- [Chrome 性能面板](https://developer.chrome.com/docs/devtools/performance/reference)支持框选局部、平移、缩放与键盘导航。保留直接操作，单独区分筛选范围与可视窗口，避免放大就改变总耗时。
- [Grafana Explore](https://grafana.com/docs/grafana/latest/visualizations/explore/trace-integration/)将筛选和单段详情结合。只借鉴定位关系，业务人员按四项创作职责阅读，不展示调用栈。
- [WAI 分隔条](https://www.w3.org/WAI/ARIA/apg/patterns/windowsplitter/)提供方向键与位置语义。沿用原生按钮、下拉框和可聚焦分隔条，窄面板改为单层详情。正式接入优先用[现有公共控件](../agent-chat/components.md)的图标按钮、提示、输入组和浮层。
- 外接盘 Agnes Harness 的 trace-gantt-model.ts、trace-gantt.tsx、trace-inspector-panes.tsx、trace-inspector.tsx 和 06-trace.css 提供压缩空闲、点标记、聚合、按类型选择详情与四项事实的参考。保留短轨道、细分隔及关闭后列表填满的行为。舍弃三条技术泳道、原始请求与输出查看器。独立实现，无外部运行依赖。
- 对照 ai-chat-design 和 [A6 组件尺度](../agent-chat/components.md)，保留消息归属、输入草稿、时间和悬停操作。首页 AgentRunHomePanel 与对话 TurnActivity 保持现状，正式接入时应共享读模型和定位，不改首页入口。原型仅复现交接所需的中栏、只读剪辑现场和草稿输入，不承担发送、模型选择或制作。
