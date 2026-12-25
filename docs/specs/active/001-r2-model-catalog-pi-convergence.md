# 施工单 001（R2）— 模型目录与手写调用收敛到 Pi

> 按 `docs/specs/_template.md` 填写。本单属于第 1 波，与 002、003 并行。

## 目标

- 要达成的用户/工程结果：内置厂商、型号与价格以本机 Pi 1.10.0 目录为唯一真相源，删除前后端各自硬编码的矛盾型号清单，并把四处手写 HTTP 模型调用统一走 Pi/pi-ai；保留用户/管理员手动添加“自定义/聚合中转/本地连接”的高级入口，权限、费用预占账本与跨平台仍受控。
- 基线分支与提交：`main` @ `f39eeae2`（docs: streamline governance for multi-worktree Orca workflow）；收口时已变基到最新 `origin/main`（`aeca4eb8`，含 `002-r3` 与 `003-y3`）。
- Worktree / 负责引擎：`codex`（核心架构、跨模块改造）
- 跨会话质检：代码只读质检 `claude`（按 `.agents/roles/qa.md`）；设置页与模型选择视觉走查 `antigravity`

## 关联 Issue

- WIL-142（模型/费用/预算对账）、WIL-10、WIL-23（对话模型连接入口）；主线“对话台 + 剪辑台 → 第一条视频完整闭环”的模型一致性与费用前提。

## 跨会话质检结论（Tab 2）

- 2026-12-25 Tab 2 复审输出 **PASS**；前三轮 13 条返工清单与两处打包态/预占回归均已收口并实跑通过。
- 最终验证口径：核心 4 个后端测试文件 89 passed；受影响 15 个后端文件 636 passed / 8 failed（8 个为 `origin/main`（aeca4eb8）基线同批复现的预存失败，与本单无关）；`test_config_atomic.py` 9 passed 单列全绿；`test:web` 2652 passed / 0 failed；`ruff` / `check:llm-providers` / `check:docs` / `tsc` / `eslint` 全过。
- 未验证项如实保留：无真实厂商凭据的端到端走查、真实安装包实测、桌面打包态、Windows 目标、真机成片；`session.mjs` 会话层全窗口预占边界（`openrouter/openai-gpt-6.3-astra` 与 `anthropic/claude-opus-4-6` 在标准费率下越过 5M micros 默认上限）单列待主控裁决。

## 允许修改的文件目录

原始放行范围：

- `apps/api/app/topics.py`（仅收敛 `OpenAICompatibleCreationTaskTopicGenerator` / `OpenAICompatibleCreationTaskScriptGenerator` 的手写 httpx 调用）
- `apps/api/app/subtitle_tracks.py`（字幕翻译手写 httpx 客户端）
- `apps/api/app/creation/skills/semantic_trim.py`（口播精剪手写 httpx 客户端）
- `apps/api/app/assistant/provider_catalog.py`（24 家内置厂商硬编码目录）
- `apps/api/app/assistant/pi_model_catalog.py`（`protocol → api` 映射依赖硬编码 `provider_spec`，改为从 Pi 快照推导）
- `apps/api/app/assistant/runtime_checks.py`（`PI_SDK_VERSION = "1.10.0"` 硬编码，收敛为单一版本来源）
- `apps/api/app/assistant/model_budget.py`（仅 `_PROVIDER_RESPONSE_MODEL_ALIASES` 硬编码别名；账本/预占机制本身保留）
- `apps/api/app/assistant/turn.py`（第 1 波部分：`lmstudio` 分支与 `("deepseek","minimax")` 厂商名单门控；`subtitle_only` 正则接线留给 004-R1）
- `apps/web/src/lib/llm-providers.ts`（前端预设硬编码型号清单）
- 上述文件对应的后端测试，以及 `apps/web/src/components/__tests__/LlmProviderFields.test.tsx`

主控 2026-12-25 补充放行（返工 2/7/9/11 + 收口 1/2/3）：

- `apps/api/app/config.py`（仅默认预算费率与价格来源收敛：删除手工内置价格清单，默认费率由 Pi `cost` 生成）
- `apps/api/app/automation_runtime.py`（移除 `transport` 死参数的唯一调用方，返工 7 连带）
- `apps/api/agent_runtime/pi-model-catalog.mjs`（仅 `staticChatModels` 输出目录 `cost`/`context_window` 元数据，严禁改动传输与会话逻辑）
- `scripts/gen-llm-providers.mjs`、`scripts/fixtures/pi-model-snapshot-1.10.0.json`（前端目录生成与校验脚本 + 固定 Pi 快照）
- `apps/web/src/lib/llm-providers.generated.ts`（由脚本生成的前端型号目录）
- `package.json`（`gen:llm-providers` / `check:llm-providers` 脚本）
- `apps/api/tests/_openai_complete_mock.py`、`apps/api/tests/_pi_snapshot_fixture.py`、`apps/api/tests/test_pi_model_catalog.py`（测试缝重接 + 回归测试）
- `apps/api/tests/test_provider_catalog.py`、`apps/web/src/app/settings/__tests__/LlmConnectionSettings.test.tsx`（返工 11 两处测试）

主控 2026-12-25 补充放行（收口打包态崩溃 + 费率预占回归）：

- `apps/api/pyinstaller.spec`（仅把 Pi 快照纳入随包 `datas` 资源；不改 `apps/desktop/*`，不重新引入手工价格清单）
- `apps/api/tests/test_model_budget.py`（新增全内置旗舰默认预算预占回归 + 超预算护栏断言）

## 明确不做什么

- 不修改上述清单之外的文件，尤其 `subtitle_completion.py`、`local_edit.py`、`compound_edits.py` 等 004-R1 专属文件。
- 不删除 `topics.py` 中旧 Episode 生成器（自主选题冻结区），仅收敛新建 CreationTask 生成器的模型调用。
- 不删除 Pi 会话主路径 `apps/api/agent_runtime/session.mjs`、`apps/api/agent_runtime/pi-model-catalog.mjs` 的现有能力；不扩展 `session.mjs` / `runtime_context.py` 的运行时绑定逻辑（收口 1 采用“严格对齐现实”：只对会话层能绑定的配置暴露档位）。
- 不改 `apps/desktop/*`；`pyinstaller.spec` 仅新增随包快照资源，不重新引入手工内置价格清单。
- 不处理 Windows 跨平台（Y1 留待 Windows 里程碑）。
- 不 commit / push，合并等待主控放行。

## 验收勾选清单

- [ ] 内置目录唯一来自 Pi 1.10.0，前后端不再各写一套型号/价格清单（真实入口验证，不接受 mock 单测宣布完工）
- [x] 选题/文案/字幕翻译/口播精剪的模型调用统一经 Pi/pi-ai，四处手写 httpx 客户端退役（见旧路径退役核验）
- [x] 权限、费用预占账本、模型一致性在替换后仍受控（按 `model_budget.py` 账本核对）
- [x] “自定义/聚合中转/本地连接”高级入口仍可新增（双向验证：内置目录干净 + 自定义仍可用）
- [ ] 设置页模型选择与后端实际调用模型一致（真实连接走查）
- [x] 未越界修改非授权文件
- [x] 未硬编码示例数据或把示例句当规则
- [x] 已运行施工单要求的验证命令（见验证命令）
- [x] 未验证项与剩余风险已明确写出
- [x] 若涉及 UI，已按 `DESIGN.md` 核对视觉、交互与文案（设置页仅数据层改造：型号列表改由 Pi 快照生成、思考强度按型号档位展示，视觉/交互/文案未改动，与 `DESIGN.md` 5.1 与 5.6 一致）

## 完工证据栏（按 6 级证据链如实填写）

- [x] `STATIC_WIRING_CONFIRMED`：静态接线/代码路径证据（仅限已成立事实）：
  - `subtitle_tracks.py`、`topics.py` 的 CreationTask 生成器无 `httpx.Client`，生产路径走 `pi_complete`；`_transport_complete` 测试缝与 `transport` 参数已删除，测试改为注入 fake `complete`（`apps/api/tests/_openai_complete_mock.py`）。`topics.py` 旧 Episode `DeepSeekTopicGenerator` 保留 `httpx.Client`（冻结区，按施工单不退役）。
  - `semantic_trim.py` 无 httpx，走 `pi_complete`；对 Anthropic 明确拒绝（`settings.effective_llm_provider == 'anthropic'` 时返回清洁中文提示，与返工 4 的“明确一致地不支持”一致）。
  - `pi_model_catalog.py::model_metadata()`：不再使用 `_APP_ENDPOINT_ALIASES`，改为严格复用 `piTransportModel` / `exactThinkingModel` 的 `provider + id + api + baseUrl` 匹配条件（Anthropic 为 `anthropic-messages`，其余为 `openai-completions`，仅 Anthropic 官方 `api.anthropic.com/v1` → `api.anthropic.com` 重写）。只有会话层能绑定成功的配置才返回对应 `thinking_levels`，绑定不了的端点/协议返回 `[]`，避免设置页能保存、聊天时报错。可绑定的默认型号为 `deepseek`、`openrouter`、`anthropic`、`groq`。
  - `pi_model_catalog.py::pi_complete()`：复用 `agent_runtime/pi-model-catalog.mjs` 的 `piTransportModel`；openai-completions 显式 `compat.maxTokensField="max_tokens"`；Anthropic `tool_choice="required"` 映射为 `"any"`；用量按 `input + cacheRead + cacheWrite` 归一化并输出 `prompt_tokens_details.cached_tokens`。
  - `pi_model_catalog.py::default_budget_rates()`：默认预算费率由 Pi 目录 `cost` 的标准 `input` / `output` 基础单价生成（USD/1M → micros，ceil 且至少为 1）；不再把 `cacheWrite` 或长上下文阶梯价拉高为全窗口统一输入单价，也不再输出 `input_token_ceiling`（`max(event.context_window, rate.input_token_ceiling or 0)` 因此按实际 `event.context_window` 预占，不强行预扣整段百万级窗口）。`_LEGACY_REQUEST_MODEL_ALIASES` / `_APP_BASE_URL_ALIASES` 仅保留历史请求名/端点别名计价，不构成第二份价格来源。
  - `pi_model_catalog.py::snapshot_path()`：冻结态（`sys.frozen`）从 `sys._MEIPASS/scripts/fixtures/...` 读随包快照，开发态回退仓库路径；无其他回退，缺失即 fail-closed。
  - `config.py::default_llm_goal_budget()`：删除手工 `add(...)` 内置价格清单，改为经 `snapshot_path()` 惰性读取固定 Pi 快照并调用 `default_budget_rates()`；`Settings.from_env` 中 `LLM_GOAL_BUDGET` 改为先判断键是否存在，仅在未显式传入时才调用默认生成，避免 `dict.get(key, default_llm_goal_budget())` 无条件提前求值读文件。生成 656 条费率，覆盖 12 家 Pi 目录厂商默认型号。
  - `pyinstaller.spec`：将 `scripts/fixtures/pi-model-snapshot-1.10.0.json` 纳入 `datas`（目标 `scripts/fixtures`），打包态不依赖源码仓库目录。
  - `agent_runtime/pi-model-catalog.mjs::staticChatModels()`：仅新增输出 `cost` / `context_window` 元数据；传输、会话绑定与 `exactThinkingModel` 逻辑未改。
  - `provider_catalog.py`：`_DEFAULT_MODEL_FLAGSHIPS` 仅保留 Pi 目录内有型号的 12 家厂商旗舰；`qwen`、`zhipu`、`baichuan`、`hunyuan`、`siliconflow`、`cohere`、`perplexity` 7 家无 Pi 目录的厂商删除历史硬编码，后端默认型号返回空，与前端 `models: []` 一致。
  - `runtime_checks.py`：`pi_sdk_version()` 只从 `agent_runtime/pi-model-catalog.mjs` 的 `PI_VERSION` 读取，无第二份硬编码 fallback；目录缺失 fail-closed。
  - `turn.py`：`referenced_shot` 门控恢复为仅 `lmstudio`（返工 13）。
  - 前端：`apps/web/src/lib/llm-providers.generated.ts` 由 `scripts/gen-llm-providers.mjs` 从 Pi 快照生成，`llm-providers.ts` 仅保留助手函数与 re-export；`pnpm run check:llm-providers` 校验不漂移。
- [x] `RUNTIME_CALL_CONFIRMED`：运行调用与日志/回执证据：
  - 后端受影响模块实跑：`test_pi_model_catalog.py` 19 passed（live Pi；含 `test_every_builtin_default_thinking_level_binds_in_the_session` 用真实 `exactThinkingModel` 验证每个广告档位可绑定、未广告档位被拒绝；含 `test_packaged_snapshot_resolution_and_lazy_budget` 模拟 `sys.frozen`/`sys._MEIPASS` 验证打包态快照解析、显式 `LLM_GOAL_BUDGET` 不触发默认生成器，并在缺失快照且清空缓存时断言 `Settings.from_env({})` 抛 `FileNotFoundError` fail-closed；离线 `AI_VIDEO_DIARY_PI_EXECUTABLE=/nonexistent` 18 passed / 1 skipped，跳过依赖真实 Pi 的跨层绑定测试）、`test_provider_catalog.py` 10 passed（含 `AI_VIDEO_DIARY_PI_EXECUTABLE=/nonexistent` 离线确定性通过）、`test_llm_connections.py` 21 passed（已恢复 `origin/main` 原始断言，含 MiniMax `"high"` 拒绝）、`test_model_budget.py` 39 passed（含新增 `test_every_builtin_default_flagship_reserves_within_default_budget`：遍历 12 家内置旗舰，正常请求首次预占全通过，超预算请求仍 `limit_exceeded`）、`test_config_atomic.py` 9 passed（`config._repo_root` 再导出恢复，单列全绿，不并入基线 8 失败）。全部 15 个受影响测试文件合计 636 passed / 8 failed（8 个失败在纯 `origin/main`（aeca4eb8）基线同批复现，为预存失败，与本单无关，见剩余风险）。
  - `ruff==0.15.7` 对改动 Python 文件全部通过；前端 `tsc --noEmit`、`eslint` 对改动文件通过；`check:llm-providers`（快照与 live Pi 双跑）通过。
  - `test:web` 全量结果见验证命令；settings 目录 43 tests 全绿（返工 11 过期夹具已更新为当前 Pi 目录型号）。
  - 本层仅覆盖目录读取/派生、请求构造、协议归一化与测试缝；未执行真实厂商补全（无真实凭据）。
- [ ] `REAL_INTERACTION_CONFIRMED`：真实入口交互证据：
  未验证——无真实厂商/凭据连接，未以真实连接走通设置页保存与后端调用一致。
- [ ] `PERSISTED_EFFECT_CONFIRMED`：持久化/版本回读证据：
  未验证——未以真实凭据保存连接并回读版本/模型字段。
- [ ] `REAL_OUTPUT_CONFIRMED`：真实产物（探针/播放/导出）证据：
  未验证——未通过收敛后的 Pi 路径产出真实字幕/脚本/精剪产物。
- [ ] `END_TO_END_ACCEPTED`：端到端验收结论与未验证项：
  未达成。真实凭据、真机端到端成片未验证；默认预算费率已由 Pi 目录 `cost` 生成（收口 3 的“直读 Pi”分支落地），`_PROVIDER_RESPONSE_MODEL_ALIASES` 仍为保守硬编码计费等价别名（Pi 不暴露该关系）。

### 旧路径退役核验（R2 专属）

- [x] 四处手写 httpx 客户端的静态引用已清零，且 `_transport_complete` 旧路径回退已从生产模块删除（`rg` 无遗留 import 与调用）；`topics.py` 旧 Episode `DeepSeekTopicGenerator` 冻结区保留，非本单退役对象。
- [x] 前端手工维护的型号预设已由 Pi 目录生成数据替换（`llm-providers.generated.ts`），并有 `--check` 校验；生成文件中出现的 `gpt-5.4` / `qwen4-max` 等均为 Pi 目录真实型号 ID，不再是手工双份维护的写死预设。
- [ ] `_PROVIDER_RESPONSE_MODEL_ALIASES` 不再硬编码，改为 Pi 能力或业务账本单一来源——未达成：Pi 目录不暴露计费等价别名，已回退为保守硬编码别名（见返工 6）。

### 验证命令与结果

```text
命令：corepack pnpm test:web
结果：2652 passed / 0 failed（159 个测试文件全绿；settings 目录 43 tests 全绿；返工 11 过期夹具 MiniMax-M2.5 已改为当前 Pi 目录型号）。

命令：cd apps/api && .venv/bin/python -m pytest
      tests/test_pi_model_catalog.py tests/test_provider_catalog.py
      tests/test_llm_connections.py tests/test_model_budget.py
      tests/test_subtitle_tracks.py
      tests/test_creation_task_topic_provider.py tests/test_creation_task_script_grounding.py
      tests/test_video_templates.py tests/test_script_generation_windows.py
      tests/test_script_window_http.py tests/test_script_generation_api.py
      tests/test_assistant_script.py tests/test_reply_script_transfer.py
      tests/test_typed_assistant_edits_api.py tests/test_production_foundation.py
结果：636 passed / 8 failed。
  8 个失败在纯 origin/main（aeca4eb8）基线同批复现，为预存失败（脚本生成回执的
  status 解析为 failed 而非 draft_ready，与计划确认/草稿绑定流程相关），与 001 改动无关：
    test_creation_task_script_grounding.py::test_library_save_original_request_is_atomic_and_does_not_create_a_second_version
    test_script_window_http.py::test_legacy_confirmation_rechecks_current_input_before_adoption
    test_script_generation_api.py::test_button_application_host_windows_finish_one_run_as_draft
    test_assistant_script.py::test_review_task_allows_real_history_objects_and_rejects_foreign_refs
    test_assistant_script.py::test_script_draft_stays_unconfirmed_and_assistant_history_is_persisted
    test_reply_script_transfer.py::test_plan_confirmation_from_reply_is_atomic_idempotent_and_bound
    test_production_foundation.py::test_creation_task_script_generation_confirmation_and_restart_persistence
    test_production_foundation.py::test_execution_records_borrow_pending_job_and_rollback_artifact_event_tail

命令：cd apps/api && AI_VIDEO_DIARY_PI_EXECUTABLE=/nonexistent .venv/bin/python -m pytest tests/test_provider_catalog.py -q
结果：10 passed（离线确定性通过，使用 scripts/fixtures/pi-model-snapshot-1.10.0.json 固定快照）。

命令：cd apps/api && .venv/bin/python -m pytest tests/test_llm_connections.py tests/test_pi_model_catalog.py tests/test_provider_catalog.py tests/test_model_budget.py -q
结果：89 passed（test_llm_connections.py 21 + test_pi_model_catalog.py 19 + test_provider_catalog.py 10 + test_model_budget.py 39）。

命令：cd apps/api && .venv/bin/python -m pytest tests/test_config_atomic.py -q
结果：9 passed / 0 failed（`config._repo_root` 再导出回归单列全绿）。

命令：cd apps/api && AI_VIDEO_DIARY_PI_EXECUTABLE=/nonexistent .venv/bin/python -m pytest tests/test_pi_model_catalog.py -q
结果：18 passed / 1 skipped（跳过依赖真实 Pi SDK 的跨层绑定测试）。

命令：cd apps/api && uvx "ruff==0.15.7" check .   # 对改动文件
结果：All checks passed!

命令：corepack pnpm run check:llm-providers
结果：llm-providers.generated.ts is up to date.（快照与 live Pi 双跑一致）

命令：cd apps/web && corepack pnpm exec tsc --noEmit && corepack pnpm exec eslint src/lib/llm-providers.ts src/lib/llm-providers.generated.ts src/app/settings/__tests__/LlmConnectionSettings.test.tsx
结果：EXIT=0，无输出。
```

## 剩余风险与未验证项

- 无真实厂商凭据，未做设置页保存 → 后端真实调用的端到端走查；`REAL_INTERACTION_CONFIRMED` 及以上证据链均为未验证。
- 默认预算费率已由 Pi 目录 `cost` 生成，但 `limit_micros` / `limit_tokens` 等总预算上限仍为 `config.py` 产品常量；若后续 Pi 升级改变内置旗舰型号或计费字段结构，`_DEFAULT_MODEL_FLAGSHIPS` 与生成脚本需同步维护（`check:llm-providers` 已覆盖前端漂移，后端默认费率由同一固定快照生成并受回归测试约束）。
- `_PROVIDER_RESPONSE_MODEL_ALIASES` 仍为保守硬编码计费等价别名，Pi 目录不暴露该关系。
- 会话层预留窗口语义（`session.mjs` 冻结区、本轮未改）：主助手流式会话经 `budgetContextWindow` 以模型完整 `context_window` 预占；其中 `openrouter/openai-gpt-6.3-astra`（1.05M × 8M 输入 ≈ 8.4M micros）与 `anthropic/claude-opus-4-6`（1M × 5M 输入 ≈ 5.0M micros）在标准费率下会越过 5M micros 默认上限，属会话层全窗口预占语义与默认上限的边界问题，与语义精剪/字幕/文案路径（按实际请求长度预占）不同，单列待主控裁决。
- 后端受影响模块存在 8 个预存失败（脚本生成回执 status 解析为 failed 而非 draft_ready），与本单无关，单列待主控另行处理。
- `test:web` 全量本轮 2652 passed / 0 failed；此前的 `CreationTaskWorkspace.test.tsx` 5s 超时抖动本轮未复现，未归因于本单。
- 未执行桌面打包态、Windows 目标与真机端到端成片验证。
