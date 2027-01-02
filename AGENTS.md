# AGENTS.md — 曜核

> 本文件为 Codex 与 Antigravity（`agy`）共用的唯一常驻规则入口（`CLAUDE.md` 指向本文件），严禁另建 `GEMINI.md` 防止重复加载。

曜核是面向企业的私有部署 AI 视频生产系统。销售、客服、内容运营等非技术人员用自然语言交代目标，AI 助手在授权范围内制作视频，用户可随时接手精修。一切以用户能完整、可靠地完成真实创作任务为准；现有代码和测试不代表正确需求。

## 1 命令与目录

环境：Node.js 22（桌面助手跑 Pi 需 22.19+）、pnpm 9.15、Python 3.11、uv、ffmpeg；无独立 typecheck 脚本。

```bash
corepack pnpm install --frozen-lockfile         # 前端依赖
(cd apps/api && uv sync --locked --group dev)   # 后端依赖
cp .env.example .env                            # 本地配置
corepack pnpm dev:api                           # API :8000
corepack pnpm dev:web                           # Web :3000
corepack pnpm --dir apps/desktop dev            # Electron
corepack pnpm test:web-contract                 # Web 契约检查
corepack pnpm test:design-system                # 设计契约（= test:pixel-style）
corepack pnpm test:web                          # 前端 vitest
corepack pnpm test:api                          # 后端全部 pytest（根 pnpm test 不含后端）
corepack pnpm lint:web                          # ESLint
corepack pnpm build:web                         # 前端构建
corepack pnpm check:docs                        # 文档链接/锚点/归档/体积校验
cd apps/api && uvx "ruff==0.15.7" check .       # 后端 lint（同 CI）
```

CI 另行运行：`node --test scripts/yaohe.test.mjs`、`node --test tests/test_assistant_sdk.mjs agent_runtime/tests/*.test.mjs`、`scripts/run-backend-tests.py --suite portable|darwin`、桌面语法检查。

主要目录：`apps/web`（Next.js 15 / React 19）、`apps/api`（FastAPI、媒体执行、`agent_runtime` Pi 宿主桥）、`apps/desktop`（Electron 壳与打包）、`apps/mobile`（Flutter 伴侣端）、`scripts/`、`docs/`、`.agents/roles/`。

## 2 五条原则

1. **模型负责理解，程序负责执行与核验。** 不用固定说法、关键词或正则代替语言理解；权限、费用、数据、版本和结果由程序负责。
2. **先用现成的。** 依次查项目已有实现、Pi 等现有依赖、平台与官方 SDK、成熟开源，最后才自研；以当前版本源码和文档为准。
3. **解决一类问题，不是一个例子。** 对话与文档中的例子仅作说明；修问题找根因并检查同类入口。
4. **结果必须真实且安全。** 不模拟成功、不虚报进度；不重复执行或扣费；结果不明先核查；不丢用户成果和未提交输入；不削弱授权与安全。
5. **复杂性留在系统里。** 用户装完就能用；界面不出现工程语言；能排队、隔离或恢复解决的，不靠禁止用户操作。

## 3 授权与动手

- 讨论、审查、诊断、规划不等于允许修改；明确授权的实施做到底；明确暂停的任务不得自行恢复；局部受阻时继续其他已授权的独立工作。
- 动手前查当前分支、工作树和已有改动，不覆盖他人改动；禁止用 reset、checkout、restore 丢弃改动；源码退役不授予删除用户数据的权限。
- 先查事实，不凭记忆编造接口、能力、实现状态或验收结果；已确认的产品决定持续有效。
- 必须先问用户：自研现有依赖已覆盖的能力（先交对比：已提供什么、缺什么、出处）；改变产品行为、费用或已批准范围；删除数据或不可逆操作；权威文档互相矛盾且无法判定。其余技术细节自行决定。

## 4 文档与阅读

优先级：用户最新明确决定 > 对应权威文档 > 现有代码与测试。总索引见[权威地图](docs/README.md#权威地图)；界面任务先核对 [PRD 功能地图](PRD.md#产品功能地图)与对应模块，再查设计。除追溯历史外不读 `docs/archive/`、`docs/specs/archive/` 和 `output/` 中的旧材料。

| 涉及 | 读 |
| --- | --- |
| 需求、费用 | [产品需求](PRD.md) |
| 界面、对话交互 | [设计规范](DESIGN.md)、[桌面 v6 整页试走](docs/design/prototypes/README.md)、[设计分项与样板状态](docs/design/README.md) |
| 对象、状态、版本 | [领域模型](docs/domain-model.md) |
| 架构、Pi、模型调用、打包 | [系统架构](docs/system-architecture.md) |
| 权限外发、素材知识 | [身份边界](docs/auth-workspace-boundary.md)、[数据治理](docs/data-governance.md) |
| 迁移、退役、验收 | [开发流程](docs/development-workflow.md) |
| 当前冻结与授权 | [活动合同](.project-control/active-contract.md)、[接手入口](.project-control/takeover/README.md) |
| 在途迭代施工单 | [施工单模板](docs/specs/_template.md)、[在途施工单](docs/specs/active/) |

## 架构红线

1. **理解归模型，执行与核验归程序。** 禁止在 `local_edit.py`、`subtitle_completion.py` 及任何别处新增中文句式、关键词或正则意图匹配，也不得把文档/对话示例句当作匹配规则；格式、字段、权限、数据校验可用确定性规则。
2. **尽量复用 Pi 及官方 SDK 的现有能力，不重复自建；** 不得在页面或业务模块另写一套模型厂商、模型目录、价格表或通用协议逻辑；模型目录、价格与能力保持单一来源；验收须用真正交付的安装包，不得以开发机环境代替。
3. **不得把 HTTP 5xx 包装成 `unknown` 交给模型继续推理或重试；** 不得将异常包装为成功、静默吞错、盲目重发可能已生效的请求；错误分支依据错误码/异常类型，不依据异常中文文案。
4. 禁止新增 macOS 独占实现或依赖，Windows 是目标平台之一；普通界面（含报错、通知、悬停、读屏、助手回复）严禁工程语言，不模拟成功、不虚报进度、不编造进度百分比/倒计时、不声称未验证的能力。
5. 未验证的平台发布能力（`verified=false`）不得进入正式发布入口；不得以页面文字判断操作成功；质量检查“不可用（unavailable）”不等于“通过（clean）”。

## 5 模型与费用

- 需要语义理解时合理用模型；不为省调用牺牲理解能力，也不为展示智能化让模型做无价值的确定性工作；已完成的确定性编辑不得自动触发额外推理。
- 禁止重复推理、无效后台调用、无依据的自动重试；失败任务不得自动续跑；费用边界与调用预算按产品需求与系统架构执行，预算不足不得阻断无关本地操作。

## 6 异常与数据保护

- 只为明确契约、真实失败和信任边界加保护；禁止无依据的异常捕获、猜测兼容和重复校验。
- 禁止盲目重发可能已生效的请求，结果未明先按原请求核查；同一请求不得重复执行、写入或扣费。
- 用户已有成果、手动修改和未提交输入必须受保护；不因精简实现削弱认证、授权、安全、可访问性和数据完整性。

## 7 开工与根因

开工前明确用户目标、当前是讨论还是实施、已批准范围、现有入口与事务位置、用户可见验收。用户指出问题时修根因，并查相关组件、调用链、同类入口；同根因、范围可控一并修，其余单列，不擅自扩大范围。

## 8 重构与旧路径退役

重构必须保留有效业务能力、用户数据、授权边界和异常恢复。替换旧实现前明确：①原能力与全部消费者 ②新责任归属 ③唯一写入位置 ④业务等价与改进目标 ⑤数据兼容与回退 ⑥旧路径退出条件。新实现经真实环境验证后，移除旧实现、旧调用方、重复规则与过期测试；不得长期保留两套等价路径，不得用隐藏入口、包装层或静默回退宣称完成。

## 9 测试与验收

### 9.1 测试与验收

- 测试失败先判：需求是否合理、实现是否符合需求、预期是否仍正确；不为保旧测试保留错误设计，不为过测削弱有效断言与安全边界；不凑数、不锁住无业务意义的措辞、调用次数或内部结构，失败先查首因。
- 改动须从真实入口验证到最终结果（真实模型与费用、数据持久化、成片生成/播放/导出、重启恢复、跨端权限隔离）；构建、单测、截图、模拟数据不能单独证明完成。没有证据不得宣称通过；影响安装或依赖时在无开发环境机器上验证安装包；未验证项明确标出。
- 证据逐级记录、不得互相推定：`STATIC_WIRING_CONFIRMED` → `RUNTIME_CALL_CONFIRMED` → `REAL_INTERACTION_CONFIRMED` → `PERSISTED_EFFECT_CONFIRMED` → `REAL_OUTPUT_CONFIRMED` → `END_TO_END_ACCEPTED`。

### 9.2 双向验证

新增限制时同时验证“拦得住”和“不误拦”：防重复提交同时允许新要求；保护电脑草稿同时允许手机独立工作；保护历史记录同时允许原对话继续追问；防重复扣费同时允许查看进度和结果；防覆盖手动修改同时允许继续讨论。

## 10 协作与交付

- 简单或强依赖任务单线程；并行须任务独立、写入互斥、收益明确。每个文件同时只有一位写入负责人（主控也不例外）；子任务完成不代表用户目标完成，主控负责规则、范围、集成、整体质量与最终交付；普通任务不自行增加审批关卡。
- 跨工作树接手先核对主控指定的规则版本与文件所有权，有分歧先核定，不擅同步或覆盖；特性分支不修改 `AGENTS.md`；禁止调用白名单（`codex` / `claude` / `antigravity`）以外的 Agent。
- 三引擎分工：`antigravity`（`agy`）坐镇 `main` 负责主控编排与 UI 视觉裁判；`codex` 负责子 Worktree 重型施工（架构/打包/跨模块）与轻量施工 QA；`claude`（DeepSeek）负责子 Worktree 轻量施工（文案/单测/小修）、重型施工 QA 与文档园艺；细则见 `.agents/roles/orchestrator.md`。
- 优先搜索定位、按需读取；不扫依赖、构建产物、全量日志和无关历史；不重复读未变材料；不堆无用计划与总结。
- 交付说清：做了什么、根因与影响、验证了什么、**什么没验证**、剩余风险。不得以过程数量或代码行数代替用户价值。
- 文档变更须运行 `pnpm run check:docs`：核对相对链接与锚点、归档隔离、`docs/README.md` 登记、体积上限（`AGENTS.md` ≤120 行、`docs/README.md` ≤80 行、单份权威文档 ≤400 行）及无真实 `.env` 入库。

## 按需路由（启动时不全部预读）

以下入口仅在任务点名或命中对应场景时读取；启动阶段不要预加载，归档区 `docs/archive/` 默认禁读：

- 编排拆单、选择执行引擎：`.agents/roles/orchestrator.md`
- 执行 `docs/specs/active/` 中的指定施工单：`.agents/roles/executor.md`
- 跨会话质量审查：`.agents/roles/qa.md`
- 合并回 `main` 后蒸馏经验、归档施工单：`.agents/roles/doc-gardener.md`
- 施工单与经验：[施工单模板](docs/specs/_template.md)、[经验停车区](docs/lessons-inbox.md)
- 视觉与交互红线：[DESIGN.md](DESIGN.md)；全部权威与渐进读取路由：[docs/README.md](docs/README.md)
