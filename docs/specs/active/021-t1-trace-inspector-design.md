# 施工单 021（T1）— 四泳道执行轨迹检查器设计与可交互样板

> 按 `docs/specs/_template.md` 填写。本单仅交付设计文档包、独立可交互 HTML 样板、浅深/窄宽视觉基准截图与自动化复测脚本；**严禁修改任何 `apps/` 业务代码**。

## 目标

- 要达成的用户/工程结果：参照外接盘 Agnes Harness 的交互式轨迹检查器（`/Volumes/Dujiangyan-VM/agnes harness 开源项目`）、`$ai-chat-design` 规范与曜核后端真实读模型（`apps/api/app/agent_runs/contracts.py`、`projection.py`），按主理人拍板的 **选项 B（4 条常驻业务泳道）**，交付对标 A6 标准的轨迹检查器设计专项包（`docs/design/trace/`）、独立可交互 HTML 样板（`docs/design/prototypes/trace/T1/`）、视觉基准图（`docs/design/baselines/trace/T1/`）及离线复测脚本。
- 基线分支与提交：`origin/main` @ `9f64f19c`
- Worktree / 负责引擎：`codex`（在独立子 Worktree `021-t1-trace-design` 施工）
- 跨会话质检：`codex` 完工后由主控在同一子 Worktree 派 `claude`（DeepSeek）按 `.agents/roles/qa.md` 只读复查，再由 `antigravity` 核验交主理人拍板。

## 权威依据与只读参考

- 曜核权威：[PRD.md](../../../PRD.md)、[工作台 §4 轨迹](../../product/workbench.md#4-轨迹回答这条片为什么这样做)、[领域模型 §7 TaskRun](../../domain-model.md#7-taskrun)、[DESIGN.md](../../../DESIGN.md)、[A6 专项（交付范式参考）](../../design/agent-chat/README.md)
- 后端真实契约（只读核对，严禁修改）：`apps/api/app/agent_runs/contracts.py`、`apps/api/app/agent_runs/projection.py`
- 外部只读参考（严禁修改源目录）：
  - `~/.codex/skills/ai-chat-design/SKILL.md`
  - `/Volumes/Dujiangyan-VM/agnes harness 开源项目/packages/web-units/src/trace-*.ts(x)`
  - `/Volumes/Dujiangyan-VM/agnes harness 开源项目/packages/web/public/styles/06-trace.css`

## 7 项核心交付要求（选项 B）

1. **宿主三栏融合与视图切换**：
   - 作品态中栏常驻 A6 对话栏，右侧顶栏固定「剪辑｜轨迹」分段切换 + 全宽/还原（兼容无剪辑会话下的「对话｜轨迹」切换）；切换时保留当前会话、草稿、阅读位置与选中对象。
   - 支持从 A6 回答底部轨迹图标定位特定轮次，支持详情面板「在对话中查看」反向定位中栏原消息。
2. **顶部统计与筛选**：
   - 展示真实的**实际耗时**（严禁把并发调用简单累加为用户等待时长）与**累计调用耗时**、用户轮次、模型调用次数、工具/作业次数与异常数量。
   - 提供按泳道/事件类型胶囊筛选、关键词搜索与上/下步进、全部展开/折叠、版本与作用域切换（「本轮 / 全部轮次」；查看旧版如第 3 版时醒目提示“正在查看第 3 版记录 · 当前剪辑第 4 版”，不切走当前编辑版）。
3. **四条常驻业务泳道交互式时间轴（选项 B，沿用 Agnes 紧凑胶囊美学与算法）**：
   - 常驻 4 条业务泳道：**理解**（蓝紫）、**检索**（绿）、**剪辑与合成**（琥珀）、**核验与导出**（青；错误态统一红褐提示）；整块高度保持极紧凑（约 96px，可一键收起/展开）。
   - 完整实现 4 种时间轴模式：**记录顺序 / 压缩空闲（>120ms 自动压缩） / 记录时间 / 实际耗时**；保留最小可点宽度与零时长圆点标记（避免短步骤点不到）。
   - 支持鼠标悬停预览名称/耗时/状态、点击选中、拖拽框选时间范围、滚轮缩放、水平平移、密集事件聚合、以及清除筛选恢复完整视图。
4. **按轮次分组的事件记录列表**：
   - 每行包含：步骤编号、泳道/事件轻色胶囊、可读业务中文摘要（零工程语言）、执行状态图标与等宽耗时。
   - 支持展开折叠、父子调用、异常快速定位、键盘上下切换以及大规模记录（100+ 步）虚拟滚动。
5. **三方联动 + 右侧可拖拽调宽动态详情检查器**：
   - 点击泳道色块 → 高亮色块 → 自动展开所属轮次与必要父级节点 → 滚动定位并高亮列表记录 → 打开/更新右侧可拖拽调宽详情检查器；点击列表记录反向定位时间轴。
   - 详情顶部展示事件标题、**7 态业务状态（已申请 / 已批准 / 已执行 / 已完成 / 部分完成 / 执行失败 / 结果未知，缺证据明确标“待核实”）**、耗时、所属轮次/步骤、真实时间、关闭与「在对话中查看」。
   - 按事件类型动态生成最先想看的 4 条事实（`factsFor` 模式，缺失自动省略不填假零）与标签页：
     - 用户输入/理解：`内容`、`来源与引用`
     - 检索/上下文：`来源与原文`（含手册页码、素材源区间、型号/权限缺口）、`内容`
     - 模型规划：`公开回复`、`用量与费用`（实测/估算/待核对分列）、`依据与来源`、`请求内容`（仅授权技术详情层脱敏展开）
     - 剪辑/媒体工具：`业务结果与前后对比`（缩略图/保留的人工手调）、`来源与版本`、`脱敏参数`（按权限）
     - 审批/质检/导出：`审批对象`、`权限范围`、`人工决定`、`执行回执`
6. **三层信息与安全红线**：
   - 严格区分**工作摘要 / 完整轨迹 / 技术详情**（技术详情按权限开放并脱敏）。
   - **彻底杜绝** Agnes 截图中的英文思维链、原始命令行、本机绝对路径泄露；普通业务视图零工程语言；严禁暴露模型内部推理、密钥、受限文件或未经授权的原始上下文。
   - 克制桌面生产力美学（极细 1px 分隔线、紧凑行高、低饱和色彩、零多余卡片嵌套、浅/深双主题、820px 右侧常规宽与 1380px 全宽均无挤占溢出）。
7. **同源场景覆盖、视觉基准与自动化复测**：
   - 使用同一组结构化事件数据源，验证时间轴、列表、详情面板与原始对话之间的一致性，覆盖：**短回答、多步并发、工具失败、审批等待、质检留黑人工接受、取消/中断恢复、旧版（第 3 版）回查、多助手协作、超长轨迹（100+ 步虚拟滚动）**。
   - 对标 `docs/design/agent-chat/replay-a6.sh`，交付离线校验与无头浏览器/Playwright 复测脚本（如 `docs/design/trace/replay-t1.sh`），以及浅/深、820px/1380px 关键场景截图至 `docs/design/baselines/trace/T1/`。

## 允许修改的文件目录

- `docs/design/trace/`（新建完整设计文档包）
- `docs/design/prototypes/trace/T1/`（新建独立可交互 HTML 样板、源码、示例数据、构建与测试脚本）
- `docs/design/baselines/trace/T1/`（新建浅深与窄宽视觉基准图）
- `docs/design/README.md`、`docs/design/experience.md`、`docs/README.md`（仅登记 T1 样板入口，保持体积上限通过 `check:docs`）
- `docs/specs/active/021-t1-trace-inspector-design.md`（完工时更新验收勾选与 6 级证据栏）

## 明确不做什么

- 严禁修改任何 `apps/` 业务代码、`AGENTS.md`、`PRD.md`、`DESIGN.md` 或现有 A6 文件（`docs/design/agent-chat/`、`docs/design/prototypes/agent-chat/`、`docs/design/baselines/agent-chat/`）。
- 严禁修改外接盘 `/Volumes/Dujiangyan-VM/agnes harness 开源项目/` 任何文件。
- 严禁在未获正式接入授权前把原型代码/脚本引入正式页面。
- 严禁推送远端或合并 `main`；改动留在本子 Worktree 分支上。

## 验收勾选清单

- [x] `docs/design/trace/` 文档完整覆盖布局、四泳道算法与交互、轮次列表、动态详情检查器、7 态追溯、三级安全脱敏与后端 `TrajectoryProjection` 映射（说明缺口，不虚构已有接口）。
- [x] `docs/design/prototypes/trace/T1/` 为独立可交互 HTML 样板，离线可打开，完整支持 4 种时间轴模式、框选缩放平移、三方联动、可调宽检查器、浅深主题与 820/1380px 适配。
- [x] 同源事件数据覆盖短回答、多步并发（实际耗时 ≠ 累计耗时）、工具失败、审批等待、质检留黑人工接受、取消/中断恢复、旧版（第 3 版）回查、多助手协作与 100+ 步虚拟滚动。
- [x] 无内部思维链、密钥、原始命令行或本机绝对路径泄露，普通视图零工程语言。
- [x] `docs/design/baselines/trace/T1/` 产出浅深双主题与窄宽关键截图，复测脚本实跑通过，`corepack pnpm run check:docs` 通过。
- [x] 未越界修改非授权文件。

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。

- [x] `STATIC_WIRING_CONFIRMED`：文档结构、链接锚点与后端 `TrajectoryProjection` 字段核对证据见[映射与缺口](../../design/trace/mapping.md)。已核对真实响应类 TrajectoryProjectionResponse，离线脚本只读检查 10 个契约及投影类型的关键字段。文档链接与锚点检查通过。
- [x] `RUNTIME_CALL_CONFIRMED`：样板构建、离线校验与脚本自动化交互测试见[复测说明](../../design/trace/acceptance.md)。Node.js 22.23.2 构建与源码一致性通过，九组示例验证通过，并发实际跨度 12.91 秒、累计调用 15.24 秒。未发出外部请求。
- [x] `REAL_INTERACTION_CONFIRMED`：浏览器实测交互与截图见[整屏证据](../../design/trace/acceptance.md#整屏证据)。离线无头 Chrome 159.0.8154.113 实测 1260×900 右侧 820px 和 1380×900 全宽双主题，另测 820×680 全宽和 1260×700 阅读保持。四模式、框选缩放平移、双向定位、调宽、权限示意、切换还原、异常与 121 步虚拟滚动通过。仅证明样板交互。
- [ ] `PERSISTED_EFFECT_CONFIRMED`：不适用（纯设计样板，未接业务存储）
- [ ] `REAL_OUTPUT_CONFIRMED`：不适用（纯设计样板，无成片产物）
- [ ] `END_TO_END_ACCEPTED`：待 `claude` 只读复查与主理人试走拍板。正式应用、真实权限、持久化、模型计费、成片与跨端未验证，属于后续接入范围。

### 验证命令与结果

```bash
node docs/design/prototypes/trace/T1/build.mjs
sh docs/design/trace/replay-t1.sh --check
sh docs/design/trace/replay-t1.sh --capture
sh docs/design/trace/replay-t1.sh
corepack pnpm run check:docs
```

以上命令实跑通过。八张 PNG 为浏览器实拍。原型只演示对话交接和剪辑现场，未实现发送、制作和真实鉴权。
