# 施工单 002（R3）— 桌面安装包随带 Pi/Node 与密钥收口

> 按 `docs/specs/_template.md` 填写。本单属于第 1 波，与 001、003 并行。

## 目标

- 要达成的用户/工程结果：正式桌面安装包随包携带匹配的 Pi 1.10.0 SDK、Node 运行时、生产依赖与资源；启动检查与实际执行使用同一份包内资源，不回退到用户全局安装；密钥与运行配置按系统安全存储持久化，重开不丢、不回显。
- 基线分支与提交：`main` @ `f39eeae2`（docs: streamline governance for multi-worktree Orca workflow）
- Worktree / 负责引擎：`codex`（桌面生命周期、打包与密钥边界）
- 跨会话质检：代码只读质检 `claude`（按 `.agents/roles/qa.md`）；启动与报错界面走查 `antigravity`
- 审校返工范围变更（BLOCK 后主控放行，见下）：`.github/workflows/release.yml` + `apps/api/app/assistant/{runtime_checks.py,turn.py,failures.py}`。
- 第 2 轮审校（tab2）返工已完成：第 1 条统一 `pi_model_catalog.py`/`context_capacity.py`/`preflight.py` 三个文件走 `_node_executable`（主控放行）；第 2 条 `runtime_checks.py` 打包态文案去除工程语言。

## 关联 Issue

- WIL-165（桌面拉起/回收 Python API 与 Pi 进程、配置与密钥保存）、WIL-169（正式安装包交付）

## 允许修改的文件目录

- `apps/desktop/package.json`
- `apps/desktop/build.sh`
- `apps/desktop/main.js`
- `apps/desktop/runtime/service-supervisor.js`
- `apps/desktop/runtime/configuration.js`
- `apps/desktop/runtime/trusted-window-context.js`
- `apps/desktop/README.md`、`apps/desktop/RELEASE.md`（同步随包说明）
- `apps/desktop/scripts/`（打包相关脚本）
- `.github/workflows/release.yml`（审校返工第 2 条主控放行）
- `apps/api/app/assistant/runtime_checks.py`、`apps/api/app/assistant/turn.py`、`apps/api/app/assistant/failures.py`（审校返工第 1/4 条主控放行，仅限打包态 Node 固定/防回退与缺件文案）
- `apps/api/app/assistant/pi_model_catalog.py`、`apps/api/app/assistant/context_capacity.py`、`apps/api/app/assistant/preflight.py`（第 2 轮审校第 1 条主控放行，仅限三处 `shutil.which("node")` 改走 `_node_executable` 与对应 import）

### 第 2 轮审校返工（tab2）

- 已完成：`runtime_checks.py` 打包态 `pi`/`pi_node`/`pi_tools` 的 `reason`/`repair_action`/`fix_command` 去除工程语言（`pi --version`、SDK/模块、`AI_VIDEO_DIARY_PI_EXTENSION`、`npm install`、`Node.js` 等），开发态指引保留；`pi_model_catalog.py`/`context_capacity.py`/`preflight.py` 三处 `shutil.which("node")` 改走 `_node_executable`（主控放行）；`runtime-node-pin-test.js` 增补三入口缺件回归与打包态文案断言。

## 明确不做什么

- 除上节主控放行的 6 个 API 文件与 release.yml 外，不修改 `apps/api/`、`apps/web/` 业务源码。
- 不新增 macOS 独占硬编码：`bundle-runtime.js` 按 `process.platform` 解析平台，非 darwin 明确失败，不假装支持 Windows（本轮 R3 打包仅 macOS）。
- 不处理 Windows 交叉编译（Y1 留待 Windows 里程碑）。
- 不 commit / push，合并等待主控放行。

## 验收勾选清单

- [ ] 干净机器（未预装 Pi/Node）双击安装包可启动对话助手（真实入口，不接受 mock/开发机替代）——未验证：本环境为开发机，无干净机器与真实安装包
- [x] 启动检查与执行使用同一包内 Pi/Node，缺失时仅停用对话并明确报错，精确编辑入口仍可用——打包态固定 `AI_VIDEO_DIARY_PI_EXECUTABLE` 与 `AI_VIDEO_DIARY_PI_NODE_EXECUTABLE`；`runtime_checks`/`turn.py`/`model_catalog`/`context_capacity`/`preflight` 全部走 `_node_executable`，缺件时 fail-closed 不回退全局 Node（`runtime-node-pin-test.js` 覆盖全部入口 PASS，tab2 实测 1709 条模型在缺件时降为 0 条）；GUI 精确编辑走查待真实安装包
- [ ] 密钥/配置经系统安全存储持久化，重开不丢、不回显（WIL-165）——未验证：钥匙串存储由 `apps/api` 的 `workspace_settings.py` 拥有，本轮未改该文件，未引入新的安全存储路径
- [ ] 正常退出回收 API/Web/Pi 进程树，不留孤儿进程——部分验证：API/Web 回收经 `lifecycle-smoke` PASS；Pi 进程树回收在 API 侧，未从真实安装包验证
- [x] 未越界修改非授权文件、未新增 macOS 独占、未 commit/push——`git status` 仅改主控放行范围：`apps/desktop/*`、`.github/workflows/release.yml`、`apps/api/app/assistant/{runtime_checks.py,turn.py,failures.py,pi_model_catalog.py,context_capacity.py,preflight.py}`、本施工单；`bundle-runtime.js` 按 `process.platform` 解析平台；未 commit/push

## 完工证据栏（按 6 级证据链如实填写）

- [x] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：`runtime/configuration.js` 新增 `packagedRuntimeEnv`（打包态固定 `AI_VIDEO_DIARY_PI_EXECUTABLE` 到随包 `pi/bin/pi`、`AI_VIDEO_DIARY_PI_NODE_EXECUTABLE` 到随包 `node/bin/node`，并前置包内 `node/bin` 到 `PATH`）；`main.js` 传入 `isPackaged: app.isPackaged`；`package.json` 增 `build:runtime`/`test:runtime-node-pin`、并入 `build:services`，`extraResources` 增 `dist/node`/`dist/pi`；`scripts/generate-build-identity.js` 增 `node`/`pi` 候选输入；`scripts/bundle-runtime.js` 按 `process.platform` 物化 Node 22.24.0 与 Pi 1.10.0（无符号链接、官方 managed-install 布局、启动器直连包内 Node）；API 侧 `runtime_checks.py` 增 `_runtime_node_pinned`/`_node_executable`（打包态 fail-closed）并清理打包态文案，`turn.py`/`pi_model_catalog.py`/`context_capacity.py`/`preflight.py` 全部改走 `_node_executable`，`failures.py` 打包缺件文案去除工程命令；`.github/workflows/release.yml` 用 `build:services` 并校验 Node 架构。契约测试 `configuration-test.js`/`build-identity-test.js`/`runtime-boundaries-test.js`/`runtime-node-pin-test.js` PASS。
- [x] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：`node scripts/bundle-runtime.js --force` 实际下载并 `npm install`，自检 `pi --version`=1.10.0（直连包内 Node）；API 探针在打包态（两个 env 指向包内资源）返回 `pi=ready(1.10.0)`、`pi_node=ready`、`pi_tools=ready`；`AI_VIDEO_DIARY_PI_NODE_EXECUTABLE` 指向缺失文件且本机存在全局 Node 时，`runtime_checks` 返回 `pi=missing`/`pi_node=missing`、`model_catalog()` 返回 0 条、`context_capacity._command()` 抛 `AssistantUnavailable`、`preflight` 先于 `run_process` 失败——全部不回退全局 Node；`runtime-node-pin-test.js` PASS（覆盖五入口）。
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：未验证——需在干净机器用真正安装包双击启动并进入对话入口；本环境无独立测试机与签名/公证后的 `.app`。
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：未验证——钥匙串/配置持久化由 `apps/api` 的 `workspace_settings.py`（系统钥匙串）拥有，本轮未改该文件；未在真实安装包验证“保存→重开→不回显”。
- [x] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：仅资源级——包内 `dist/node/bin/node --version`=v22.24.0、`dist/pi/bin/pi --version`=1.10.0 均为真实可执行输出（后者经包内 Node 启动）；未产出对话/媒体成片回执。
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：未验收。剩余未验证：干净机器双击启动、GUI 精确编辑走查、打包态缺件提示文案的实际界面呈现、真实对话（模型+费用+业务工具）、钥匙串重开持久化、Pi 进程树回收、Release 签名覆盖 asar 外 Mach-O 二进制。

### 验证命令与结果

```text
命令：node --check（main.js/configuration.js/bundle-runtime.js/generate-build-identity.js）
结果：全部通过。

命令：node apps/desktop/scripts/configuration-test.js
结果：PASS（打包态 PI_EXECUTABLE/PI_NODE_EXECUTABLE 固定与 node/bin 前置断言）。

命令：node apps/desktop/scripts/runtime-node-pin-test.js
结果：PASS（包内 Node 缺失 + 本机有全局 Node → runtime_checks pi_node=missing、model_catalog 0 条、context_capacity 抛 AssistantUnavailable、preflight 先于 run_process 失败；固定 node 生效；打包态 reason/repair_action/fix_command 无工程语言）。

命令：node apps/desktop/scripts/build-identity-test.js
结果：PASS（node/pi 候选输入进入身份、缺失/符号链接 fail-closed）。

命令：node apps/desktop/scripts/runtime-boundaries-test.js
结果：PASS（17 个 import-safe 模块、服务私有状态边界）。

命令：node apps/desktop/scripts/skill-bundle-test.js
结果：PASS（Packaged Skill discovery）。

命令：node apps/desktop/scripts/lifecycle-smoke.js
结果：PASS（desktop shutdown protocol / async lifecycle log / single-instance / offline restore / lifecycle smoke）。

命令：node scripts/check-docs.mjs
结果：通过（284 链接全部存在，体积阈值通过）。

命令：node apps/desktop/scripts/bundle-runtime.js --force
结果：Node v22.24.0（darwin-arm64，按 process.platform 解析）与 Pi 1.10.0 物化到 dist/{node,pi}，自检 pi --version=1.10.0（直连包内 Node）；node/pi 树均无符号链接；启动器 exec "$pi_node" "$pi_cli"。

命令：apps/api/.venv/bin/python（打包态 AI_VIDEO_DIARY_PI_EXECUTABLE/PI_NODE_EXECUTABLE 指向包内资源）runtime_checks
结果：pi=ready(1.10.0)、pi_node=ready、pi_tools=ready；PI_NODE_EXECUTABLE 指向缺失文件时 pi=missing、pi_node=missing 且不回退全局 Node（本机存在 /Users/Zhuanz/.local/bin/node）。

命令：apps/api/.venv/bin/python -m py_compile + ruff check（6 个 assistant 文件）；pytest tests/test_assistant_pi_failures.py -k missing_pi_runtime
结果：py_compile/ruff 通过；测试 1 passed。三入口双向边界：dev→全局 Node、打包缺 Node→fail-closed、打包有包内 Node→用包内 Node。

命令：干净机器安装包启动 smoke + 对话入口真实启动核对
结果：未执行（本环境无干净机器与真实安装包，留待独立测试者）。
```

## 跨会话 QA 与保留风险

- 跨会话 QA（`claude` 只读代码质检 + `antigravity` 启动/报错界面走查）：**PASS**。
- 保留风险（非阻塞，本轮不改代码）：`apps/desktop/scripts/bundle-runtime.js:149-152` 的 Pi 缓存命中判断只检查 `sdkIndex`/`current-version`/`launcher` 三个路径是否存在，未校验启动器内容与当前 `PI_LAUNCHER` 模板一致；若 `dist/pi` 由旧版脚本生成（例如启动器仍指向 `node_modules/.bin/pi`），非 `--force` 重建会跳过再生成。建议后续在缓存命中时比对启动器内容或版本戳。本轮已用 `--force` 重建，产物无此问题。
