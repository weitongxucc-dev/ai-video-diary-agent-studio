# 施工单 002（R3）— 桌面安装包随带 Pi/Node 与密钥收口

> 按 `docs/specs/_template.md` 填写。本单属于第 1 波，与 001、003 并行。

## 目标

- 要达成的用户/工程结果：正式桌面安装包随包携带匹配的 Pi 1.10.0 SDK、Node 运行时、生产依赖与资源；启动检查与实际执行使用同一份包内资源，不回退到用户全局安装；密钥与运行配置按系统安全存储持久化，重开不丢、不回显。
- 基线分支与提交：`main` @ `f39eeae2`（docs: streamline governance for multi-worktree Orca workflow）
- Worktree / 负责引擎：`codex`（桌面生命周期、打包与密钥边界）
- 跨会话质检：代码只读质检 `claude`（按 `.agents/roles/qa.md`）；启动与报错界面走查 `antigravity`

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

## 明确不做什么

- 不修改 `apps/api/`、`apps/web/` 业务源码。
- 不新增 macOS 独占硬编码（本轮 R3 不得引入新的 darwin 专属限制）。
- 不处理 Windows 交叉编译（Y1 留待 Windows 里程碑）。
- 不 commit / push，合并等待主控放行。

## 验收勾选清单

- [ ] 干净机器（未预装 Pi/Node）双击安装包可启动对话助手（真实入口，不接受 mock/开发机替代）
- [ ] 启动检查与执行使用同一包内 Pi/Node，缺失时仅停用对话并明确报错，精确编辑入口仍可用
- [ ] 密钥/配置经系统安全存储持久化，重开不丢、不回显（WIL-165）
- [ ] 正常退出回收 API/Web/Pi 进程树，不留孤儿进程
- [ ] 未越界修改非授权文件、未新增 macOS 独占、未 commit/push

## 完工证据栏（按 6 级证据链如实填写）

- [ ] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：
- [ ] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：

### 验证命令与结果

```text
命令：干净机器安装包启动 smoke + 对话入口真实启动核对
结果：（施工后填写）
```
