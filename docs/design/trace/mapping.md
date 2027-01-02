# 从运行事实到轨迹

[返回 T1](README.md) · [步骤证据](inspector.md) · [契约源码](../../../apps/api/app/agent_runs/contracts.py) · [投影](../../../apps/api/app/agent_runs/projection.py) · [路由](../../../apps/api/app/agent_runs/routes.py)

基线 9f64f19c，静态核查。施工单所指 TrajectoryProjection 在此版本的响应类名为 `TrajectoryProjectionResponse`，由 `AgentRunProjection.trajectory` 组装。路由声明为 `GET /api/agent-runs/{run_id}/trajectory`。仅描述已有声明与目标适配，样板没有调用接口。

## 现有可读事实与缺口

| 归属 | 实际字段 | 显示条件与缺口 |
| --- | --- | --- |
| 请求与作用域 | `run.run_id / conversation_id / creation_request_id / creation_task_id / parent_run_id / current_timeline_version_id` | 单次运行。缺完整跨轮顺序、消息与多助手发言锚点，需由会话侧关联原请求。不能把一次 attempt 当成一轮 |
| 运行 | `run.state / stage / needs_user_action / waiting_reason / sub_reason / started_at / finished_at` | 运行态只有 running、needs_confirmation、succeeded、failed、cancelled，响应 state 可空。按[领域模型](../../domain-model.md#7-taskrun)核对整次结果，不能机械转成步骤七态 |
| 步骤树 | `attempts[].attempt_id / attempt_number / parent_attempt_id / status / steps`，递归 `step_id / parent_step_id / children / sequence / kind / title / summary / status / error` | 以运行、尝试和步骤身份关联，复用有序树。显示标题需要业务安全投影。契约 AgentStep 的 input_refs、retry_of_step_id、decision_request_id 未直接投影为同名步骤字段 |
| 时间 | 步骤与 tool 的 `started_at / finished_at / duration_ms`，job 的 `started_at / finished_at`，事件 `occurred_at` | 起止一致才取差值。点事件时间不能推出时长。AgentRunEvent 的 recorded_at、actor、visibility 不在事件投影中。「记录时间」用发生时刻或步骤起点，不冒充写库时刻 |
| 工具 | `steps[].tool` 的 `receipt_id / invocation_id / status / effect / output_summary / business_refs / output_refs / failure_reason / impact / repair_action` | requested、started、succeeded、failed、cancelled、unknown 须分别核对实际效果。原契约 ToolReceipt 的 input_summary、permission_scope 不在此投影中。缺可直接展示的脱敏参数 |
| 作业和版本 | `steps[].job / timeline`，顶层 `jobs[] / timelines[] / outputs`。按 job_id、timeline_version_id 去重，版本可带 sequence、parent_version_id、created_by_operation_id | sequence 可空。版本号不取运行 revision。作品当前版需另读，不能由历史运行推出。缺前后缩略图、人工调节差异、可回放片段和文件可读证据 |
| 决定 | `decisions[].request_id / kind / title / question / status / blocking / required_authority / target_refs / options / response / expires_at` | open、answered、expired、cancelled 仅说明申请生命周期。确认是否同意、有效人、有效范围和所指版本必须核对真实决定。required_authority 不能给查看者授权 |
| 事件与质检 | `events[].event_id / sequence / event_type / occurred_at / attempt_id / step_id / status / summary / references`，`evaluations[]` 汇集 evaluation.recorded | 按 event_id 去重。摘要仅有受限字段。references 是 kind、id 和可选 label，缺授权原页、型号匹配、原片区间、留黑决定与产物核验的完整链接 |
| 统计 | `diagnostics.status / model_request_count / model_retry_count / tool_call_count / job_count / usage_status_counts / attempts[]`，`attempts[].usage` | 模型重试不再次加到总请求数。工具统计基于工具步骤或回执关联，作业可能被步骤和顶层同时引用。尝试诊断 usage_status 可为 known、estimated、unknown、mixed。缺稳定的逐调用区间、去重归属和逐项费用凭据，不能直接算出全部累计时长和实付金额 |
| 完整性 | `consistency.status / reason / last_event_sequence / run_revision`，`reconcile_available` | ready 仅指一致性，waiting 待处理，reconciling 正在核对，unknown 结果未知。可核对标志不能证明已经核对。查看页面不主动发起写入 |

## 分类与安全适配

- 按 AgentStepKind 和已核实的业务对象分类。understand、plan、model_call 默认归理解，retrieve、material_analysis 归检索，timeline_edit、合成用途的 render 归剪辑与合成，observe_output、evaluate、导出用途的 render 归核验与导出。decision 按决定对象区分创作选择和交付审批。tool_call、job_run 需要受控能力与作业类型映射。缺明确用途时列表标待核实，不从标题猜泳道。
- 只用 workspace_for、reader_for 确认的身份。can_view 核对创建者或受信本地诊断身份。普通事件可见性为 user、workspace，diagnostic 仅可信本地读者。_safe_text 主要处理空字符、换行与长度，_safe_ref 等过滤也不能代替业务白名单、原件权限和逐字段脱敏。
- 事件以 after_sequence 翻页，limit 默认 200、上限 500，按 page.has_more 和 next_after 继续。page.total_matching 只代表该条件下游标之后的事件，不能当完整步骤数。步骤树单独搜索且保留命中祖先，evaluations 取可见全集。翻页按身份合并并检查修订变化。原始搜索覆盖内部字段，普通界面应基于可公开投影检索，避免泄露匹配信号。
- [示例数据](../prototypes/trace/T1/scenes.mjs)里的 turn、author、lane、type、status 数字索引、source、shot、compare、费用示意等均为前端演示字段。正式接入前须补齐上述缺口，按实际能力隐藏无证据内容。
