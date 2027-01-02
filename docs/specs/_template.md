# 施工单模板（Spec）

> 复制本文件到 `docs/specs/active/` 后填写；一个施工单只对应一个可独立验收的用户结果或工程结果。完成后按下文 6 级证据链如实填入底部证据栏。

## Agent Loop v1

可选。人工施工保留原格式。启用脚本时，把下面两条分隔线及其间内容移到文件最顶部，按实际授权改写并删除本节说明。仅运行已审阅的施工单和可信验证命令，验证程序拥有本机当前用户权限。

```yaml
---
spec_id: example-task
baseline_ref: origin/main
executor_engine: codex
qa_engine: claude
max_rounds: 2
max_gate_retries: 2
allowed_files:
  - scripts/example.mjs
  - scripts/example/
forbidden_files:
  - apps/
verify_commands:
  - node --test scripts/example.test.mjs
  - corepack pnpm run check:docs
---
```

- 仅支持一级键、单行字符串、整数和缩进两个空格的短横线列表。可用单引号或 JSON 双引号，注释须独占一行并顶格。拒绝重复键、未知键、锚点、嵌套映射和非空行内数组。
- 必填 `spec_id`（字母或数字开头，可含下划线和连字符，最多 100 字符）、`max_rounds`、非空 `allowed_files` 和 `verify_commands`。两项次数只接受整数 1 或 2，安检自修次数全程累计。基线、施工引擎、审查引擎和自修次数默认值如上。两引擎须分别选用 codex、claude，可互换。
- 路径相对工作树，反斜杠转为斜杠，目录前缀以斜杠结尾。禁止绝对路径、父目录、通配符和符号链接变更。`forbidden_files` 默认空，优先于授权清单。始终保护各级 `AGENTS.md`、`GEMINI.md`、`.env` 和 `.env.*`，允许显式授权 `.env.example`。未跟踪新文件也须在范围内。
- 命令按顺序直接执行，带空格的参数整体加引号，不经 shell，不支持管道、重定向或串联。可选 `baseline_known_failures_file` 指向仓内 JSON，格式为字符串数组或 `{"failed_ids":["tests/a.py::test_one"]}`。按 pytest 的 FAILED / ERROR 节点、Node TAP 或 spec 报告的失败名称精确比对。新增失败或非零退出却无可识别失败均拦截。命令默认在仓库根目录执行，子目录工具须显式指定目录或配置（如后端 Ruff 用 `uv --directory apps/api tool run ruff==0.15.7 check .`，勿裸跑 `uvx ruff==0.15.7 check apps/api`）。
- Node 22 预演用 `node scripts/agent-loop.mjs --spec <施工单路径> --dry-run`，不执行引擎、验证或写入。可用 `--worktree <仓库根目录>` 指定工作树。移除预演开关会调用模型，默认止于本地 QA 通过。仅在另获推送授权时使用 `--create-pr`，检查待完成可续查，合并由人决定。
- 模型用 `--executor-model`、`--qa-model`，可执行文件用 `--codex-bin`、`--claude-bin`、`--gh-bin`。参数优先于对应的 `AGENT_LOOP_EXECUTOR_MODEL`、`AGENT_LOOP_QA_MODEL`、`AGENT_LOOP_CODEX_BIN`、`AGENT_LOOP_CLAUDE_BIN`、`AGENT_LOOP_GH_BIN`。
- 默认断点为 `.tmp/agent-loop/<spec_id>/state.json`，可用 `--state-dir <仓外目录>` 更换根目录。限流暂停后保留原参数并加 `--resume`。本地 `QA_PASSED` 后，另获推送授权且施工单、基线和工作树未变时，可在原参数上加 `--resume --create-pr` 原地建 PR，无需重复施工、验证或审查。写入结果不明或进入 `PAUSE_HUMAN` 时先交主控核查，不自动重放。零模型费用自测用 `corepack pnpm run test:agent-loop`。

## 目标

- 要达成的用户/工程结果：
- 基线分支与提交：
- Worktree / 负责引擎（`codex` / `claude` / `antigravity`）：

## 关联 Issue

- Issue / PR：

## 允许修改的文件目录

- 仅列精确文件或目录（各子任务写入范围必须互不重叠）：
  - 
  - 

## 明确不做什么

- 不修改非授权目录或文件：
- 不处理的相关问题（单列，不顺手扩大范围）：
- 不新增的冻结项/依赖/接口：

## 验收勾选清单

- [ ] 目标行为已从真实入口验证并记录证据位置
- [ ] 未越界修改非授权文件
- [ ] 未硬编码示例数据或把示例句当规则
- [ ] 已运行施工单要求的验证命令（列出命令与结果）
- [ ] 未验证项与剩余风险已明确写出
- [ ] 若涉及 UI，填入[当前需求章节](../../PRD.md#产品功能地图)、[设计分项与已确认样板范围](../design/README.md)、复用组件、旧入口承接、最小窗口操作与异常恢复证据

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。

- [ ] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：
- [ ] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：

### 验证命令与结果

```text
命令：
结果：
```
