# 曜核 14–21 天架构重构冲刺

起始基线为 `main@c728e0e8`，Wave 0 已在 `main@fb8f580a`（标签 `wave-0-accepted`）验收合并。本合同是 2026-12-22 启动的唯一活动合同，当前已进入 **Wave 1（Day 2–4）施工授权**。目标是在 Apple Silicon 完整走通桌面核心创作，再交付 [Windows 独显盒子](../docs/product-requirements.md#13-交付设备平台与待定选项)。战略、领域、设计、架构与验收分别按[权威地图](../docs/README.md#权威地图)读取。

## 波次与交付

| 波次 | 状态 | 时间 | 交付与门禁 |
| --- | --- | --- | --- |
| Wave 0 | 已验收（`wave-0-accepted`） | Day 1 | 权威重写、归档旧计划与看板、消解 8 处矛盾 |
| Wave 1 | **当前授权施工** | Day 2–4 | 在 Mac 止血降本，完成 `#520` 与死信箱修复、单一 5 态 `TaskRun` 与 500 零空转、模式 A 紧凑文稿精剪 Skill 与全云端工具发现、Mac VideoToolbox 硬件加速导出与打包清债。通过黄金用例 1、6、7 的 Mac 部分 |
| Wave 2 | 待授权 | Day 5–9 | 在 Mac 交付实时预览、文稿审片、专业精修切换和语义编译，退出新增正则路径，验证用例 2、5 的接管部分 |
| Wave 3 | 待授权 | Day 10–14 | 在 Mac 完成模式 A 混剪、模式 B 中英文及授权配音，加入可采纳的精修偏好建议，复验用例 1–7 在 Mac 上适用的完整核心体验 |
| Wave 4 | 待授权 | Day 15–21 | 消除存量 macOS 独占依赖，完成 Windows 独显样机打包、CUDA/NVENC 与 Windows 真机适配。在真实 Windows 盒子复验用例 1–7，并以用例 8 完成手机伴侣并发、恢复、文件播放和保存 |

黄金用例详见[真实黑盒门禁](../docs/development-workflow.md#71-重构冲刺黄金黑盒用例)。按波次串行验收，前一波达到本轮门禁并由项目负责人确认后才开启下一波。

## Wave 1 独占写入范围（单文件单一写入人）

| 子包 | Worktree | 负责人 | 独占写入范围 |
| --- | --- | --- | --- |
| 1A · 止血 `#520`、原子单事务与死信箱 | `wave-1a-tx-deadletter` | Codex | `apps/api/app/creation/editing/metadata_use_case.py`、`apps/api/app/creation/storyboard_regeneration.py`、`apps/api/app/creation/editing/exact_preview_use_case.py`、`apps/api/app/assistant/inputs.py`、`apps/api/app/assistant/conversation_routes.py` 及 `apps/api/app/creation/editing/` 下同根因可空 `.strip()` 点位（不触碰 1B/1C/1D 文件） |
| 1B · 单一 5 态 `TaskRun`、500 熔断与真实观测 | `wave-1b-taskrun-circuit` | Codex | `apps/api/app/agent_runs/*`、`apps/api/app/main.py`、`apps/api/app/conversation_repository.py`、`apps/api/app/assistant/projection.py`、`apps/api/app/config.py`、`apps/api/agent_tools/diary/transport.ts`、`apps/api/agent_tools/diary/direct-edit-tools.ts`、`apps/api/agent_runtime/host.mjs` |
| 1C · 模式 A 紧凑文稿精剪 Skill 与全云端工具发现 | `wave-1c-semantic-trim` | Pi | 新增 `apps/api/app/creation/skills/*`、`apps/api/agent_runtime/session.mjs`、`apps/api/agent_runtime/skills/source-speech/SKILL.md`、`apps/api/agent_tools/controlled_codemode.ts`、`apps/api/agent_tools/diary/schemas.ts`、`apps/api/agent_tools/diary/typed-edit-tools.ts`、新增 `apps/api/agent_tools/diary/semantic-trim-tools.ts`、`apps/api/agent_tools/diary/registration.ts` |
| 1D · 跨平台硬件加速导出与打包清债 | `wave-1d-hw-export` | Codex | 新增 `apps/api/app/media_encoder.py`、`apps/api/app/montage.py`、`apps/api/app/creation/subtitle_delivery_sidecar.py`、`apps/api/app/creation/picture_leaf_reuse.py`、`apps/api/pyinstaller.spec` |
| 总控集成与监理 | 协调主控工作树 | Chief Architect | `.project-control/active-contract.md`、集成阶段 `apps/api/app/main.py` 路由挂载（2 行）、Wave 1 验收通过后按规归档 `docs/agent-run-migration.md` |

## 冻结与变更

- 定时任务/自主选题调度、外部信息源爬虫、多平台发布与数据看板、离屏 HTML 动效模板、Remotion、复杂调色与特效扩展、50 小时单片指标、CLI/MCP/飞书/钉钉扩展、口型增强，以及外围认证重构属于本轮冻结范围。已有用户数据和历史回读继续受保护，默认导航按[设计规范](../DESIGN.md#21-导航与上下文保持)处理。
- 禁止在 `local_edit.py` / `subtitle_completion.py` 新增中文正则补丁；禁止新增 macOS 独占实现或依赖；冻结新增高 `monkeypatch` 内部契约单测。
- 手机伴侣适配、Windows 实机与并发联调仅在 Wave 4。所有新增实现遵循[平台适配](../docs/system-architecture.md#3121-内存压力任务预算与平台适配)；已有平台差异只能沿共同契约收敛。交接包留在仓库外，严禁复制或提交进仓库。

## 协同与三道硬关卡

- 项目负责人裁定范围、样板及波次通过（Gate 3），确认真实用户旅程并授权合并 `main` 与下一波。
- 总控首席架构师与独立监理负责拆包、Gate 1 方案审查放行、Orca 隔离 worktree 调度、Gate 2 真实 `git diff` 审计与打回、集成联调与黑盒验收单交付。
- 各施工 Worker（Codex / Pi / Claude Code）在各自隔离 worktree 内先交 ≤30 行 Gate 1 方案获批后施工，仅写入独占范围并在本分支提交。

## 黑盒验收红线

- 实作波次以真实素材、真实桌面/宿主入口、真实模型调用（适用时）、持久化及真实成片回读为门禁，提供候选 SHA、探针/播放器、逐次 `model_attempts` 调用量、Token 和耗时证据。
- 检查[成片性能](../docs/product-requirements.md#14-成片质量与性能)、[运行成功](../docs/domain-model.md#7-taskrun)、[5xx 快速失败](../docs/system-architecture.md#314-调用预算与失败语义)、[零工程语言](../DESIGN.md#43-动作与状态表达)及[旧路径退出](../docs/development-workflow.md#41-产品级迁移与退役)。命中红线退回原波次，先修首因再以同一候选复验。
- 缺真实设备、凭据、授权、产物或证据的必要项保持未验证或阻塞。未经 Gate 3 明确“合并”指令，不得合并 `main` 或推送远端。
