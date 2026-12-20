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

## 当前运行接线

运行适配器已从以下边界开始写入统一事实，旧对象仍是各自的事实源：

- 对话与作品助手入口以 `assistant-turn:{turn_id}` 作为幂等键。Pi 的工具开始、进度、结束、等待确认、模型结果和输出观察映射为 AgentRun 事件，并把工具结果写入 AgentStep 与 ToolReceipt。
- `JobRun` 和当前 `TimelineVersion` 只在业务结果已经持久化后绑定到 AgentRun。后台作业排队、执行中、失败或完成不会由助手事件直接伪造。
- 每个 `AutomationRun` 以 `automation-run:{automation_run_id}` 作为独立幂等键，关联 `automation_id`、`automation_run_id` 和已创建的 `CreationTask`。等待审核映射为 `waiting_user`，等待后台作业映射为 `waiting_resource`，恢复沿同一 AgentRun 继续。
- 重复回放和进程重启复用原幂等键与 `current_attempt_id`。只有明确重试或执行器切换才创建新的 RunAttempt。

这批接线只负责运行事实适配，不改变首页、轨迹或统计投影，也不把遥测采样当作业务成功证据。未接入的历史对话、历史自动任务和旧局部日志继续按下文的不可迁移边界处理。

历史 Pi session、助手轨迹和现有 `task_events` 不转换成新的 AgentRun 事件。只有新用例在确定事实发生后，才写入 AgentRun、统一事件信封和相应的业务对象回执。

## 不可迁移数据

- 只有模型回复文本、没有稳定业务目标的对话片段。
- 没有工作区、幂等键或创建者的旧执行日志。
- 只能证明工具返回成功、不能证明业务对象提交成功的工具日志。
- 缺少外部回执、无法判断成功或失败的历史作业。

这些内容可以作为普通历史或诊断材料保留，不能伪装成新的 AgentRun、ToolReceipt 或成功事件。后续若需要展示历史轨迹，应以独立的只读兼容投影标记为“历史记录”，不能写入新的运行事实表。
