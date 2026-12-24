> **已归档（2026-12-24）**
>
> - **status**: superseded
> - **current_authority**: [活动合同](../../../.project-control/active-contract.md)
> - **archived_at**: 2026-12-24
> - **reason**: Wave 0/1/2A 架构重构冲刺已由项目负责人确认收尾，旧合同全文留作本次重大迁移的可追溯证据。
> - **agent_default_access**: forbidden
>
> 下文为 2026-12-22 启动至 2026-12-24 收尾的旧活动合同原文快照，其中的相对链接按当时所在位置书写，仅作历史追溯，不再作为当前规则。

> # 曜核 14–21 天架构重构冲刺

起始基线为 `main@c728e0e8`，Wave 0 已在 `main@fb8f580a`（标签 `wave-0-accepted`）验收合并，Wave 1 已完成 Gate 3 验收合并（标签 `wave-1-accepted`）。本合同是 2026-12-22 启动的唯一活动合同；Wave 2 首包 **2A：中间对话栏 Agent 体验彻底重构 + Mac 桌面端打包替换** 已产生验收标签 `wave-2a-accepted`、`wave-2a-v2-accepted`、`wave-2a-v4-accepted`。下一波是否及如何启动以项目负责人最新明确指令为准，本合同未登记新的施工授权。目标是在 Apple Silicon 完整走通桌面核心创作，再交付 [Windows 独显盒子](../docs/product-requirements.md#13-交付设备平台与待定选项)。战略、领域、设计、架构与验收分别按[权威地图](../docs/README.md#权威地图)读取。

## 波次与交付

| 波次 | 状态 | 时间 | 交付与门禁 |
| --- | --- | --- | --- |
| Wave 0 | 已验收（`wave-0-accepted`） | Day 1 | 权威重写、归档旧计划与看板、消解 8 处矛盾 |
| Wave 1 | 已验收（`wave-1-accepted`） | Day 2–4 | 在 Mac 止血降本，完成 `#520` 与死信箱修复、单一 5 态 `TaskRun` 与 500 零空转、模式 A 紧凑文稿精剪 Skill 与全云端工具发现、Mac VideoToolbox 硬件加速导出与打包清债。已通过黄金用例 1、6、7 的 Mac 实测与实时 DeepSeek 验证 |
| Wave 2 | 2A 已打验收标签（`wave-2a-v4-accepted`）；后续待授权 | Day 5–9 | 首包 **2A：中间对话栏 Agent 体验彻底重构**（消除夹层滚动盒、过程单行折叠、零工程黑话、一轮单一结论、就地主操作按钮，并打包 Mac 桌面端替换旧版）；后续推进实时预览、文稿审片、专业精修切换和语义编译 |
| Wave 3 | 待授权 | Day 10–14 | 在 Mac 完成模式 A 混剪、模式 B 中英文及授权配音，加入可采纳的精修偏好建议，复验用例 1–7 在 Mac 上适用的完整核心体验 |
| Wave 4 | 待授权 | Day 15–21 | 消除存量 macOS 独占依赖，完成 Windows 独显样机打包、CUDA/NVENC 与 Windows 真机适配。在真实 Windows 盒子复验用例 1–7，并以用例 8 完成手机伴侣并发、恢复、文件播放和保存 |

黄金用例详见[真实黑盒门禁](../docs/development-workflow.md#71-重构冲刺黄金黑盒用例)。按波次串行验收，前一波达到本轮门禁并由项目负责人确认后才开启下一波。

## Wave 2A 独占写入范围（单文件单一写入人）

| 子包 | Worktree | 负责人 | 独占写入范围 |
| --- | --- | --- | --- |
| 2A · 中间对话栏 Agent 体验彻底重构 | `wave-2a-chat-pane` | Claude Code | `apps/web/src/components/AssistantConversationPanel.tsx`、`apps/web/src/components/AssistantTurnExecutionRecord.tsx`、`apps/web/src/components/AssistantConversation.css`、`apps/web/src/components/AssistantAgentRunStatusSlot.tsx`、`apps/web/src/components/AssistantAgentRunStatusSlot.module.css`、`apps/web/src/components/ui/conversation-message.tsx`、`apps/api/app/assistant/catalogue.py`（仅面向用户工具显示名去工程化）、`apps/api/app/assistant/projection.py`（仅面向用户工具名与状态文案去工程化，不改业务逻辑与状态机）及直接对应的既有前后端测试 |
| 总控集成与监理 | 协调主控工作树 | Chief Architect | `.project-control/active-contract.md`、Gate 1/2 审验、集成合并、Mac 桌面端打包与替换 `/Users/Zhuanz/Desktop/曜核试用版/Yaohe Studio.app` |

### 2A 对话输入区 v2.2（2026-12-24 授权）

本次按 [输入器规范](../DESIGN.md#45-输入器与上下文引用) 施工，以下分工仅在本包内替代上表重叠项，使用各自独立的候选源码副本，均含对应专项测试。剪辑台与制作业务不在范围内。

- `wave-2a-v4-desk-redesign`：`AssistantConversationPanel.tsx`、`AssistantConversation.css`、`useAssistantConversation.ts`、`lib/api/assistant.ts`，以及会话输入的既有路由、仓储、投递和队列交互。
- `wave-2a-chat-pane`：`TaskLlmConnectionPicker`、`useTaskLlmConnection`、连接目录与设置中的个人对话偏好，不写面板和队列文件。
- `wave-2a-v2-a2ui-chat`：Pi 会话容量与压缩的运行入口、独立路由和容量控件，不写队列投递、连接管理或面板。
- 主控：共享类型、应用装配、跨包接点、现行规则及验收。跨组文件仅经主控重新核定并移交后写入；本包按独立差额交付，不自行提交、推送或替换试用版。

## 冻结与变更

- 定时任务/自主选题调度、外部信息源爬虫、多平台发布与数据看板、离屏 HTML 动效模板、Remotion、复杂调色与特效扩展、50 小时单片指标、CLI/MCP/飞书/钉钉扩展、口型增强，以及外围认证重构属于本轮冻结范围。已有用户数据和历史回读继续受保护，默认导航按[设计规范](../DESIGN.md#21-导航与上下文保持)处理。
- 架构红线按 [AGENTS.md](../AGENTS.md#架构红线)执行；本轮额外冻结：新增高 `monkeypatch` 内部契约单测。
- 手机伴侣适配、Windows 实机与并发联调仅在 Wave 4。所有新增实现遵循[平台适配](../docs/system-architecture.md#3121-内存压力任务预算与平台适配)；已有平台差异只能沿共同契约收敛。交接包留在仓库外，严禁复制或提交进仓库。

## 协同与三道硬关卡

- 项目负责人裁定范围、样板及波次通过（Gate 3），确认真实用户旅程并授权合并 `main` 与下一波。
- 总控首席架构师与独立监理负责拆包、Gate 1 方案审查放行、Orca 隔离 worktree 调度、Gate 2 真实 `git diff` 审计与打回、集成联调与黑盒验收单交付。
- 各施工 Worker（Codex / Pi / Claude Code）在各自隔离 worktree 内先交 ≤30 行 Gate 1 方案获批后施工，仅写入独占范围并在本分支提交。

## 黑盒验收红线

- 实作波次以真实素材、真实桌面/宿主入口、真实模型调用（适用时）、持久化及真实成片回读为门禁，提供候选 SHA、探针/播放器、逐次 `model_attempts` 调用量、Token 和耗时证据。
- 检查[成片性能](../docs/product-requirements.md#14-成片质量与性能)、[运行成功](../docs/domain-model.md#7-taskrun)、[5xx 快速失败](../docs/system-architecture.md#314-调用预算与失败语义)、[零工程语言](../DESIGN.md#43-动作与状态表达)及[旧路径退出](../docs/development-workflow.md#41-产品级迁移与退役)。命中红线退回原波次，先修首因再以同一候选复验。
- 缺真实设备、凭据、授权、产物或证据的必要项保持未验证或阻塞。未经 Gate 3 明确“合并”指令，不得合并 `main` 或推送远端。
