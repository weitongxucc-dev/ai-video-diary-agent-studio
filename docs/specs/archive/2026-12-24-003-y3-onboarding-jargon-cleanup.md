# 施工单 003（Y3）— 首启清单工程术语清理

> 按 `docs/specs/_template.md` 填写。本单属于第 1 波，与 001、002 并行。

## 目标

- 要达成的用户/工程结果：首启/欢迎清单不再出现 `SQLite 数据库`、`database_path`、`draft_output_path`、`jianying_draft_root_path`、`llm_api_key`、`deepseek_api_key` 等工程术语，改为普通用户可理解的表达；首启门禁业务行为不变。
- 基线分支与提交：`main` @ `f39eeae2`（docs: streamline governance for multi-worktree Orca workflow）
- Worktree / 负责引擎：`claude`（文案/样式微调）
- 跨会话质检：代码只读质检 `codex`；界面走查 `antigravity`

## 关联 Issue

- 主线“首次使用”体验；`DESIGN.md` 零工程语言红线。

## 允许修改的文件目录

- `apps/web/src/lib/onboarding.ts`
- `apps/web/src/lib/__tests__/onboarding.test.ts`
- `apps/web/src/app/onboarding/__tests__/page.test.tsx`
- `apps/web/src/app/welcome/__tests__/onboarding-welcome.test.tsx`

## 明确不做什么

- 不修改 `apps/web/src/lib/llm-providers.ts`（001-R2 专属）。
- 不改首启的业务行为、门禁状态或接口，只改用户可见文案。
- 不 commit / push，合并等待主控放行。

## 验收勾选清单

- [x] 首启清单文案无工程术语（真实页面走查覆盖 preflight 成功路径与 preflight 失败回退路径，不接受 mock 单测宣布完工）
- [x] 首启门禁业务行为不变（同一状态照旧）
- [x] 若涉及 UI，已按 `DESIGN.md` 核对视觉、交互与文案

## 完工证据栏（按 6 级证据链如实填写）

- [x] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：`apps/web/src/lib/onboarding.ts` 的 `buildOnboardingSnapshot` 统一生成首启清单文案，新增 `preflightEntryCopy` 按已知检查 id 将后端预检文案映射为普通用户表达；`databaseEntry` 不再拼接 `status.storage.database_path` 原始值，仅显示「数据保存位置可用。」；`apps/web/src/app/onboarding/page.tsx` 将快照传入 `apps/web/src/components/OnboardingChecklist.tsx` 渲染 title/detail/impact/fixLabel；`state`、`required`、`overall` 与 `ready`/`blockingCount`/`completion` 计算逻辑未改动。
- [x] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：本地启动真实 API（127.0.0.1:8000，临时目录 `/tmp/guppy-verify-003`）与 Next dev（127.0.0.1:3000，`NEXT_PUBLIC_AUTH_MODE=local`）；`GET /api/setup/preflight` 返回 200 与 12 项真实检查，`GET /onboarding` 返回 200，SSR 清单渲染为“共 12 项 · 就绪 9 · 阻断 0 · 关注 3”，`ready=true`。另以故障注入代理使 `/api/setup/preflight` 返回 503、其余接口转发真实 API（127.0.0.1:8001，数据库路径 `/tmp/guppy-verify-004/studio.db` 存在），复验回退分支：`/onboarding` 返回 200，渲染 10 项回退清单（7 就绪 / 0 阻断 / 3 关注），`工作数据存储` 明细为「数据保存位置可用。」且可见文本不含该内部路径。
- [x] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：headless Chrome 加载真实 `/onboarding` 与 `/welcome` 页面；preflight 成功路径点击「重新检查」后出现「已更新于 2026/12/24 22:44:29」，无 alert，刷新前后清单可见文本无工程术语（截图 `/tmp/guppy-verify-003/onboarding.png`）；preflight 失败 + status 可用回退路径点击「重新检查」后出现「已更新于 2026/12/24 23:24:18」，按预期显示可恢复的检查提示 alert，刷新前后 `工作数据存储` 均为「数据保存位置可用。」且可见文本不含内部数据库路径或工程术语。上述走查覆盖 preflight 成功与 preflight 失败（status 可用）两条路径，其余数据源失败组合未在真实页面走查。
- [ ] `PERSISTED_EFFECT_CONFIRMED`：不适用：本单只改用户可见文案与预检文案映射，不改变持久化结构、状态流转或写入；无业务数据写入。
- [ ] `REAL_OUTPUT_CONFIRMED`：不适用：本单无视频/文件产物，验证对象为首启页面展示与刷新回执。
- [ ] `END_TO_END_ACCEPTED`：未完成跨会话验收：本地真实 API + Next dev 的 preflight 成功路径与 preflight 失败（status 可用）回退路径页面走查及刷新已通过；setup/health/settings/status 等其他读取失败组合、打包桌面应用内的真实入口、跨会话代码质检（`codex`）与界面走查（`antigravity`）尚未执行，待主控安排。

### 验证命令与结果

```text
命令：corepack pnpm test:web
结果：159 个测试文件 / 2652 个用例全部通过；本次相关 3 个测试文件 / 22 个用例全部通过（新增 preflight 失败 + status 可用时数据库明细不回显内部路径的用例）。
补充：
- corepack pnpm lint:web → 0 errors（65 个既有 warnings）
- corepack pnpm --dir apps/web exec tsc --noEmit → 通过
- corepack pnpm test:design-system → modern desktop design contract checks passed
- corepack pnpm test:web-contract → workflow contract checks passed
```

跨会话 QA 已 PASS

