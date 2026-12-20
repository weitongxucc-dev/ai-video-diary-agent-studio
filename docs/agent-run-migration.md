# AgentRun 迁移说明

## 迁移版本

生产数据库迁移版本由 34 升到 35。迁移只新增 AgentRun 领域表和索引，不修改已有 Conversation、AutomationRun、CreationTask、JobRun、TimelineVersion 或 TaskEvent 表，也不删除历史数据。重复执行迁移不会重复创建表或索引。

## 旧数据映射

当前数据库没有可证明完整运行边界的 AgentRun 记录，因此历史数据不自动回填 AgentRun。原因是旧记录只能分别说明对话、后台作业、时间线或自动任务的局部事实，无法可靠推断一次用户目标的开始、恢复、等待决定、结果未知和最终接受关系。强行拼接会制造错误的运行状态。

新运行由所属业务用例显式创建 AgentRun，并使用引用字段关联既有事实：

| 既有对象 | AgentRun 关联 | 事实归属 |
| --- | --- | --- |
| Conversation | `conversation_id`、事件 `refs` | 对话历史和用户输入仍由 Conversation 负责 |
| Automation / AutomationRun | `automation_id`、`automation_run_id` | 触发规则和自动任务快照仍由自动化对象负责 |
| CreationRequest / CreationTask | `creation_request_id`、`creation_task_id` | 制作目标和任务事实仍由创作对象负责 |
| JobRun | `current_job_id`、AgentStep `job_id`、事件 `refs` | 后台作业状态和输出仍由 JobRun 负责 |
| TimelineVersion | `current_timeline_version_id`、AgentStep `timeline_version_id`、事件 `refs` | 时间线版本不变性和采用关系仍由 TimelineVersion 负责 |
| TaskEvent / 其他业务回执 | 统一事件信封的 `refs`、`causation_id` | 原有事件和回执继续保留，不能被 AgentRun 事件覆盖 |

历史 Pi session、助手轨迹和现有 `task_events` 不转换成新的 AgentRun 事件。只有新用例在确定事实发生后，才写入 AgentRun、统一事件信封和相应的业务对象回执。

## 不可迁移数据

- 只有模型回复文本、没有稳定业务目标的对话片段。
- 没有工作区、幂等键或创建者的旧执行日志。
- 只能证明工具返回成功、不能证明业务对象提交成功的工具日志。
- 缺少外部回执、无法判断成功或失败的历史作业。

这些内容可以作为普通历史或诊断材料保留，不能伪装成新的 AgentRun、ToolReceipt 或成功事件。后续若需要展示历史轨迹，应以独立的只读兼容投影标记为“历史记录”，不能写入新的运行事实表。
