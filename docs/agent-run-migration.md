# AgentRun 迁移说明

## 迁移版本

生产数据库迁移版本由 35 升到 36。迁移在 AgentRun 上增加当前设备请求引用，不修改已有 Conversation、AutomationRun、CreationTask、JobRun、TimelineVersion 或 TaskEvent 表，也不删除历史数据。重复执行迁移不会重复创建表或索引。

## 旧数据映射

当前数据库没有可证明完整运行边界的 AgentRun 记录，因此历史数据不自动回填 AgentRun。原因是旧记录只能分别说明对话、后台作业、时间线或自动任务的局部事实，无法可靠推断一次用户目标的开始、恢复、等待决定、结果未知和最终接受关系。强行拼接会制造错误的运行状态。

新运行由所属业务用例显式创建 AgentRun，并使用引用字段关联既有事实：

| 既有对象 | AgentRun 关联 | 事实归属 |
| --- | --- | --- |
| Conversation | `conversation_id`、事件 `refs` | 对话历史和用户输入仍由 Conversation 负责 |
| Automation / AutomationRun | `automation_id`、`automation_run_id` | 触发规则和自动任务快照仍由自动化对象负责 |
| CreationRequest / CreationTask | `creation_request_id`、`creation_task_id` | 制作目标和任务事实仍由创作对象负责 |
| JobRun | `current_job_id`、AgentStep `job_id`、事件 `refs` | 后台作业状态和输出仍由 JobRun 负责 |
| DeviceWorkRequest | `current_device_request_id`、等待事件 `refs` | 设备队列状态和准入回执仍由设备调度器负责，AgentRun 只保存已存在请求的稳定引用 |
| TimelineVersion | `current_timeline_version_id`、AgentStep `timeline_version_id`、事件 `refs` | 时间线版本不变性和采用关系仍由 TimelineVersion 负责 |
| TaskEvent / 其他业务回执 | 统一事件信封的 `refs`、`causation_id` | 原有事件和回执继续保留，不能被 AgentRun 事件覆盖 |

## 当前运行接线

运行适配器已从以下边界开始写入统一事实，旧对象仍是各自的事实源：

- 对话与作品助手入口以 `assistant-turn:{turn_id}` 作为幂等键。Pi 的工具开始、进度、结束、等待确认、模型结果和输出观察映射为 AgentRun 事件，并把工具结果写入 AgentStep 与 ToolReceipt。
- `JobRun` 和当前 `TimelineVersion` 只在业务结果已经持久化后绑定到 AgentRun。后台作业排队、执行中、失败或完成不会由助手事件直接伪造。
- 运行等待设备资源时，运行桥只写入设备调度器已经创建的 `DeviceWorkRequest.id`。主对话和自动任务入口按作业、工作区和活动状态稳定选择请求，不能凭 JobRun 状态猜测请求，也不能由 AgentRun 创建或修改设备请求。
- 每个 `AutomationRun` 以 `automation-run:{automation_run_id}` 作为独立幂等键，关联 `automation_id`、`automation_run_id` 和已创建的 `CreationTask`。等待审核映射为 `waiting_user`，等待后台作业映射为 `waiting_resource`，恢复沿同一 AgentRun 继续。
- 重复回放和进程重启复用原幂等键与 `current_attempt_id`。只有明确重试或执行器切换才创建新的 RunAttempt。

这批接线只负责运行事实适配，不改变首页、轨迹或统计投影，也不把遥测采样当作业务成功证据。#515 增加了 `AgentTelemetry` 诊断适配层。它从同一条运行桥读取 attempt、step、工具、模型、等待、JobRun 和时间线事实，生成脱敏的 span、event 和 metric 快照，并在可用时镜像到 OpenTelemetry。Telemetry 故障不会阻断运行，当前快照是本机进程内诊断数据，尚未承诺跨重启持久化或完整监控后台。未接入的历史对话、历史自动任务和旧局部日志继续按下文的不可迁移边界处理。

Telemetry 只允许记录低基数名称和安全摘要。原始 prompt、用户内容、素材路径、凭据、工具参数、工具返回与私有推理不进入遥测，也不进入普通轨迹响应。`trace_id`、`span_id` 只在受控诊断上下文使用，首页和普通轨迹仍以 AgentRun 事件与业务引用为事实来源。

## 只读运行投影

AgentRun 事实已经提供两条只读投影入口。它们不写入 AgentRun、事件流或任何业务对象，也不替换旧的 Conversation trace 接口。

| 入口 | 用途 | 主要返回 |
| --- | --- | --- |
| `GET /api/agent-runs/{run_id}/trajectory` | 运行详情的轨迹页 | `run`、`attempts`、可折叠的 `steps` 树、`ToolReceipt`、`DecisionRequest`、`JobRun`、资源等待投影、`TimelineVersion`、输出引用、评估事件和一致性状态 |
| `GET /api/agent-runs/home` | 首页运行卡片 | `needs_user_decision`、`pending`、`running`、`recent_completed`、`automation_results`、`failed_unknown` 六组卡片，分组计数和游标 |

轨迹事件使用 `after_sequence` 与 `limit` 做追加式分页，`search` 只筛选可见事件和步骤摘要。首页使用 `updated_at + run_id` 的不透明游标，支持按分组、状态、运行类型、关键词和更新时间筛选。响应中的引用只保留可跳转的稳定 ID，不返回原始文件路径、完整工具参数、私有 prompt 或诊断事件。

可见性沿现有工作区身份读取规则处理。本地单机且没有认证身份时只允许受控 local diagnostic 读取，已认证成员默认只能看到自己创建的运行以及 `assistant`、`system` 创建的运行。跨工作区查询始终为空或返回未找到，不能用运行 ID 绕过工作区边界。

工具关系优先读取 `AgentStep.tool_receipt_id`。为兼容当前运行适配器尚未给每个步骤回填该列的事实，投影在 `user` 或 `workspace` 可见事件的 `refs.tool_receipt_id` 中补齐关系。这个兼容读取不产生新的事实，也不把事件 payload 当成工具结果事实。首页卡片只读取 AgentRun 摘要和引用，用户需要详情时再打开轨迹投影。

历史 Pi session、助手轨迹和现有 `task_events` 不转换成新的 AgentRun 事件。只有新用例在确定事实发生后，才写入 AgentRun、统一事件信封和相应的业务对象回执。

## 不可迁移数据

- 只有模型回复文本、没有稳定业务目标的对话片段。
- 没有工作区、幂等键或创建者的旧执行日志。
- 只能证明工具返回成功、不能证明业务对象提交成功的工具日志。
- 缺少外部回执、无法判断成功或失败的历史作业。

这些内容可以作为普通历史或诊断材料保留，不能伪装成新的 AgentRun、ToolReceipt 或成功事件。后续若需要展示历史轨迹，应以独立的只读兼容投影标记为“历史记录”，不能写入新的运行事实表。
