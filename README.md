# 曜核 · Yaohe Studio

面向企业一线业务、销售、客服和专业运营的私有化 AI 视频工作室，支持自主制作与专业剪辑接管。长期产品形态及当前主线见[产品需求](PRD.md)。

## 当前开发入口

| 要了解什么 | 入口 |
| --- | --- |
| 当前授权、在途施工与冻结范围 | [活动合同](.project-control/active-contract.md) |
| 产品需求、功能地图和分阶段验收 | [产品总纲](PRD.md) · [功能地图](PRD.md#产品功能地图) · [链接导入](PRD.md#31-从一条链接到下一条作品) |
| 版本、运行、媒体作业和产物 | [领域模型](docs/domain-model.md) |
| 双视图共编与用户可见状态 | [设计规范](DESIGN.md) |
| Pi、业务用例、模型和媒体存储 | [系统架构](docs/system-architecture.md) |
| 黑盒验收与文档权威 | [开发流程](docs/development-workflow.md)、[权威地图](docs/README.md#权威地图) |
| 实施跟踪、审查和自动检查 | [GitHub Issues](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues)、[PR](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/pulls)、[CI](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/actions) |

开发工作树、主分支与安装包各自按实际提交和候选证据核对。

## 仓库结构

```text
apps/web       Next.js 工作台
apps/api       FastAPI、领域仓储、模型适配和视频处理
apps/desktop   Electron 壳、打包与发布配置
apps/mobile    Flutter 手机伴侣，版本边界见产品需求
supabase       分发模式所需的数据库迁移
docs           当前有效的产品与安全文档
```

## 本地开发

需要 Node.js 22、pnpm 9.15、Python 3.11、uv 和 ffmpeg。

```bash
corepack pnpm install --frozen-lockfile
cd apps/api && uv sync --locked --group dev && cd ../..
cp .env.example .env
```

分别启动：

```bash
corepack pnpm dev:api
corepack pnpm dev:web
```

访问 `http://localhost:3000`。桌面开发和打包见 [`apps/desktop/README.md`](apps/desktop/README.md)。
旧 Episode 自动化 Worker 不属于当前默认运行链，不要为本地开发单独启动。
自动任务的范围见产品需求，实际运行入口以当前代码和对应验收为准。

## 配置

完整模板见 [`.env.example`](.env.example)。身份模式必须显式选择；账号和
workspace 边界见
[`docs/auth-workspace-boundary.md`](docs/auth-workspace-boundary.md)。密钥不得提交到
Git、文档、截图或日志；`.env*` 默认忽略，只跟踪 `.env.example`。

## 验证

以下为可选命令入口，不是每次修改需要顺序执行的清单；按[最小验证矩阵](docs/development-workflow.md#7-最小验证矩阵)选择本次风险对应的检查，优先定位到相关测试。

```bash
corepack pnpm run test:web-contract
corepack pnpm run test:design-system
corepack pnpm run test:web
corepack pnpm run lint:web
corepack pnpm run build:web
corepack pnpm run test:api
```

涉及 UI 时必须遵循 [`DESIGN.md`](DESIGN.md)。涉及发布时以实际 workflow
和 [`apps/desktop/RELEASE.md`](apps/desktop/RELEASE.md) 为准。

## 文档

权威关系和渐进式加载路由见 [`docs/README.md`](docs/README.md)。历史计划、
旧审查快照和阶段性截图使用 Git、PR、Actions 或 Release 追溯。
