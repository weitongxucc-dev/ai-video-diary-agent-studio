# Pi 能力对照表

- 基准日期：2026-12-24
- 核对对象：项目当前使用的 `@earendil-works/pi-coding-agent@1.10.0`（`apps/api/agent_runtime/session.mjs` 的 `PI_VERSION`），路径以 `main` 工作树为准
- 用途：落实 [系统架构 §3.15](../system-architecture.md#315-pi-复用与视频创作-agent) 与 [AGENTS 架构红线](../../AGENTS.md#架构红线)——Pi 及官方框架已有的能力优先复用，自建重叠项列出并收敛，Pi 真正未覆盖的业务部分保留并说明理由
- 结论口径：**复用**（直接采用 Pi 能力）／**收敛**（以 Pi 为主，仅保留薄的业务适配）／**待核对**（需查当前版本源码/文档或真实需求后再定）／**保留**（Pi 未覆盖或属业务职责）

| 能力域 | Pi 1.10.0 提供什么（以当前版本 docs/源码为准） | 项目现状 | 结论 | 下一步动作 |
| --- | --- | --- | --- | --- |
| Agent 主循环、会话与消息历史 | `createAgentSession`、`SessionManager`（create/open/findById）、消息事件、追加与中止 | `apps/api/agent_runtime/session.mjs` 已用上述能力；宿主还有自己的任务续跑/回执投影（`home-evidence-continuation.mjs`、`output-review-continuation.mjs` 等） | 复用为主；业务续跑策略保留 | 核对宿主续跑逻辑哪些只是会话生命周期，可收拢到 Pi 的调用不另写；业务事实与回执留在宿主 |
| 模型供应商接入、模型目录、价格、能力元数据、流式协议 | `pi-ai` 目录与协议适配；`ModelRuntime`（`session.mjs:104` 已创建）；供应商/模型文档见 Pi `docs/models.md`、`providers.md`、`custom-provider.md` | 会话主路径用 `ModelRuntime`，但 `apps/api/app/assistant/provider_catalog.py`、`model_budget.py` 等仍手抄目录/价格；`apps/api/app/llm.py`、`topics.py`、`subtitle_tracks.py`、`creation/skills/semantic_trim.py` 各自手写 HTTP 客户端；此前核对发现 MiniMax-M3 的协议/地址/价格与 Pi 官方数据不一致 | 收敛（唯一允许自建的情形是 Pi 未覆盖的协议，需留差异记录） | 统一模型明细、价格、流式调用走 Pi/pi-ai；逐个替换四处 HTTP 客户端与手抄目录/价格；对账供应商、地址、协议、价格、能力标记；仅在业务层保留管理员自定义额度与账本 |
| 流式响应、重试、取消/中止与超时 | Pi 会话事件、中止与设置项（`SettingsManager` 的 retry 等） | `session.mjs` 用 `SettingsManager.inMemory` 配 `retry`；四处 HTTP 客户端自管重试/超时 | 收敛 | 随供应商接入一起统一；重试与失败语义仍遵守架构 §3.14（5xx 快速失败、错误后不续调模型） |
| 工具调用与内置工具定义 | `createReadToolDefinition` / `createWriteToolDefinition` / `createEditToolDefinition` / `createBashToolDefinition`，工具事件 | `apps/api/agent_runtime/native-tools.mjs` 已使用上述内置工具定义；业务工具经 `registerTool` 注册 | 复用 | 继续使用 Pi 工具协议；业务工具补齐权限、版本、参数校验与客观结果；不要另造工具调度循环 |
| 工具按需发现、代码模式 | `createCodemodeExtension`、`createToolSearchExtension`，`codemode` 设置 | `session.mjs` 用了 `codemode: {mode: "only", inlineBudget: 0}` 与自建 `agent_tools/controlled_codemode.ts` 薄层 | 复用 + 薄适配 | 对照 Pi 扩展机制检查 `controlled_codemode.ts`，只保留权限/预算过滤，其余尽量走 Pi 原生扩展 |
| MCP | 官方 MCP 客户端辅助（`createMcpExtension`，stdio/HTTP，见 Pi `docs/mcp.md`） | 业务代码对 `createMcpExtension` 零引用；`scripts/yaohe-mcp.mjs` 是自建 **对外** MCP server，暴露本产品工具给外部客户端 | 待核对（两个方向不同） | 区分：Pi **读取外部 MCP** 的能力需要时优先接入；对外 MCP server 属于产品对外接口，可保留但要与“不重复造通用基础设施”分开说明 |
| 宿主通信 / RPC / 事件流 | 官方 RPC 与 JSON 事件流、Python/CLI 集成（Pi `docs/rpc.md`、`rpc-commands.md`、`cli-integration.md`、`json.md`） | 自建 `phase-v1` JSONL 协议：`apps/api/agent_runtime/host.mjs` + `apps/api/app` 侧进程运行器 | 待核对 → 优先收敛 | 编写差异清单（预算预占、业务回调、输入检查点、取消语义）；通用协议/事件流评估替换为 Pi 官方 RPC，只保留 Pi 没有的业务部分 |
| 上下文压缩与任务上下文整形 | 压缩设置、`session_before_compact` 等钩子（Pi `docs/compaction.md`） | `session.mjs` 调 `getCompactionSettings`/`applyOverrides`；`context-policy.mjs` 自定义去重、任务读回执合并、字幕视图等 | 复用底座 + 业务整形保留 | 业务整形保持薄并只处理业务事实；定制优先通过 Pi 钩子接入，不另写压缩器 |
| 扩展钩子 | 生命周期钩子：`context`、`context_with_system`、`before_agent_start`、`turn_end`、`agent_before_settle`、`tool_call`、`tool_result`、`before_provider_request`、`before_provider_headers`、`after_provider_response`、`provider_stream_event`、`session_before_compact` 等（Pi `docs/extensions.md`） | 已用 7 个钩子（`session.mjs`、`input-delivery.mjs` 等）；其余钩子未用 | 复用 | 新接入需求先看钩子是否已经能解决，能用钩子就不改宿主桥；逐步把宿主桥中的通用逻辑迁回钩子 |
| 会话恢复、分支、切换、导入 | `AgentSessionRuntime` 的 fork/switchSession/importFromJsonl 等（Pi 会话文档） | 项目只用 `SessionManager` 的 create/open/findById；未见 fork/switch/import 使用 | 待核对 | 出现分支试作、恢复/导入需求时优先查 Pi 原生能力，不先自建；若无缺口的简单场景维持现状 |
| Skills、提示词模板、资源加载 | Skills 资源加载、prompt templates、`DefaultResourceLoader` 能力（Pi `docs/skills.md`、`prompt-templates.md`） | `session.mjs` 以 `DefaultResourceLoader` 关闭 `noSkills/noPromptTemplates/noContextFiles` 等，改走自建 `read_creation_skill` 与 prompts | 保留业务技能；通用能力待核对 | 业务创作技能与提示词属于业务资产可保留；加载机制若只是 Pi 已覆盖的通用资源加载，优先复用 Pi，避免两套加载器 |
| 模型用量与遥测 | pi-telemetry / 模型事件 / 费用元数据 | 宿主自建 `model-attempts.mjs`、`apps/api/app/assistant/model_budget.py` 与用量投影记录真实调用与费用 | 复用 Pi 观测事件 + 业务账本保留 | 模型调用事件优先取自 Pi/pi-ai；保留每请求/每成员/每目标业务账本与管理员自定义额度；核对两套记录避免重复计费或口径不一致 |
| 版本与升级管理 | 当前锁定 1.10.0；版本常量散见 `session.mjs`、`apps/api/app/runtime_checks.py`、桌面说明等多处 | 版本号多处写死，升级流程靠人工核对 | 收敛 | 建立单一版本来源与升级验证清单（对照 Pi 文档/变更记录、跑黄金用例）；不在业务模块继续抄版本号 |
| 明确不纳入复用的 Pi 能力 | TUI、主题、键位、slash 命令、内置终端 UI、llama.cpp 本地推理、容器化开发环境等（Pi `docs/tui.md`、`themes.md`、`keybindings.md`、`containerization.md`、`llama-cpp.md`） | 桌面产品是 Electron/Web 界面，不使用这类开发工具能力 | 不适用 | 明确不引入，避免把开发工具基础设施塞进产品包 |

## 使用规则

1. 新增任何与 Agent、模型接入、会话、工具、上下文、遥测或 MCP 相关的能力前，先核对本表与当前版本 Pi 源码/文档，再决定是否自建。
2. 结论为“收敛”或“待核对”的项要落到具体改动与验证；替换后删除被替代的自建实现，不长期保留两套等价路径。
3. 保留项必须在对应设计/提交里写明“Pi 缺什么、业务差异是什么”，不能只以“已有实现”或“历史原因”保留。
