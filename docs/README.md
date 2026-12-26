# 文档入口

按任务读取直接相关章节。权威文档定义目标和约束，代码、Git、CI、Release 和实际服务证明实现与运行。

## 权威地图

| 主题 | 唯一权威或入口 |
| --- | --- |
| 战略定位、模式 A/B、用户结果、交付要求与成片指标 | [产品需求（PRD）](product-requirements.md) |
| 业务对象、Video IR、版本、TaskRun、JobRun、Artifact、偏好 | [领域模型](domain-model.md) |
| 运行责任、Pi 接入与交付、跨平台实现、编排、媒体、观测、模型预算 | [系统架构](system-architecture.md) |
| 双视图、可见状态组、视觉、交互和用户文案 | [设计规范](../DESIGN.md)、[设计资产索引](design/README.md) |
| 身份、授权、隔离、安全与外发 | [认证边界](auth-workspace-boundary.md) |
| 素材、强过滤标签、知识溯源和索引生命周期 | [数据治理](data-governance.md) |
| 迁移、退役、黑盒黄金用例及证据 | [开发流程](development-workflow.md) |
| 开发与审查纪律、协作与交付、模型与确定性程序的职责分工 | [AGENTS.md](../AGENTS.md)、[架构红线](../AGENTS.md#架构红线) |
| 当前冻结与授权、接手入口 | [活动合同](../.project-control/active-contract.md)、[接手入口](../.project-control/takeover/README.md) |
| 常规迭代施工单、微型 PRD 与经验沉淀 | [微型 PRD 模板](templates/prd-lite.md)、[施工单模板](specs/_template.md)、[在途施工单](specs/active/)、[经验停车区](lessons-inbox.md) |
| 本地 Agent Loop 预演、执行与续跑 | [脚本入口](../scripts/agent-loop.mjs)、[施工单头部与用法](specs/_template.md#agent-loop-v1) |
| 应用与工具使用 | [桌面](../apps/desktop/README.md)、[桌面发布](../apps/desktop/RELEASE.md)、[手机](../apps/mobile/README.md)、[CLI](cli.md) |

当前任务跟踪、审查与运行证据查 GitHub Issue、PR、Actions 和 Release。短期范围变更只原位更新活动合同或对应施工单；旧记录经 Git 或对应 Issue 追溯。

## 渐进式读取

- 局部修复按影响核对业务入口、相邻代码和对应测试。涉及冻结范围、在途施工单、迁移或复杂任务恢复时，先核对[活动合同](../.project-control/active-contract.md)、`docs/specs/active/` 对应施工单与当前分支。换工具或中断接手时见[接手入口](../.project-control/takeover/README.md)。
- 常规迭代先读指定施工单，再按任务点名按需读取 `.agents/roles/` 对应角色卡（含开源 Issue 只读评审 [issue-triage.md](../.agents/roles/issue-triage.md)）；启动时不全部预读角色卡、参考样本或归档区。
- 新产品或核心改版遵循[设计研究](../DESIGN.md#13-原组件与开源研究)；旧入口、对应原件及许可见[桌面参考](design/desktop-reference/README.md)。消息与助手先读[对话专项](../DESIGN.md#44-对话与执行反馈)，手机另看[双端协作](../DESIGN.md#57-手机与电脑协作)。
- 素材、知识、声线和偏好先查相关实体与[数据治理](data-governance.md)。身份和授权切换按认证边界与[导航规则](../DESIGN.md#21-导航与上下文保持)。
- 执行和 Agent 变更入口见[Agent 主循环](system-architecture.md#313-agent-主循环与确定性工具)和[Pi 复用](system-architecture.md#315-pi-复用与视频创作-agent)。修改运行状态或对用户表达时同时核对[领域语义](domain-model.md#7-taskrun)和[界面映射](../DESIGN.md#43-动作与状态表达)。
- 迁移、共享规则变更与多工作树交接沿[开发流程](development-workflow.md)。历史样本和调研只为当前问题按需读取，其结论由权威和当前证据共同校正。

## 文档生命周期

1. 一条规则只由一份文档拥有。其余位置使用链接和一句上下文。
2. 产品和规范描述稳定目标和不变量。完成比例、临时缺口与构建状态留在真实来源。
3. README 提供使用入口，CHANGELOG 记录发布变化。
4. 新增文档前检查现有权威能否承载。独立职责、读者和生命周期都明确才新增。
5. 规则替换时，同一次变更更新唯一权威、删除活动文档中被替代的旧表述并修复引用。
6. 历史材料仅在有独立保留价值时进入隔离区，标注归档日期、原因、替代权威及默认禁止 Agent 读取。历史文件不进入日常搜索、活动文档引用或任务依据。
7. 临时计划、Agent 交接包、审查快照和运行日志留在仓库外或对应任务、PR、Actions、Release。

## 文档变更验收

运行 `pnpm run check:docs`（CI `docs-check` 同用）机械核对：全部活动 Markdown 的相对链接与章节锚点（兼容显式 `<a id>`）、归档隔离、本页权威地图登记、体积上限（`AGENTS.md` ≤120 行、本页 ≤80 行、单份权威文档 ≤400 行）及无真实 `.env` 入库。语义层面仍需核对唯一权威、术语一致、已退役文件名的活动引用和实际 diff。权威变更由[开发流程](development-workflow.md#8-审核与权威变更)处理，受影响的活动任务以更新的规则重新绑定。
