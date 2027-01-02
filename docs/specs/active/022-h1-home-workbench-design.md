# 施工单 022（H1）— 首页与新建创作独立设计专项包与离线样板

> 按 `docs/specs/_template.md` 填写。纯设计文档与离线单文件 HTML 样板，零 `apps/` 业务代码改动。先交付完整设计规格与可交互样板，经 `claude` 只读质检 + `antigravity` 视觉走查 + 主理人拍板后，再另立实施施工单接入 `apps/web`。

## 目标

- 要达成的用户/工程结果：围绕曜核一级入口「首页与新建创作」交付完整设计专项包（规格 + 真实字段映射与缺口 + 可交互离线 HTML 样板 + 浅深/宽窄视觉基准图 + 回放检查脚本），完整回答三个核心用户问题：
  1. **新用户进来，如何开始第一条视频？**（可折叠/可跳过的新手 5 分钟准备条 + 居中 A6 基准输入器与单行工具栏 + 3 张零门槛起步卡片 + 已有企业资料库时的温和可复用资产提示）
  2. **老用户回来，如何迅速继续昨天的工作？**（自动置顶「继续最近工作」：1 张主接续卡 + 4–6 条紧凑行，如实区分草稿/可播封面状态、版本号、最后一步、昨天未发草稿标示与单一「继续」主按钮；配合左侧 220px 栏的最近、分组与全局搜索 `Cmd/Ctrl+K`）
  3. **多个任务同时执行时，如何知道哪些事情需要自己处理？**（对齐 `DESIGN.md §4.3` 四组与 `HomeRunProjectionResponse` / `HomeAggregation`：顶部条件显露「需要你处理」收件箱汇总 `needs_confirmation` 与 `failed/cancelled/unknown` 并附安全恢复动作；紧凑可展开「正在后台处理」条带展示真实阶段/排队原因且零假百分比；「最近完成」区分草稿已保存与可播成片并支持批量组单条补做；顶部四组计数筛选在读取失败时如实标示未知与重读入口，绝不将未知填成 0）
- 基线分支与提交：`main` @ `e6627006`
- Worktree / 负责引擎：`codex`（独立子 Worktree，设计专项包与离线单文件样板）
- 跨会话质检：文档与契约只读质检 `claude`（按 `.agents/roles/qa.md`）；视觉走查 `antigravity`（对照 `DESIGN.md`、`docs/design/baselines/agent-chat/A6/` 与 `H1` 浅深/宽窄基准图）

## 关联权威依据

- 产品总纲与功能地图：[PRD.md §4.1](../../../PRD.md#41-首次使用与按需设置)、[PRD.md §4.2](../../../PRD.md#42-对话与操作习惯)、[PRD.md §4.3](../../../PRD.md#43-模式-a-口播精剪与企业素材混剪)、[PRD.md §4.4](../../../PRD.md#44-模式-b-零拍摄知识驱动成片)
- 工作台与首页口径：[工作台 §1](../../product/workbench.md#1-独立管理与作品创作)、[工作台 §3](../../product/workbench.md#3-长任务与会话隔离)
- 设计总纲与状态分组：[DESIGN.md §2.1](../../../DESIGN.md#21-导航与上下文保持)、[DESIGN.md §3](../../../DESIGN.md#3-视觉系统)、[DESIGN.md §4.3（TaskRun 四组）](../../../DESIGN.md#43-动作与状态表达)、[DESIGN.md §5.1（首页与创作入口）](../../../DESIGN.md#51-首页与创作入口)
- 复用基准：[A6 作品主对话总览](../../design/agent-chat/README.md)、[A6 整屏基准](../../design/baselines/agent-chat/A6/workspace.png)、[A6 组件尺度](../../design/agent-chat/components.md)、[T1 专项组织参照](../../design/trace/README.md)
- 真实接口与只读源码参照（禁止修改）：
  - `apps/api/app/agent_runs/projection.py`（`HomeRunProjectionResponse`、`HomeRunCard`、`GET /api/agent-runs/home`）
  - `apps/web/src/lib/types/home.ts`（`HomeAggregation`、`GET /api/production/home?days=7|30`）
  - `apps/web/src/components/HomeWorkspace.tsx`（了解现行结构与旧入口承接，禁止修改）

## 核心交付要求

1. **设计规格目录 `docs/design/home/`**：
   - `README.md`：总览、三个核心问题的入口解法、竞品/标杆与现有组件取舍依据（按 `DESIGN.md §1.3` 记录来源与证据类型，不编造未核实信息）、跳转表；
   - `onboarding.md`：新用户 5 分钟准备条（可折叠/可跳过、空库 vs 已有企业资料库）、居中 A6 输入器与 3 张零门槛起步卡片（零示例假话/零宣传语）、附件/链接/语音起稿边界；
   - `resume-and-triage.md`：老用户「继续最近工作」（主接续卡 + 紧凑行、草稿/封面真实性、未发草稿提醒、单主动作）、多任务并发分诊（「需要你处理」条件收件箱、后台处理条带、最近完成区分草稿保存 vs 可播成片、批量组单条补做、顶部四组计数/筛选与读取失败未知态）；
   - `mapping.md`：逐字段核对 `HomeRunProjectionResponse`（`groups` / `counts` / `next_cursor` / `has_more` / `search` / `state` / `kind` / `updated_after`）与 `HomeAggregation`（`counts` / `trend` / `device_queue` / `storage` / `entries` / `unknown`），明确标出样板中的演示替代字段与未来接真实代码需补齐的 **2 项后端投影缺口**（① 昨天未发草稿标示；② 批量组进度汇总如 `2/3 完成`）及其他如实发现的缺口；
   - `acceptance.md`：6 类场景走查矩阵、键盘与焦点、1024×700 与 1440×900 宽窄屏、浅深主题、视觉基准清单与未验证项；
   - `replay-h1.sh`：离线验证脚本（支持 `--check` 模式校验单文件体积、零外链/CDN、零绝对本机路径、零工程语言泄露及场景完整性，并可按环境复拍基准截图）。
2. **离线单文件可交互原型 `docs/design/prototypes/home/H1/曜核-首页-H1.html`**：
   - 严格单文件离线可打开，零外部 CDN、零网络请求、零 `/Users` 或 `/Volumes` 绝对路径、零工程语言（接口名、枚举值、内部 ID、报错栈、假百分比、倒计时、闪烁 AI 装饰均不得进入普通界面）；
   - 居中起稿输入器必须严格对齐 **A6 基准**（`docs/design/baselines/agent-chat/A6/workspace.png`：`＋ | Auto ▾（三档渐变滑轨）| 弹性留白 | 容量环 + 模型 + 思考强度 | 语音 | 实心圆发送`），不得复用 T1 左栏的简化占位输入器；
   - 左侧 220px 管理栏保留「新建创作 / 企业资料库 / 技能与连接器 / 定时任务 / 发布与数据」5 个一级入口 + 「最近」「分组」+ 底部成员/通知/设备与成员/设置；顶栏支持 `Cmd/Ctrl+K` 搜索示意；
   - 内置至少 **6 个连贯可切换场景**（放在低干扰评审切换器内，明确标示“离线示例数据”）：
     1. 新用户空库冷启动（可折叠/跳过 5 分钟准备条 + A6 居中输入器 + 3 张起步卡）；
     2. 新用户进入已有素材的企业工作区（温和提示可复用资产数量，引导首条复用创作）；
     3. 老用户回归（置顶 1 张主接续卡含未发草稿与未导出修改标示 + 4–6 条紧凑近期行）；
     4. 多任务并发与分诊（顶部条件显露「需要你处理」含待确认与失败安全恢复、紧凑可展开后台处理条带无假 %、批量组部分受阻支持单条补做）；
     5. 部分接口读取失败（四组计数/排队读不到时诚实显示「未知」与重读入口，绝不显示 `0` 或假空态）；
     6. 安静无待办态（全部顺利、无「需要你处理」噪音条，只留轻量起稿与继续入口）。
   - 支持浅色 / 深色主题切换、四组筛选点击联动、展开/折叠准备条与后台条带、键盘可达焦点与 `Esc` 退出浮层。
3. **视觉基准截图 `docs/design/baselines/home/H1/`**：
   - 使用无头浏览器从离线 HTML 实拍高清 PNG（覆盖浅色 / 深色、`1024×700` / `1440×900`，至少包含核心代表场景：新用户冷启动、老用户回归、多任务分诊、读取失败未知态），检查无截断、无横向溢出、无双框套卡、对比度清晰。
4. **索引登记（仅限以下最小链接更新）**：
   - `docs/design/README.md`（在「样板与验收依据」表登记 H1 设计候选，注明示例数据、未接入业务）；
   - `docs/design/experience.md`（在需求到原型对应行补充 H1 链接，不删改 A6/T1/v10 既有结论）；
   - `docs/README.md`（在权威地图中补一行 H1 登记，确保 `check:docs` 通过且总行数 ≤ 80 行）。

## 允许修改的文件目录

- `docs/design/home/`（新建专项规格目录与 `replay-h1.sh`）
- `docs/design/prototypes/home/H1/`（新建离线单文件原型 `曜核-首页-H1.html` 及必要的生成/校验脚本）
- `docs/design/baselines/home/H1/`（新建视觉基准 PNG）
- `docs/design/README.md`（仅登记 H1）
- `docs/design/experience.md`（仅补充 H1 引用）
- `docs/README.md`（仅登记 H1，严守 ≤ 80 行）
- `docs/specs/active/022-h1-home-workbench-design.md`（仅填写底部完工证据栏）

## 明确不做什么

- 严禁修改任何 `apps/` 目录文件（含 `apps/web`、`apps/api`、`apps/desktop`、`apps/mobile`）。
- 严禁修改 `AGENTS.md`、`PRD.md`、`DESIGN.md`、`docs/design/agent-chat/`、`docs/design/trace/`、`docs/design/prototypes/agent-chat/`、`docs/design/prototypes/trace/`、`docs/design/baselines/agent-chat/`、`docs/design/baselines/trace/`。
- 不向 `main` 提交或合并，不推送远端；改动保留在独立子 Worktree 分支上等待跨引擎 QA 与视觉走查。
- 活动文档不得链接 `docs/specs/archive/` 或 `docs/specs/active/022-h1-home-workbench-design.md`（防止归档后死链）。

## 验收勾选清单

- [ ] 完整回答新用户冷启动、老用户继续昨天、多任务并发分诊三个核心问题。
- [ ] `docs/design/home/mapping.md` 如实核对 `HomeRunProjectionResponse` 与 `HomeAggregation`，明确记录 2 项真实后端缺口及示例字段边界。
- [ ] 居中起稿输入器对齐 A6 基准，单行工具栏与三档渐变滑轨完整可用，未复用 T1 占位输入器。
- [ ] 离线 HTML 零外链/CDN、零 `/Users`/`/Volumes` 路径、零普通界面工程语言、零假百分比或倒计时；6 个连贯场景可切换且浅深/宽窄均可操作。
- [ ] `docs/design/baselines/home/H1/` 实拍覆盖浅深主题、`1024×700` 与 `1440×900` 关键场景；`sh docs/design/home/replay-h1.sh --check` 与 `corepack pnpm run check:docs` 全部通过。
- [ ] 零 `apps/` 改动；按 6 级证据链如实记录（原型不得宣称持久化、真实产物或端到端验收通过）。

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。

- [ ] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：
- [ ] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：

### 验证命令与结果

```bash
corepack pnpm run check:docs
sh docs/design/home/replay-h1.sh --check
```
