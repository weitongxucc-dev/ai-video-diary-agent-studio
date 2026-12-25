# 施工单 005（A1）— 主干后端 CI 轻量门禁快清（Ruff 11 处 + Node SDK 桥 Python 解析）

> 按 `docs/specs/_template.md` 填写。本单为第 2 波前置轻量快单，聚焦扫清 `Backend lint` 与 `Backend (1/4)` SDK 桥两项确定性门禁红叉；不碰深层业务逻辑与重型后端基线失败（均归入 A2 专项）。

## 目标

- 要达成的用户/工程结果：
  1. 修复主干后端 `ruff==0.15.7` 全部 11 处 lint 报错，使 CI `Backend lint` 作业转绿；
  2. 修复 `apps/api/tests/installed-pi-sdk.mjs` 硬编码裸调 `python3` 导致 `ModuleNotFoundError: No module named 'pydantic'` 的问题，改为跨平台自动定位项目 `.venv` Python（兼容 POSIX 与 Windows）并保留回退，使 CI `Backend (1/4)` 的 `Verify the pinned Agent SDK bridge` 步骤与本地直跑 `node --test` 均通过；
  3. 保持所有业务行为、测试断言与权限/安全边界零变更。
- 基线分支与提交：`main` @ `63ea93c9`（docs: 归档第 1 波施工单并登记收口待办）
- Worktree / 负责引擎：`claude`（DeepSeek，轻量施工：Lint 修复、测试注解与跨平台测试脚本）
- 跨会话质检：代码只读质检 `codex`（按 `.agents/roles/qa.md` 输出红黄牌三级裁决与两段式汇报）；本单不涉及界面改动，无需视觉走查。

## 关联 Issue

- 第 1 波收口建账项 #1（`docs/lessons-inbox.md`）：PR #522 / #523 暴露的主干后端 CI 轻量门禁红叉。

## 拆单前只读摸底结论

- `uvx "ruff==0.15.7" check .` 实测 11 处报错集中在 5 个文件：
  - `apps/api/app/agent_runs/telemetry.py:17`（`F401` unused `typing.Iterable`）
  - `apps/api/app/assistant/result_projection.py:4`（`F401` unused `re`）
  - `apps/api/app/main.py:3931`（`E402` `from app.creation.skills.routes import build_semantic_trim_router` 未置于顶部；已核查 `routes.py` 顶层仅依赖 `fastapi`、`app.creation.editing.metadata_use_case` 与 `.semantic_trim`，无循环导入）
  - `apps/api/tests/test_assistant_goal_source_delivery.py:42,80,119,146,218`（5 处 `F811`，`goal_case` 为第 16 行导入的 pytest fixture；本仓已有惯例为在 fixture/测试参数行加 `# noqa: F811`）
  - `apps/api/tests/test_assistant_inputs.py:8,25,140`（1 处 `F401` + 2 处 `F811`，`tag_client` 为第 8 行导入的 pytest fixture）
- 全仓扫描 `apps/api/tests/*.mjs` 与 `apps/api/agent_runtime/tests/*.mjs`，仅 `apps/api/tests/installed-pi-sdk.mjs:7` 硬编码调用裸 `"python3"`。
- 第 1 波记录的 8 个脚本生成 `receipt-status` 基线失败涉及 6 个测试文件（含 `test_creation_task_script_grounding.py`）及 `script_generation_intent.py` / `script_records.py` / `conversation_repository.py` 深层事务链路，与 `004-r1` 调用方及测试直接重叠，已明确移入 **A2 重型 CI 专项**，不纳入本快单。

## 允许修改的文件目录

- `apps/api/app/agent_runs/telemetry.py`（仅删除未使用的 `Iterable` 导入）
- `apps/api/app/assistant/result_projection.py`（仅删除未使用的 `re` 导入）
- `apps/api/app/main.py`（仅将第 3931 行 `build_semantic_trim_router` 导入移至顶部导入区，消除 `E402`）
- `apps/api/tests/test_assistant_goal_source_delivery.py`（仅按本仓 pytest fixture 惯例消除 5 处 `F811`，不改动测试逻辑与断言）
- `apps/api/tests/test_assistant_inputs.py`（仅按本仓 pytest fixture 惯例消除 1 处 `F401` 与 2 处 `F811`，不改动测试逻辑与断言）
- `apps/api/tests/installed-pi-sdk.mjs`（改为跨平台 Python 解析函数：按 `process.env.PYTHON` → `process.env.VIRTUAL_ENV`（POSIX `bin/python` / Windows `Scripts/python.exe`）→ 相对本文件推导的 `apps/api/.venv/bin/python` 与 `apps/api/.venv/Scripts/python.exe` → `python3` / `python` 顺序选取，仅执行已存在的解释器）
- `apps/api/tests/test_installed_pi_sdk_resolver.mjs`（新增：跨平台 Python 解析优先级与回退的契约单测，覆盖 POSIX `.venv`、Windows `.venv/Scripts/python.exe`、环境变量覆盖与回退）

## 明确不做什么

- 不处理 8 个脚本生成 `receipt-status` 基线失败、不处理 `Backend (2/4)/(3/4)/(4/4)` 与 `Backend native macOS` 历史失败或超时（均归入 A2 专项）。
- 不修改 `.github/workflows/ci.yml`（通过 `installed-pi-sdk.mjs` 自身正确解析 `uv sync --locked` 生成的 `.venv` Python，同时修复 CI 与本地直跑）。
- 不修改 `AGENTS.md`、不触碰 `apps/web/` / `apps/desktop/` / `apps/mobile/`。
- 不削弱任何测试断言、不新增 macOS 独占实现或依赖、不顺手重构 `main.py` 其余代码。
- 未经主理人拍板不合并 `main`、不主动推送 PR 以外的分支改动。

## 验收勾选清单

- [x] `cd apps/api && uvx "ruff==0.15.7" check .` 输出 `All checks passed!`（0 errors）
- [x] `apps/api/tests/installed-pi-sdk.mjs` 跨平台解析逻辑已配前置契约单测（`test_installed_pi_sdk_resolver.mjs`）且全绿，不引入 macOS 独占路径假设
- [x] `cd apps/api && node --test tests/test_installed_pi_sdk_resolver.mjs tests/test_assistant_sdk.mjs agent_runtime/tests/*.test.mjs` 全部通过（若本机已安装 pinned Pi SDK 1.10.0；实测 123/123 通过）
- [ ] `app.main` 导入烟测无循环导入，且 2 个修改过的 pytest 测试文件全部通过（`app.main` 烟测通过、`test_assistant_inputs.py` 20 passed；`test_assistant_goal_source_delivery.py` 10 passed / 3 failed，3 个失败已在基线 `63ea93c9` 干净归档复核为预存问题，与本单改动无关，按授权未改测试逻辑，归 A2）
- [x] 未越界修改非授权文件，未削弱任何既有断言（仅改授权 7 文件，测试文件仅加 noqa 注释）
- [x] 完工交付严格按 `.agents/roles/executor.md` 使用「两段式汇报」（`【给主理人的 3 句话】` + `【AI 间技术交接块】`）

## 本机与 Worktree 可靠 Python/pytest 运行说明（防环境踩坑）

> 注意：**不要直接运行 `apps/api/.venv/bin/pytest`**（目录迁移/工作树复制后该 wrapper 脚本的 shebang 可能指向失效路径并报 `bad interpreter`）。

- 若新 Worktree 尚未初始化后端虚拟环境，先执行：`(cd apps/api && uv sync --locked)`
- 统一使用以下任一可靠方式运行 pytest 与 Python：
  - `cd apps/api && .venv/bin/python -m pytest ...`
  - `cd apps/api && uv run --no-sync python -m pytest ...`（或新建虚拟环境后 `uv run python -m pytest ...`）

## 完工证据栏（按 6 级证据链如实填写）

填写规则：逐级标记，证据不足时留空并说明原因；任何一项通过不能推定下一项通过。

- [x] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据：`telemetry.py` 移除未用 `Iterable`；`result_projection.py` 移除未用 `re`；`main.py` 将 `build_semantic_trim_router` 导入移至顶部导入区；两个 pytest 文件仅按既有惯例补 `# noqa: F401/F811` 注释；`installed-pi-sdk.mjs` 新增 `resolvePython`（`PYTHON` → `VIRTUAL_ENV` POSIX/Windows → 相对本文件 `apps/api/.venv` POSIX/Windows → `python3`/`python`，仅选已存在文件），并保留原 SDK 解析副作用；新增 `test_installed_pi_sdk_resolver.mjs` 以 `?resolver-only` 只导入解析函数以避免单测触发真实解释器。
- [x] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：本地 `apps/api/.venv` 解释器下 `node --test tests/test_installed_pi_sdk_resolver.mjs tests/test_assistant_sdk.mjs agent_runtime/tests/*.test.mjs` 123/123 通过（真实解析 `.venv/bin/python` 并加载已安装 Pi SDK 1.10.0）；`ruff` 0 报错；`import app.main` 无循环导入。`test_assistant_goal_source_delivery.py` 的 3 个失败在基线 `63ea93c9` 干净归档同命令复现，确认预存、非本单引入。
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：未验证——本单为后端 lint 与测试脚本修复，无界面交互入口；且未推送/未触发 GitHub Actions 真实 CI 运行。
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：不适用——本单只做静态检查修复与测试脚本解释器解析，不写业务数据。
- [x] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：4 条验收命令实际输出——`All checks passed!`；`main import ok`；pytest `3 failed, 30 passed`（其中 `test_assistant_inputs.py` 20 passed，3 个失败均位于 `test_assistant_goal_source_delivery.py` 且基线已复现）；Node `tests 123 / pass 123 / fail 0`。
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：Tab 2（codex）只读质检已输出 PASS（绿牌放行，允许收口与提 PR，合并待主理人批准）；GitHub Actions 真实 CI 结果待本轮 PR 运行确认；`test_assistant_goal_source_delivery.py` 的 3 个预存失败按拆单边界归 A2 专项，本单未触碰。

### 验证命令与结果

```text
命令：
  1. cd apps/api && uvx "ruff==0.15.7" check .
  2. cd apps/api && .venv/bin/python -c "import app.main; print('main import ok')"
  3. cd apps/api && .venv/bin/python -m pytest -q tests/test_assistant_goal_source_delivery.py tests/test_assistant_inputs.py
  4. cd apps/api && node --test tests/test_installed_pi_sdk_resolver.mjs tests/test_assistant_sdk.mjs agent_runtime/tests/*.test.mjs
结果：
  1. All checks passed!（0 errors）
  2. main import ok
  3. 3 failed, 30 passed（失败均在 tests/test_assistant_goal_source_delivery.py：test_source_delivery_does_not_commit_after_a_same_turn_append_is_accepted[False/True-goal_case0]、test_save_only_waits_for_append_then_reuses_original_event_after_withdrawal[goal_case0]；均在基线 63ea93c9 干净归档复跑复现，为预存 AssistantInputTurnEnded 失败，非本单引入；tests/test_assistant_inputs.py 单独运行 20 passed）
  4. tests 123 / suites 0 / pass 123 / fail 0
```

### Tab 2 只读质检与收口复核（2026-12-25）

- Tab 2（codex）只读质检结论：**PASS（绿牌放行）**，授权执行收口与提 PR；合并 `main` 待主理人批准。
- 收口阶段 4 条验收命令复核结果（执行者在 `apps/api` 下复跑）：
  1. `uvx "ruff==0.15.7" check .` → `All checks passed!`（exit 0）
  2. `.venv/bin/python -c "import app.main; print('main import ok')"` → `main import ok`（exit 0）
  3. `.venv/bin/python -m pytest -q tests/test_assistant_goal_source_delivery.py tests/test_assistant_inputs.py` → `3 failed, 30 passed`（3 个失败仍为 `tests/test_assistant_goal_source_delivery.py` 中在基线 `63ea93c9` 已复现的 A2 预存失败；`tests/test_assistant_inputs.py` 20 passed）
  4. `node --test tests/test_installed_pi_sdk_resolver.mjs tests/test_assistant_sdk.mjs agent_runtime/tests/*.test.mjs` → `tests 123 / suites 0 / pass 123 / fail 0`（exit 0）
- 未验证项保持不变：GitHub Actions 云端真实 CI 结果待 PR 运行确认；3 个 A2 预存失败不在本单修复范围。
