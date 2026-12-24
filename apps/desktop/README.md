# macOS 桌面应用

Electron 负责启动本地 Next.js 和 FastAPI API，并管理窗口、端口、日志和子进程生命周期。

本文件的现有构建命令针对macOS；Windows适配与独立实机验收要求见[产品需求§1.3](../../docs/product-requirements.md#13-交付设备平台与待定选项)。不能仅增加electron-builder目标就宣称支持：媒体执行与进程回收、平台内存监测及模型后端必须满足[架构§3.12.1](../../docs/system-architecture.md#3121-内存压力任务预算与平台适配)，并取得本平台真实产物和恢复证据。

**随包运行时（R3）**：`build:runtime` 在打包前把匹配的 Node.js 22.24.0 与 Pi 1.10.0 物化到 `Contents/Resources/node` 与 `Contents/Resources/pi`（Pi 采用官方 managed-install 布局，`apps/api` 的 SDK 解析路径不变）。打包版把 `AI_VIDEO_DIARY_PI_EXECUTABLE` 固定到随包 `pi` 启动器、把 `AI_VIDEO_DIARY_PI_NODE_EXECUTABLE` 固定到随包 `node/bin/node`，并把随包 `node/bin` 前置到 `PATH`；体检、对话执行、模型目录、上下文容量与发送前读取全部按包内 Node 解析，包内 Node 缺失或不可执行时报 `pi_node=missing` 并停用对话，不回退到用户的全局安装或个人配置。开发模式仍从 PATH、Pi 官方安装器或 nvm 解析 `pi`（也可在私密运行配置中设置 `AI_VIDEO_DIARY_PI_EXECUTABLE`）。缺失时对话入口会明确报错，原有精确编辑入口仍可使用。对话会话写在所配置模型盘的同级 `agent/` 目录。

**正式交付目标**：正式桌面产品须随包携带匹配的 Pi SDK、Node 运行时、生产依赖、工具与资源，启动检查和实际执行使用同一份经核验的包内资源，不回退到用户的全局安装或个人配置；验收须用真正交付的安装包，不得以开发机环境代替。要求见[产品需求§1.3](../../docs/product-requirements.md#13-交付设备平台与待定选项)与[架构§5.1.2](../../docs/system-architecture.md#512-桌面助手独立交付)。R3 已把随包资源接入构建与运行接线；干净机器双击安装包的端到端验收仍待独立测试者用真实安装包完成。

业务工具入口为`apps/api/agent_tools/diary_tools.ts`，其`diary/`与`materials/`子目录须保持原结构一同打包；工具体检沿实际相对导入链核验文件。Python宿主入口为`apps/api/app/assistant_pi.py`，具体进程、停止、上下文及回执投影由`app/assistant/`拥有，HTTP工具仍消费原业务API。

`build:programmatic`把CLI与MCP的运行依赖合并到两个独立ESM入口，构建时进入`Contents/Resources/programmatic/`并计入候选身份。它们连接应用已启动的API，不启动第二套制作服务。安装包为对话助手随带的 Node/Pi 不注册为全局命令；CLI 与 MCP 的安装和运行方式见[CLI说明](../../docs/cli.md)。必须分别验生成入口与实际安装包。

**开发环境的临时准备**：打包版无需此步骤。开发模式安装 Node.js 22.19 或更高版本后，按运行桥要求安装 `@earendil-works/pi-coding-agent@1.10.0`，不要无版本安装或把本机最新版本当作兼容性证明。用 `node --version` 和 `pi --version` 核对实际程序，再重新打开应用。运行时升级和复用原则见[架构第3.15节](../../docs/system-architecture.md#315-pi-复用与视频创作-agent)；体检分别显示 Pi、Node 和业务工具文件状态，仅阻断所依赖能力。文件就绪和 Key 已保存都不等于模型请求或业务工具成功，仍需实际验证。

## 开发环境

需要 Node.js 22、pnpm 9.15、Python 3.11、uv 和 ffmpeg。先在仓库根目录安装依赖：

```bash
corepack pnpm install --frozen-lockfile
cd apps/api && uv sync --locked --group dev
```

开发时分别启动 API、Web 和 Electron：

```bash
corepack pnpm dev:api
corepack pnpm dev:web
corepack pnpm --dir apps/desktop dev
```

首次准备本机制作能力时，在“设备设置 → 运行 → 基础媒体准备”选择视频规格，等待原准备完成后核验启用。页面支持退出后查询原请求，不需要手填资源预算；当前 CPU 准备支持 macOS。基础媒体准备不包含模型测量：配音和故事板仍按当前任务通过原设备准备入口分别处理，准备完成不会批量启动已有作品。明确要求制作、因缺少基础设备档等待的原指令，会在权限和版本核验通过后继续。

视觉组件在“视频模板”中预览、修改参数或源码并另存版本，在作品的图文编辑区添加。动画图层使用固定源码和参数，可调整位置、层级与关键帧，沿原时间线撤销；整片组合用于独立的新主题，不复制旧作品正文和完成状态。准备时填写总图层数及其中的动画模板数；需要原生程序制作时选择“同时准备程序化制作”。缺依赖会明确拒绝，不自动更换模板或执行环境。

## 本地构建

```bash
corepack pnpm --dir apps/desktop build:mac
```

该命令会构建 Next.js standalone、PyInstaller API 和 Electron 包。产物位于 `apps/desktop/dist/`，该目录不进入 Git。当前打包客户端只启动 API 和 Web；遗留 Worker 不进入默认构建或包资源。

桌面UI改动必须先集成到本次固定源码，再重新执行 `build:web`，把新的 `standalone-bundled/apps/web` 随包交付；不能复用旧候选的Web产物或把独立设计预览当成产品UI。打包后核对包内Web输入摘要与本次生成的构建身份，并在该包中验证实际界面。保留当前认证模式及其构建配置，不能因重建前端而从Supabase静默改为local。

本机 Python/OpenSSL 和 CPU 架构差异容易产生只能在构建机运行的二进制。发给测试者时，应优先使用 GitHub Actions 的原生 arm64/x64 内测构建，而不是随手转发本机构建。

## 运行结构

`main.js`组装生命周期、窗口与IPC；`runtime/service-supervisor.js`拥有服务监督，`lifecycle-log.js`与`output-logging.js`拥有日志，`configuration.js`与`build-identity.js`读取运行配置和候选身份。素材导入、原生文件和媒体保存分别由`material-import.js`、`native-files.js`与`native-media.js`实现，`ipc-handlers.js`只注册对应边界；窗口、菜单和更新由各自模块组织。`runtime/`源文件同时进入包资源和候选输入摘要。

```text
Electron main
├── Next.js standalone（Electron utility process）
├── FastAPI api-server
└── BrowserWindow
```

Web通过Electron utilityProcess运行，使用后台Helper身份和管道输出，不使用主GUI binary的ELECTRON_RUN_AS_NODE启动。生命周期按utility pid/exit/kill语义回收它，API仍使用既有进程组管理；后台服务不生成独立Dock图标，主应用正常显示。主进程必须等待 API 和 Web 健康后再加载工作台；退出时关闭其拥有的子进程。打包后健康检查失败应显示可恢复错误，不能留下后台孤儿进程。

正常Quit的保存暂停及自动接续遵循[产品§12.1](../../docs/product-requirements.md#121-同一台主机的任务安排011)，服务停止协议由[架构§2.1](../../docs/system-architecture.md#21-desktop-shell)约束：壳等待API完成执行器通知、进程回收及中断保存后关闭，不能以独立短超时抢先强杀。后台接续的任务授权不是浏览器登录令牌，不改变窗口/媒体的交互式访问权限。

生命周期 JSONL 使用同一路径的单一异步追加写流。首条日志真实写入完成后才请求单实例锁并启动服务；日志写入或关闭失败、超过60秒未响应时显示明确错误并结束当前实例，不自动修改目录权限、身份或用户数据。正常退出等待日志关闭，迟到的写入回调不能重新放行已失败的启动。

本机独立验收实例可在明确的 local auth 安装包使用绝对 `--user-data-dir`，同时指定 `--local-web-port=<1..65535>`。同一独立数据目录每次沿用同一显式端口，Web 子进程和窗口使用该固定 origin；端口占用会报错，不自动改端口或连接已有服务。默认端口仍为3000；development、Supabase、缺少明确local构建配置或未指定独立绝对数据目录时拒绝覆盖，Supabase登录回调origin保持不变。数据目录隔离不提供复制原用户数据库、密钥或账号的授权。

打包前 Electron Builder 会生成并随包写入 `build-identity.generated.json`。它对实际进入包的桌面运行文件、API 二进制、模型 worker、已物化的 Web tree 以及打包配置按排序路径和内容计算候选输入摘要；不依赖 Git 状态，因此实际被打包的未跟踪文件同样会改变身份。主进程只接受该元数据，生产模式缺失或无效时会明确拒绝启动。生命周期日志的每条记录、运行时 IPC 和“关于”窗口都显示同一 `candidateInputDigest`；它是候选输入身份，不是 `.app` 文件清单或 DMG SHA。日志还记录 API/Web 的退出 `code` 与 `signal`。日志管道被父进程关闭时，主进程仅忽略对应 stdout/stderr 的 `EPIPE`；其他日志流错误仍会使客户端明确失败并停止服务。日志不记录 `.env`、密钥或模型/用户配置路径。

桌面主进程首次启动会在 userData 下生成并持久化设备身份 `device-identity.generated.json`（`device_id` 为随机 UUID、`proof` 为 64 位小写 hex），并在启动本地 API 子进程时以 `DEVICE_ID`/`DEVICE_PROOF` 环境变量注入（与 Supabase 凭据同源，渲染进程不可观测）。文件缺失视为首次启动而生成；文件存在但畸形则视为运维故障、拒绝启动（对应 API 侧 503 unavailable），不伪造、不降级、不静默重生成。

手机首次传片前，在电脑「素材库 → 导入素材 → 从接收目录或链接导入」核对目录并确认接入。普通桌面接收时，目标盘需容纳本次文件并留出 20 GiB，显式配置的正值优先。接收预留只用于手机文件写入，不提供制作许可或替代设备档。未就绪时保留原请求，修复后从手机继续。

打包版由桌面为本次启动的 API 自动提供手动草稿检查路径。开发模式下若需联调手机作品指令，启动独立 API 和 Electron 前为两者设置同一个 `YAOHE_DESKTOP_PENDING_EDITORS`，值为本次启动专用的绝对路径 `<userData>/temporary/editor-<新 UUID>.json`，不要预建文件。未接通时暂停接收新作品指令，仍可按原请求查询结果。

手机连接由原生 `runtime/companion-gateway.js` 管理 HTTPS 监听与设备专属证书，核心 API/Web 仍绑定 loopback。证书和启用状态保存在 userData 的 `companion/`，正常退出等待正在进行的连接配置并关闭监听；重启沿用证书与端口，局域网地址变化则要求重新选择。正式身份、同账号配对和成员邀请按[架构§5.1.1](../../docs/system-architecture.md#511-手机联动的共同接收与回读)执行。`node scripts/companion-gateway-test.js` 检查真实 TLS、受限转发与监听生命周期，其模拟身份不代替实体手机验收。

自动化启动链遵循[系统架构§3.12](../../docs/system-architecture.md#312-整机资源调度)：Electron随本地API启动与关闭到期扫描器，媒体执行接入该API已有设备协调者。

macOS包内主程序、Helper可执行名及`CFBundleName`保持ASCII（`Yaohe Studio`），避免系统截断进程名时切断UTF-8字符；`CFBundleDisplayName`和安装包文件名保留中文。Helper寻址依赖同一内部名，不能仅改主程序或显示名。此构建字段不改变顶层包名`ai-video-diary-studio`；隔离验收继续显式指定`--user-data-dir`。

## 图标和权限

- `assets/icon-source.svg`：黑白折叠 Y 母版，源于用户确认的候选02折叠Y标识；当前随仓库保存的SVG即构建母版，无需旧候选目录；`icon-source.png` 是其 1024px RGBA 栅格版。
- `assets/icon.icns`：macOS 构建输入；`assets/icon.ico`：Windows 构建和窗口图标，包含 16–256px 多尺寸。
- `assets/icon.png`：通用 512px 窗口及 macOS Dock 图标，开发启动也使用产品标识。
- `assets/generate_icon.py`：使用 Pillow，从 `icon-source.png` 统一生成 PNG、ICNS、ICO 和 Web 品牌／favicon；SVG favicon 直接复制母版。修改 SVG 后先用 SVG 渲染器更新 1024px `icon-source.png`，再运行此脚本。
- `assets/entitlements.plist`：Hardened Runtime/JIT 权限。

中间尺寸 PNG 不进入仓库；需要时由生成脚本在内存中构造。

Web 中的已预缩放品牌图标直接读取包内图片，不经过 Next 图片优化缓存；运行时不能写入已签名的应用资源目录。打包后需在启动及实际展示图片后再次校验签名。

## 发布

内部包和正式签名 Release 的区别、所需密钥和操作顺序见 [`RELEASE.md`](RELEASE.md)。
