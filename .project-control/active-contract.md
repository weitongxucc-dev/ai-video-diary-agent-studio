# 当前执行范围与接续入口

以 [桌面连续创作 #117](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues/117) 为回归样本，先保障电脑独立完成自动剪辑。产品与验收按[交付边界](../docs/product-requirements.md#11-版本交付边界)和[设计规范](../DESIGN.md)。优先级、实测和待验项以 GitHub 对应工单为准。

本轮从 `a871d8dc` 接手。主控独占共享文档、跨端契约、工作台共用错误处理、费用详情和最终集成。按当次派工在以下范围内分配互斥文件及直属测试。

## 2026-12-20 AgentRun 统一契约接续

AgentRun、RunAttempt、AgentStep、ToolReceipt、DecisionRequest 和统一事件信封的权威定义已写入[领域模型 §7.7](../docs/domain-model.md#77-agentrun执行尝试步骤与统一事件)、[系统架构 §3.13.1](../docs/system-architecture.md#3131-agentrun事件流与运行投影)、[产品需求 §4.4–4.5](../docs/product-requirements.md#44-agentrun运行回执与轨迹)和[设计规范 §4.4.1](../DESIGN.md#441-agentrun-运行详情)。对应的开发基线是[#511](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues/511)，当前拆分为 #512–#515，并复用 #130 作为轨迹与运行诊断消费层。

本轮已按用户授权开始实现 #512，先落地领域契约、仓储、迁移和契约测试。实施时遵循以下边界：#512 独占领域契约、仓储和迁移；#513 独占 assistant、JobRun、CreationTask、AutomationRun 的事件接线；#514 独占只读投影与 API；#515 独占 Telemetry 关联与脱敏；#130 独占轨迹和运行诊断 UI。#120、#276、#494、#441、#138、#452、#191 继续作为独立消费者，不重新定义 AgentRun 状态。

| 负责人 | 交付与边界 |
| --- | --- |
| 主控 | [复审整改 #495](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues/495) 与[模型费用保护 #494](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues/494)。按原业务结果核验，不用资源限额替代模型消费 |
| 自动剪辑 | [#120](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues/120) 负责后端目标接续和修改结果。设备恢复只继续同一已授权版本，停止或新要求不可误启动 |
| 桌面对话与轨迹 | [#130](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues/130) 负责轨迹、运行详情和诊断入口。消费 #514/#515 的安全投影，不重新定义 AgentRun 状态 |
| 长片性能 | [#292](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues/292) 负责画面分片，测量逐镜头准备和编码耗时。保留设备保护、源身份与输出核验 |
| 模型用量 | [#276](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues/276) 负责 Pi 请求上下文与重复内容。保留原始历史、指令和证据，与 [#191](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues/191) 的计量分开验证 |
| 手机 | [#452](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues/452) 负责 Flutter 作品详情与恢复，沿 [#138](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues/138) 原对话核对进度和播放，不另发制作 |

本轮先用受控输入和原有证据。已有授权范围内需要真实文字服务时仅使用 DeepSeek Flash，不自动切到 Pro。不得为测量而重复制作、重复外发或新开付费连接。新界面结构和费用交互先按[设计研究与样板](../DESIGN.md#13-原组件与开源研究)确认。

## 交付目标

在同一桌面候选、工作区和作品上，从自然语言目标与真实素材出发，先完成剪辑并生成带中文字幕的可播放首版。按用户意图保留原声、使用已有音频或制作无声视频。用户连续提出两次修改，能检查结果、精确编辑与撤销，原生保存 MP4 和 SRT，退出再打开后能找回对应版本与产物。此场景用于发现影响交付的问题，不能代替产品其他场景或成为用户必须遵循的流程。

[本地配音 #105](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues/105) 单独验收。用户无需生成配音时，剪辑、字幕和导出不要求准备配音生成模型。原声转写按实际需要检查语音识别能力。用户明确要求配音而模型不可用时，说明原因并让用户选择下一步，不能擅自改成无声交付。

创作从持续对话和作品台开始，需要决定时才打开对应检查器。各入口复用所属业务用例和事务，不能另建任务、作品或发布状态。

从这条路径上尚未通过的第一步接手。遇到阻塞，保留原请求与已成功的结果，按所属工单处理原因。能独立验证的步骤并行进行。外部平台发布、手机联动和正式分发单独验收，不阻塞本地作品交付。

## 接手与写入边界

- 先核对当前授权、远端 main、任务分支、Git HEAD、改动及相关运行环境。目录名不能证明版本。保留原工作区及未提交内容，构建、缓存、样片与隔离验收放在外接盘。
- 主控维护共享文档、跨模块约定、文件归属和最终集成。实施线程只写当前明确交接的互斥文件，带回实际差额、提交、证据和未通过项。具体分工见当次派工，旧执行板、历史评论和工作树不授予写权。
- 优先沿同一作品的原请求、版本、作业和文件摘要回读。结果未知时查原请求，不能重新提交来证明恢复。区分真实模型、受控回放、实际媒体、桌面播放与原生保存。不同样本只能证明各自环节，不能拼成完整通过。
- 仅重验受改动影响的环节。设备许可由主控协调，设备、账号和外发沿原授权。核对包、设备档、userData 与回执的对应关系。隔离验收保留原数据和备份，不手改默认设备许可，不提交 QA 数据库、私有素材或凭据。保留历史产物与失败记录。集成前核对实际合并差额、评审与 CI，按[开发流程](../docs/development-workflow.md)交接。
