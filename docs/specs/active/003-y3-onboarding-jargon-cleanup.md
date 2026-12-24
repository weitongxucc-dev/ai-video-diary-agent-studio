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

- [ ] 首启清单文案无工程术语（真实页面走查，不接受 mock 单测宣布完工）
- [ ] 首启门禁业务行为不变（同一状态照旧）
- [ ] 若涉及 UI，已按 `DESIGN.md` 核对视觉、交互与文案

## 完工证据栏（按 6 级证据链如实填写）

- [ ] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：
- [ ] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：

### 验证命令与结果

```text
命令：corepack pnpm test:web
结果：（施工后填写）
```
