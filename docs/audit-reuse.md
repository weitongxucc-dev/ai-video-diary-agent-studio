# 重复造轮子自检报告（只读审计）

- 审计对象：`/Volumes/Dujiangyan-VM/AI视频日记/repositories/main`（main@d8812c63，2026-12-23）
- 审计日期：2026-12-24
- 性质：只读审查，未修改任何代码/配置；本文件是唯一新增文件。
- 说明：文中路径除特别注明外均相对仓库根目录；Pi 包路径为本机实际安装位置。凡没有直接读到的结论都标注“未核实”。

---

## 一、一页总结（给非技术读者）

这个项目在“AI 代理运行时”这块复用得相当好：会话、流式输出、工具调用、上下文压缩、技能/扩展、模型请求拦截，基本都直接架在 Pi（`@earendil-works/pi-coding-agent@1.10.0`）上，没有另写一套代理框架。媒体处理、知识库解析、登录鉴权也都用了合适的现成库，这些应当保留。

真正值得担心的是三件事：

1. **用“背台词”的方式理解用户中文指令。** 项目里有一大批正则和固定短句，覆盖“第几条字幕改成……” “镜头2调亮一点” “把背景音乐音量设为 -6dB” 等说法，部分场景下根本不会交给模型，或者直接拒收。用户换一种说法就可能失败，而且这类规则还在不断增加。这是最典型的“用代码替代模型能力”，也是最容易出错、最不透明的一块。
2. **模型目录、价格和“能不能开思考模式”写死了多份，而且跟 Pi 自带的官方目录对不上。** 比如同一个 MiniMax 模型，项目按 OpenAI 兼容协议走 `api.minimax.cn/v1`，Pi 官方数据里是 Anthropic 协议、`api.minimaxi.com/anthropic`；价格表也是手写的，和 Pi 的成本数据不同。后果是预算估算、模型能力展示、实际扣费可能互相矛盾，升级模型时处处要改。
3. **四处各写了一套调用大模型的 HTTP 代码。** 写脚本、生成选题、翻译字幕、语义删减各自拼请求、重试、解析 JSON，没走统一入口，也没走 Pi 的模型目录和用量统计。新功能还在继续照这个模式加，成本口径和错误处理会越来越散。

另外，Python 和 Node 之间有一套自研的进程通信协议，和 Pi 官方 RPC 有部分职责重叠，但它多了预算预留、业务回调、输入检查点等真实需求，判断是“应当保留”，只需避免继续复制通用部分。项目内部还有一些小重复（11 处以上子进程封装、两套运行记录/用量投影），属于内部整理，不是第三方库替代问题。

**优先级建议**：先冻结并收缩“中文指令正则快路径”，再把模型目录/价格收敛为单一来源，然后合并四处大模型 HTTP 调用；其余内部重复可以慢慢整理。本轮只出报告，不动代码。

---

## 二、底数与依赖能力（先查事实）

### 2.1 实际使用版本（以锁文件、CI 和本机安装为准）

| 依赖 | 版本 | 依据 |
|---|---|---|
| Pi coding agent SDK | **1.10.0** | 本机 `/Users/Zhuanz/.pi/agent/install/releases/1.10.0/node_modules/@earendil-works/` 下 `pi-coding-agent`、`pi-ai`、`pi-agent-core`、`pi-codemode`、`pi-mcp`、`pi-schema`、`pi-tui` 均为 1.10.0；`pi --version` 输出 1.10.0 |
| Pi 版本钉死处 | 1.10.0 | `.github/workflows/ci.yml:91`；`apps/api/app/assistant/runtime_checks.py:13`；`apps/api/app/assistant/failures.py:51`；`apps/api/agent_runtime/session.mjs:9` |
| Pi 最新版（单独标注） | **1.11.0**（2026-12-21 发布） | `https://registry.npmjs.org/@earendil-works/pi-coding-agent/latest`；CHANGELOG 已下载到 `/tmp/pi-audit.2s98nr/package/CHANGELOG.md`（临时目录，不在仓库） |
| Node 侧：Next / React / Electron | 15.5.18 / 19.2.6 / 45.4.1 | `pnpm-lock.yaml`、`apps/web/package.json`、`apps/desktop/package.json` |
| `@modelcontextprotocol/sdk` / `zod` / `esbuild` | 1.32.1 / 3.25.76 / 0.28.2 | `pnpm-lock.yaml` |
| Python：FastAPI / Pydantic / httpx / uvicorn | 0.136.3 / 2.13.4 / 0.28.1 / 0.48.0 | `apps/api/uv.lock` |
| Pillow / pypdf / python-docx / openpyxl / defusedxml | 12.2.0 / 6.19.0 / 1.2.0 / 3.1.5 / 0.7.1 | `apps/api/uv.lock` |
| PyJWT / langgraph / OpenTelemetry API+SDK | 2.13.0 / 1.2.2 / 1.46.2 | `apps/api/uv.lock` |
| tencentcloud-sdk-python / playwright / psutil | 3.1.103 / 1.63.0 / 7.2.2 | `apps/api/uv.lock` |
| 未安装的相关库 | `jsonschema`、`huggingface_hub`、Celery/RQ/APScheduler、ffmpeg-python | `apps/api/uv.lock` 中未检出（`jsonschema` 未安装是后文“自研 schema 校验”判断的前提） |

### 2.2 Pi 1.10.0 已提供的能力（读的是该版本源码/类型/包内文档）

Pi 包内文档位于 `/Users/Zhuanz/.pi/agent/install/releases/1.10.0/node_modules/@earendil-works/pi-coding-agent/docs/`：

- **SDK 会话**：`dist/index.d.ts` 导出 `AgentSession`、`createAgentSession`、`SessionManager`、`DefaultResourceLoader`、`ModelRegistry`、`SettingsManager`、`convertToLlm`、`createExtensionRuntime`、`compaction` 类型等；`docs/sdk.md` 描述 `prompt`/`steer`/`followUp`/`abort`，事件 `message_update`/`message_end`/`agent_settled`。项目已在 `agent_runtime/session.mjs` 使用。
- **模型目录与成本**：`pi-ai/dist/models.js` 提供 `calculateCost`、`getSupportedThinkingLevels`、`clampThinkingLevel`、`hasApi`；`pi-ai/dist/providers/data/*.json` 内置 40+ 厂商数据（deepseek、minimax-cn、anthropic、openai、openrouter、google、xai、moonshotai、zai 等），含上下文窗口、最大输出、价格、thinking 映射、兼容参数。`docs/models.md` 描述 `models.json`、`thinkingLevelMap`、`samplingParams`、`promptCache`、`inputLimits`、`modelOverrides`。
- **上下文压缩**：`docs/compaction.md` 描述自动压缩阈值、`session_before_compact` 钩子、`CompactionEntry`；`SettingsManager` 提供压缩设置。
- **RPC / 子进程集成**：`docs/rpc.md`、`docs/rpc-commands.md`、`docs/cli-integration.md` 描述 JSONL 命令/事件（含 `abort`、`steer`、`follow_up`、`compact`），并给出 Python 最小客户端示例。
- **扩展机制**：`docs/extensions.md` 与 `dist/core/extensions/types.d.ts` 提供 `tool_call`、`tool_result`、`before_agent_start`、`context`、`context_with_system`、`before_provider_request`、`before_provider_headers`、`after_provider_response`、`provider_stream_event`、`session_before_compact` 等事件；SDK 导出 `createReadToolDefinition`/`createWriteToolDefinition`/`createEditToolDefinition`/`createBashToolDefinition`。
- **流式与消息/工具调用**：由 `pi-agent-core`/`pi-ai` 处理 provider 映射、流式增量、工具调用循环，`pi-schema`/TypeBox 用于工具参数 schema。

### 2.3 最新版 1.11.0 新增（与本次相关的部分，单独标注）

来源：`/tmp/pi-audit.2s98nr/package/CHANGELOG.md`。1.11.0 新增：决策模型/图像模型的 `models.json` 类型、Claude Opus/Sonnet 5.6、Gemini Helium、`ModelRuntime.dispose()`、`ToolDefinition.directCallError`、Radius 计费等。**这些新增不改变本报告任何主要结论**；`dispose()` 对当前“每次会话创建 ModelRuntime”的清理是潜在收益，但未做兼容性测试（未核实）。

---

## 三、问题清单（按“风险高且仍在扩张”优先）

### P1-1 用正则/固定句子理解中文编辑意图，且正在扩张

**结论：改为在依赖上扩展（冻结扩张、只保留封闭语法快路径；其余交还模型）。**

- **自研位置与代码量**
  - `apps/api/app/creation/editing/command_compile.py`（173 行）：`ORDINAL_NUMBER`/`edit_index`、`indexed_reorder_command`、`subtitle_text_from_command`、`edit_material_constraint`、`canvas_request`、`display_request`、`transition_request`、`clip_request` 等。
  - `apps/api/app/creation/editing/bound_commands.py`（165 行）：`BOUND_FORMS` 整句正则（添加标题、替换字幕、拆/合/删字幕、生成封面等）、“不完整命令” `_INCOMPLETE` 拒收（42-47 行）。
  - `apps/api/app/creation/editing/fixed_shot.py`（146 行）：镜头速度/起点/锁定/裁切/确认/硬切等 8 组 `fullmatch` 正则。
  - `apps/api/app/creation/editing/fixed_audio.py`（61 行）：音量、静音、锁定等整句正则。
  - `apps/api/app/subtitle_style.py`（122 行）：字幕位置、字号/颜色/透明度等整句中文正则与固定词表。
  - `apps/api/app/compound_edits.py`（281 行）：固定约束词表（`'配音不变','声音不变'...`）、`is_indexed_subtitle_command`、字幕/音频/画面逐句正则、“只保留/取消第 N 项”正则。
  - `apps/api/app/visual_effects.py`（约 406 行，20 处中文正则）：淡入淡出、缩放、旋转、曝光/对比度/饱和度/美颜、裁剪等。
  - `apps/api/app/assistant/local_edit.py`（220 行）+ `apps/api/app/assistant/subtitle_completion.py`（221 行）：在进入 Pi 之前先做本地编辑解析，`SUBTITLE_REPLACEMENT` 整句正则（13-21 行）、`matches_saved_scope` 逐子句核对（30-59 行）。
  - `apps/api/app/creation/intent_use_case.py:24,48-50`：`is_bilingual_variant_goal` 正则、“只讨论/不要开始”拒收正则。
  - 另有 `creation/request_workflow_use_case.py:258`、`editing/timeline_restore_use_case.py`、`editing/command_preview_use_case.py`、`audio_timeline.py` 等零散中文正则。
  - 核心约 1,900 行集中在 10 个文件，其他文件还有分布。

- **被哪些地方调用**
  - 任务对话入口：`apps/api/app/assistant/task_turn_use_case.py:633` 在调用 Pi 之前执行 `resolve_local_edit`；`local_edit.py:90` 调 `bind_command`，失败再 `_compile_local_edit`；若解析失败且命中 `_INCOMPLETE` 则直接报错（`local_edit.py:97-99`），`local_only` 模式下直接失败（`task_turn_use_case.py:638-642`）。
  - 任务编辑预览/提交：`creation/editing/command_preview_use_case.py:199,222,230,313`、`creation/editing/compound.py:37`、`compound_use_case.py:268`、`audio_edit_use_case.py:81`、`fixed_command.py:13-14`。
  - 回执与证据：`assistant/edit_evidence.py:279`。
  - 输入闸门：`main.py:3434`、`assistant_goal_continuation.py:155,322`、`assistant/task_business.py:1007`、`assistant/execution_binding.py:168`、`assistant/source_task_binding.py:40`、`creation/request_workflow_use_case.py:176,258,399` 等。
  - 固定话术特判：`task_turn_use_case.py:669` 对“回放刚才修改的片段”做完全相等判断后本地回复。

- **现成能力**
  - Pi 会话/工具调用本身负责自然语言理解并调用业务工具（`apps/api/app/agent_tools/` 已通过 Pi extension 注册编辑工具，见 `diary_tools.ts` 的 `createDiaryExtension`）；`pi-ai` 负责模型能力。Pi 没有、也不应该提供“中文命令解析器”。

- **重叠程度：看似相同实则不同，部分是真正的替代。**
  - 精确结构化命令（带引号的替换文本、明确数字和单位）做确定性校验有业务价值：不耗模型、可离线、可回放。
  - 但 `_INCOMPLETE` 拒收、`reject_discussion_only_input` 拒收、整句固定短语匹配，是在替模型做“意图识别”。与“用户意图交给模型 + 执行层严格校验参数”的既有分工重叠，而且更脆。

- **自研版本多做了什么 / 业务理由**
  - 多做了：同一意图的多种中文说法枚举、故意“不说全就拒收”、将大段业务动作绕过模型直接映射为类型化操作、离线 `local_only` 可用、可预测的回放与回执。
  - 真实理由：离线/无模型时也能改剪辑；写操作需要确定性参数与幂等；避免模型误触发。**这些理由支持“保留一个封闭语法的快路径”，不支持“持续扩充自然语言词表”。**

- **可验证的风险例子（静态推演，未运行）**
  - `intent_use_case.py:48-50` 的 `先.{0,8}(?:讨论|聊聊|看看方案)` 会命中“**先不讨论方案，直接生成成片**”，把明确授权制作误判为“只讨论”。
  - 同处 `只(?:讨论|写文案|润色)` 会命中“只写文案也直接生成视频”这类并列句。
  - `bound_commands.py:42-47` 对 `_INCOMPLETE` 整句拒收：用户说“把第 2 个镜头替换为素材 B 并加一点淡入”如果不是唯一 `BOUND_FORMS` 形式，会走 `local_edit_not_resolved` 而不是交给模型。
  - `compound_edits.py` 的约束词表依赖逐字相等（`'声音不变' in clauses`），用户说“声音别动”就失去保护校验，而“声音不变”出现在别的语境中又会被当作约束。
  - `visual_effects.py`、`subtitle_style.py` 只识别有限同义词（如“改成/改为/设为”），换词即落入 fallback。

- **迁移建议**
  - 冻结新增自然语言同义词；把三个“拒收闸门”（`_INCOMPLETE`、`reject_discussion_only_input`、请求里的 `local_edit_not_resolved`）改为“未命中就交给 Pi”。
  - 快路径只接受 UI 生成的结构化指令或“带引号/明确数字”的封闭语法；把中文说法解析集中到一个入口并补正反例测试，不再散落在 `visual_effects`/`compound_edits` 等文件。
  - 保留离线纯文本编辑的有限确定性语法（可明确公告支持范围）。

- **迁移工作量/风险/是否涉及用户数据**
  - 中：改动集中在解析与入口，不动剪辑执行。风险是误删用户依赖的快捷说法；用户输入会被发给模型（原本就会，涉及用户文本）。需要确认离线策略。

- **怎么验证行为不变**
  - 对现有解析器收集全部测试用例和录音式用户指令，逐条对比“旧结果 vs 新路径最终动作”；新增“未命中即交模型”的断言；对预算/权限拒收不变；灰度开关可按用户/工作区回退。

- **不处理的后果**
  - 规则集持续膨胀、说法覆盖永远追不上；误拒收用户明确指令；与 Pi 工具路径产生两套行为；维护者不敢删旧正则。

---

### P1-2 模型目录、价格、协议与思考能力多源硬编码，与 Pi 官方目录不一致

**结论：改为在依赖上扩展（以 Pi catalog 为单一来源 + 本地显式覆盖；预算安全逻辑保留）。**

- **自研位置与代码量**
  - `apps/api/app/assistant/provider_catalog.py:21-75`（75 行）：手写 22 个 provider 的 `PROVIDER_CATALOG`（base_url、默认模型、协议、usage/cost 等），供设置校验与 UI。
  - `apps/api/app/config.py:41-92`：`DEFAULT_LLM_GOAL_TOKENS` 与 `_build_default_llm_goal_budget()` 手写美元价格微单位表与 input ceiling（deepseek-flash、MiniMax-M3、Anthropic 5/25、OpenAI 5/15 等）。`apps/api/app/config.py:241-245`：`structured_completion_options` 对 deepseek 强制禁用 thinking、对 `MiniMax-` 强制 `reasoning_split`。
  - `apps/api/app/llm_connections.py:36-45,129,265,282`（312 行）：模型目录 URL 仅 deepseek/minimax 两个；thinking levels 仅 `("deepseek","https://api.deepseek.com","deepseek-flash")` 一组。
  - `apps/api/app/assistant/runtime_context.py:22-37`：对 `provider == "minimax" and model == "MiniMax-M3"` 硬写 `samplingParams = {"reasoning_split": True}` 并生成 `models.json`。
  - `apps/api/agent_runtime/session.mjs:77-79,114-137`：`cloudTask` 仅认 deepseek/minimax；`minimaxOpenAI` 仅认 `https://api.minimax.cn/v1`/`api.minimax.io/v1`；thinkingLevel 改写仅允许 deepseek 官方端点。
  - `apps/api/app/assistant/model_budget.py`（270 行）中 `_PROVIDER_RESPONSE_MODEL_ALIASES` 硬编码 `deepseek-chat/reasoner → deepseek-flash`，并依赖上述手写价格表做预留。
  - `apps/api/app/topics.py:908,1249`、`semantic_trim.py:371`、`config.py:245` 又在各自调用里重复做 MiniMax-M3/deepseek 特判。

- **被哪些地方调用**
  - 设置与 UI：`provider_catalog_for_settings()`；连接管理：`main.py:9`（`resolve_llm_connection`）、`workspace_settings.py`。
  - 运行时：`assistant/runtime_context.py` → `models.json` → `agent_runtime/session.mjs`（`ModelRuntime.create`）。
  - 预算：`assistant/model_budget.py` 的 `ModelAdmission`，被 `semantic_trim.py:372` 等调用。
  - 结构化调用：`topics.py`、`subtitle_tracks.py`、`semantic_trim.py`。

- **现成能力**
  - `pi-ai/dist/providers/data/*.json`（deepseek、minimax-cn、anthropic、openai、openrouter、google、xai、moonshotai、zai 等 40+），含 `contextWindow`/`maxTokens`/`cost`/`thinkingLevelMap`/`compat`；`pi-ai/dist/models.js` 的 `calculateCost`、`getSupportedThinkingLevels`、`clampThinkingLevel`；`pi-coding-agent` 的 `ModelRegistry`/`ModelRuntime` 读取 `models.json` 并提供 override（`docs/models.md`）。
  - 已知不一致证据：Pi 的 `minimax-cn` 数据中 `MiniMax-M3` 为 anthropic-messages 协议、baseUrl `https://api.minimaxi.com/anthropic`、cost 0.3137/1.2549；项目走 openai 兼容 `api.minimax.cn/v1` 且 config 价格为 1.0/3.0、强制 `reasoning_split`。价格与协议至少有一处不对；是否因账号/端点有意为之未核实。

- **重叠程度：部分重叠。** 目录/价格/能力判断与 Pi 完全重叠；预算的“预留-对账-冻结”是业务安全能力，Pi 不提供，应保留。

- **自研版本多做了什么 / 业务理由**
  - 多做了：在无法信任模型的前提下做费用上限、按 workspace 连接覆盖、离线模型目录拉取（`/models` 限 256KB/8s）、自定义 provider `ai-video-diary`。
  - 理由成立；但“价格和能力”不应由业务代码手写并多处复制。

- **迁移建议**
  - 选 Pi catalog 为价格/上下文/thinking 的主数据源（构建期从已安装 Pi 版本生成静态 JSON，或 Node 侧读取后提供接口）；项目只保留显式的商业计费覆盖表（若实际扣费与公开价不同）并注明来源。
  - 合并 `structured_completion_options` 的模型特判到目录字段（如 `compat`/`samplingParams`）；清除 `session.mjs`、`runtime_context.py`、`topics.py`、`semantic_trim.py` 的重复分支。
  - 统一 `llm_connections.py` 的目录 URL 与 thinking levels 来源。

- **迁移工作量/风险/用户数据**
  - 中：涉及预算与设置展示；错误会导致费用误判或模型参数错误。涉及用户用量与费用记录（敏感），但不改用户内容。
  - 需小心价格单位（micros/1M）与四舍五入规则，先做影子对账。

- **怎么验证行为不变**
  - 用当前所有 provider/model 生成对照表，比较 Pi 数据与项目表；对预算单测做黄金用例（同一 usage 下旧/新预留一致或差异被解释）；用真实连接 smoke test 验证协议与 thinking 生效；迁移期双写日志对账。

- **不处理的后果**
  - 价格/协议继续分叉，预算偏差；每加一个模型要改 5 个文件；Pi 升级后无法直接受益。

---

### P1-3 四套手写 OpenAI 兼容 `/chat/completions` 客户端，重复且绕过统一目录/预算/用量

**结论：改为在依赖上扩展（先抽一个 Python 共享客户端；新功能经 Pi/pi-ai 桥；清理遗留）。**

- **自研位置与代码量**
  - `apps/api/app/llm.py`（593 行）：`DeepSeekScriptGenerator`（161 行起，自建 httpx、`_httpx_post_with_retry` 128 行、`response_format json_object` 203/265 行）、`TemplateScriptGenerator`、`script_generator_from_settings`。接线在 `bootstrap.py:17,168-170`。**可达性存疑**：`main.py:7558-7588` 旧写路由返回 410，`workflow.py` 为旧 LangGraph 流程；仅确认仍被测试引用，生产是否还有调用未核实。
  - `apps/api/app/topics.py`（2172 行）：`OpenAICompatibleCreationTaskTopicGenerator`（164 行，`generate` 204 行，283 行 POST）、`OpenAICompatibleCreationTaskScriptGenerator`（707 行，`generate` 817 行，914 行 POST，async review 1240-1320 行、1267 行新建 `httpx.AsyncClient`、908/1249 行 MiniMax-M3 特判）、旧 `DeepSeekTopicGenerator`（1838 行，1879 行手写 POST）。生产接线：`main.py:1586-1611`、`automation_runtime.py:25,37`。
  - `apps/api/app/subtitle_tracks.py`（763 行）：`OpenAICompatibleSubtitleTranslationProvider`（183 行，`translate` 220 行，264 行 `response_format`，273 行 POST）。
  - `apps/api/app/creation/skills/semantic_trim.py`（552 行）：`select_deletions`（355-430 行）自建 httpx、工具调用 schema、`thinking` 特判（371 行）、`ModelAdmission` 预留（372 行），绕过统一客户端。
  - 共同重复：headers/鉴权、payload 拼装、超时/重试/退避、HTTP 错误映射、JSON/JSON Schema 解析、usage 提取、thinking/reasoning 适配。每处都不同步。

- **被哪些地方调用**
  - `topics.py` 两个新类：选题/脚本生成路由与自动化；`subtitle_tracks.py`：字幕翻译；`semantic_trim.py`：Pi 工具 `run_semantic_trim`（`assistant/task_business.py` 注入 settings）；`llm.py`：旧 Episode 流程（可达性未核实）。

- **现成能力**
  - Pi 的 provider/流式/工具调用/成本计算由 `pi-ai` 与 `pi-agent-core` 提供（Node）；Python 侧没有官方 SDK，但 Pi 官方提供 RPC/子进程集成文档（`docs/rpc.md`、`docs/cli-integration.md`）以及本仓库已有的 `apps/api/agent_runtime` Node 桥。Python `httpx` 提供传输层，但不提供模型协议适配。

- **重叠程度：部分重叠（HTTP 模型调用/JSON 解析/用量），但受语言边界约束。** 不是简单“换成 Pi 就行”：这些是 Python 服务端的批量生成任务，走 Pi 的 agent 会话会引入 Node 子进程与代理循环开销。

- **自研版本多做什么 / 真实理由**
  - 多做：各自的自定义提示词、结构化输出 schema、局部 Qwen 分支、预算预约、单次调用超时；业务理由真实。但没有理由保留四份重复的 HTTP 适配与三套 thinking/reasoning 分支。

- **迁移建议**
  - 第一步：抽出 Python 内部 `llm_client`（httpx 传输、重试、错误分类、JSON 校验、usage 统一、thinking 选项来自 Pi catalog），迁移 `topics.py`/`subtitle_tracks.py`/`semantic_trim.py`，删除 `llm.py`/旧 `DeepSeekTopicGenerator`（若确认无生产调用）。
  - 第二步（可选）：新增需要工具调用/多轮/复杂模型的场景优先经 `agent_runtime` 的 Pi 桥，不在 Python 再长第五套客户端。

- **迁移工作量/风险/用户数据**
  - 中：逐个迁移可灰度；涉及用户脚本、选题、字幕文本发送给模型（敏感），以及费用。需保持超时与错误文案、重试次数不变，避免重复计费。
  - 不改变对外接口；风险集中在 JSON 容错差异与重试行为。

- **怎么验证行为不变**
  - 对每个调用点用录制的 HTTP 请求/响应做契约测试，断言 payload 字段、重试次数、错误映射、usage 统计一致；线上按开关切一个调用点；保留旧客户端回退一个版本。

- **不处理的后果**
  - 成本/用量口径继续分散，新模型协议（如 Anthropic messages）要改多处；重试与超时策略不一致；安全脱敏/日志规则难统一。

---

### P2-4 自研 `phase-v1` JSONL 宿主协议与阶段超时状态机 vs Pi 官方 RPC

**结论：保留（看似相同实则不同），建议只收敛通用部分。**

- **自研位置与代码量**
  - `apps/api/agent_runtime/host.mjs`（324 行，21 行 `AI_VIDEO_DIARY_AGENT_HOST_PROTOCOL = "phase-v1"`，39-40 行 `maxTurns=6`/`maxTools=12`，70-191 行自定义消息：`diary_model_reserve`/`diary_model_decision`、`diary_business_call`、`diary_input_checkpoint`、`diary_abort`、`diary_abort_ack`）。
  - `apps/api/app/assistant/process_runner.py`（455 行，22-106 行 `_PhaseDeadlines` 跟踪 startup/model/handoff/compaction/tool/business_request 阶段超时，106 行 `run_pi_streaming`）。
  - `apps/api/agent_runtime/result.mjs`（178 行）、`model-attempts.mjs`（232 行，`catalogEstimate` 13-23 行复用 Pi `sdkUsage.cost.total`，215 行回填）、`context-policy.mjs`（274 行，压缩阈值通过 Pi `settingsManager.getCompactionSettings/applyOverrides` 设置）。

- **被哪些地方调用**
  - Python 入口 `assistant/turn.py` → `assistant_pi.py`（279 行）→ `process_runner.run_pi_streaming`；Node 侧 `session.mjs` 通过 Pi SDK 的 `createAgentSession`/`ModelRuntime` 运行，工具经 `agent_tools/`（`diary_tools.ts`）扩展注册，原生读写/命令用 Pi 的 `createReadToolDefinition` 等（`native-tools.mjs:1-253`）。

- **现成能力**
  - Pi RPC（`docs/rpc.md`、`docs/rpc-commands.md`）提供 JSONL 双向命令/事件、abort、steer、follow_up、compact，供非 Node 语言做子进程集成。Pi SDK 提供事件与 session 控制。

- **重叠程度：部分重叠。** 通用会话命令/事件与 RPC 重叠；但 `diary_business_call`（宿主业务回调）、模型预算预留/决策、输入检查点、逐阶段超时、结果复审/证据续作（`output-review-continuation.mjs`、`home-evidence-continuation.mjs`）、原生工具回执幂等，Pi 的公开 RPC 并不直接提供。

- **自研版本多做了什么 / 业务理由**
  - 多做了宿主的审批与安全边界（模型调用前预留预算、工具调用经宿主权限与事务、阶段超时、可回放结果）。这是本项目核心业务，不是无意义重造。反过来，Pi SDK 的会话/压缩/扩展并没有被重造（`session.mjs` 直接调用 SDK）。

- **迁移建议/工作量**
  - 不建议改成纯 RPC：会丢掉预算拦截和业务回调。低风险优化仅是将“通用请求/响应/取消”格式尽量对齐 RPC 语义，或评估 `ModelRuntime.dispose()`（1.11.0）与事件清理。工作量小，收益有限，可延后。

- **风险/用户数据**：低；消息中包含用户任务上下文与工具参数，协议层日志需继续脱敏（现有 `projection.py`/`stream_response.py` 已做）。

- **怎么验证**：现有 `agent_runtime/tests/*.test.mjs`、`tests/test_assistant_sdk.mjs`（CI `.github/workflows/ci.yml:96`）；任何格式调整前先冻结事件快照测试。

- **不处理的后果**：可接受；主要代价是 `process_runner.py` 的 455 行阶段状态机需要随 Pi 事件变化维护。

---

### P2-5 内部重复：子进程封装、运行记录/用量投影、schema 校验

**结论：应当保留的保留；内部重复抽公共模块（无第三方替代）。**

1. **子进程/ffmpeg 封装重复**
   - 位置：`avatar_lipsync.py`（3 处）、`voice_clone.py`、`video_pipeline.py`、`visual_semantics.py`、`asr.py`、`visual_understanding.py`、`quality_checks.py`、`montage.py`、`device_runtime.py`、`media_execution/worker.py`、`video.py`、`main.py` 等至少 11 个文件各自定义 `_run_command`/`_run_process`/`_run`。
   - 现成能力：ffmpeg/ffprobe 本身是外部工具；依赖中没有 ffmpeg wrapper（`uv.lock` 未装 ffmpeg-python）。子进程调用 stdlib 即可。
   - 真实理由：各媒体模块带各自授权、超时、输出上限、原子写入约束。判断：**看似相同实则不同，保留语义、抽薄公共 helper**（统一超时/取消/日志/错误分类，业务约束留在调用方）。工作量小；风险低；验证用各模块现有单测和一次真实媒体 smoke test。不处理：修复安全/超时问题需改十处。
2. **两套运行记录/用量投影**
   - `apps/api/app/agent_runs/`（`contracts.py` 695、`projection.py` 1319、`records.py` 1274、`runtime.py` 1504、`telemetry.py` 784 等，共约 5,800 行）把执行事实投影为 AgentRun/Attempt/Step/ToolReceipt，并将安全白名单字段导出到 OpenTelemetry（`telemetry.py` 是仓库唯一使用 `opentelemetry-api/sdk` 的地方，属正确使用）。
   - `apps/api/app/assistant/trace.py`（536 行）、`assistant/model_usage.py`（227 行）、`agent_runtime/result.mjs`（178 行）也各自从 Pi 事件汇总 attempts/usage/trace/status。
   - 判断：**部分重叠，内部单一事实源问题**。应指定 `agent_runtime` 输出为唯一原始事实，`agent_runs` 与 `assistant/trace` 只做投影，不各自计数；`model_usage.py` 的对外安全清洗（冲突判定）保留。工作量中；涉及用户用量数据；验证用同一会话对比三处 token/费用数字一致。不处理：账单/排障数字对不上。
3. **JSON Schema 子集校验**
   - `apps/api/app/media_script_tools.py:53-125` 手写 `validate_parameter_schema`（封闭对象、≤16 标量、无 `$ref`/嵌套/nullable/pattern）。
   - 现状：依赖未装 `jsonschema`；Pydantic 2.13 不直接消费任意 JSON Schema；Pi 侧 `pi-schema` 在 Node。判断：**看似相同实则不同，保留**（受限子集是安全边界）。若未来要扩展 schema，再引入 `jsonschema` 并保持白名单。不处理：无风险。
4. **其他确认“应当保留”的复用**
   - Pi：`native-tools.mjs` 用 SDK 工具定义；`context-policy.mjs` 在 Pi 压缩设置上扩展；`agent_runtime/session.mjs` 用 `DefaultResourceLoader` 加载随包 skills/prompts/extension；`agent_tools/` 用 Pi extension 注册业务工具——均非重复造轮子。
   - 认证与密钥：`auth.py` 用 PyJWT `PyJWKClient` 本地校验；`workspace_settings.py:30-57,162-249` 通过系统钥匙串（`security` 服务前缀）存密钥；设备/成员/许可（`device_accounts.py`、`local_members.py`、`member_permits.py`）为业务授权模型。保留。
   - 知识库解析：`knowledge_parsers/{word,excel,office_package,office_tables}.py` 合理使用 `pypdf`/`python-docx`/`openpyxl`/`defusedxml`/`zipfile`，只补了大小/重复/加密/压缩方式校验。保留。
   - 媒体处理：`audio_waveform.py` 用 ffmpeg 解码 + stdlib 计算峰值；`audio_delivery_assembly.py`/`narration_pcm.py` 用 `wave`；模型安装（`model_installer.py`、`model_install_execution.py`、`model_runtime.py`）自研断点续传/完整性/状态机，因无 `huggingface_hub` 依赖且有离线/外接盘/许可证约束，暂时保留（未逐行审计下载循环，标注未核实）。
   - 排队与状态：`device_scheduler.py`（2213 行）、`task_runtime.py`、`automation_runtime.py`、`scheduled_tasks.py` 自研设备资源租约/幂等/状态持久化；项目依赖无 Celery/RQ/APScheduler/Prefect，且需离线单机、设备隔离与审计。判断：保留；是否可局部替换未核实。
   - 安全 URL/SSRF：`media_link_import.py`（588 行）逐跳重定向与地址校验，httpx 不提供 SSRF 防护，保留。
   - 会话锁：`assistant/sessions.py`（13 行）进程内 `threading.Lock`，单机部署足够。
   - `workflow.py` 的 `langgraph`（仅此一处使用）与已退役路由相关，属遗留依赖而非重复实现；若确认不可达可清理依赖（未核实）。

---

## 四、分批修复建议（每批可独立验证和回退）

**Batch A（最低风险，先做）：冻结并收缩意图正则**
- 停止新增中文同义词；删除/开关化三个拒收闸门（`intent_use_case.py:48-50`、`bound_commands.py:42-47`、`local_edit.py:97-99` 的强制报错）；确认 `llm.py`/旧 `DeepSeekTopicGenerator` 是否可删。
- 验证：现有单测 + 构造“换说法/否定词”样例集，断言不再误拒收；灰度开关可回退。
- 回退：单开关恢复旧行为。

**Batch B：模型目录/价格/能力单一来源**
- 从已安装 Pi 版本生成模型数据；`provider_catalog.py`、`config.py` 价格表、`llm_connections.py` 的目录 URL/thinking levels、`runtime_context.py`/`session.mjs`/`topics.py`/`semantic_trim.py` 的模型特判统一读取；保留预算预留逻辑与商业覆盖表。
- 验证：全模型对照表、预算黄金用例、真实连接 smoke test、双写对账数天。
- 回退：保留旧表为 fallback 开关。

**Batch C：合并 Python 侧大模型 HTTP 调用**
- 先抽共享 `llm_client`（重试/错误/JSON/usage/thinking），依次迁移 `subtitle_tracks.py` → `semantic_trim.py` → `topics.py`；`llm.py` 走删除或迁移。
- 验证：录制请求契约测试、错误路径测试、逐调用点开关；关注重试次数与计费不重复。
- 回退：每个调用点独立开关回旧实现。

**Batch D：内部去重（低优先级）**
- 抽子进程公共 helper；确定用量唯一事实源并让 `agent_runs`/`assistant/trace` 对齐；其余保留项不动。

**Batch E（可选，延后）：Pi 升级与协议**
- 评估 1.10.0 → 1.11.0（`ModelRuntime.dispose()`、新模型类型）；先跑 `runtime_checks` 与 `agent_runtime/tests/*.test.mjs`、`tests/test_assistant_sdk.mjs`，再决定是否放宽版本钉死。

---

## 五、覆盖说明

**已查（读源码/类型/文档/锁文件）**
- 依赖底数：根 `package.json`、`pnpm-workspace.yaml`、`pnpm-lock.yaml`、`apps/*/package.json`、`apps/api/pyproject.toml`、`apps/api/uv.lock`、`.github/workflows/ci.yml`。
- Pi 1.10.0：`pi-coding-agent/dist/index.d.ts`、`docs/{sdk,compaction,models,rpc,rpc-commands,cli-integration,extensions}.md`、`core/extensions/types.d.ts`、`pi-ai/dist/models.js`、`pi-ai/dist/providers/data/*.json`；1.11.0 CHANGELOG。
- `apps/api/agent_runtime/` 全部 9 个 `.mjs`；`tests/test_assistant_sdk.mjs` 与 `agent_runtime/tests/` 存在性。
- `apps/api/app/assistant/` 核心：`assistant_pi.py`、`turn.py`、`process_runner.py`、`projection.py`、`stream_response.py`、`runtime_context.py`、`local_edit.py`、`subtitle_completion.py`、`sessions.py`、`script_generation_policy.py`、`model_budget.py`、`model_usage.py`、`provider_catalog.py`、`trace.py`、`task_turn_use_case.py`（关键段落）、`task_business.py`（关键段落）。
- Python 大模型调用点：`llm.py`、`topics.py`、`subtitle_tracks.py`、`creation/skills/semantic_trim.py`；旧流程可达性：`workflow.py`、`bootstrap.py`、`main.py` 相关路由。
- 模型配置与密钥：`config.py`、`llm_connections.py`、`workspace_settings.py`、`auth.py`。
- 意图解析：`command_compile.py`、`bound_commands.py`、`fixed_shot.py`、`fixed_audio.py`、`subtitle_style.py`、`compound_edits.py`、`visual_effects.py`、`intent_use_case.py`、`command_preview_use_case.py` 调用点、中文正则分布统计。
- 工具与媒体抽查：`media_script_tools.py`、`media_link_import.py`、`audio_waveform.py`、`knowledge_parsers/*`、`model_installer.py`/`model_runtime.py`（概览）。
- 运行记录与调度：`agent_runs/` 文件与规模、`telemetry.py` 依赖、`device_scheduler.py` 概览；`apps/api/app/agent_tools/` 概览。

**未查或只抽查（原因）**
- `apps/web`、`apps/desktop` 未逐文件审：本次重点是后端运行时与模型/意图/媒体；前端依赖版本取自锁文件。
- 约 258k 行 Python 未逐行通读，采用“关键词/调用链/重点文件”审计；未读全部业务路由与测试实现。
- 未执行测试、构建或真实模型调用；所有误判例子为静态推演（未运行）。
- 未核实：`llm.py` 与旧 `DeepSeekTopicGenerator` 在生产是否仍有非测试调用；Electron 安装包是否内嵌独立 Pi 副本（仅确认本机 1.10.0 安装与 CI 钉版）；MiniMax-M3 两端协议差异是否有意；Pi 1.11.0 升级兼容性；`device_scheduler.py` 各状态机细节；模型下载循环逐行正确性。

---

## 六、需要拍板的问题

1. **中文指令快路径的范围**：是否同意“只保留封闭语法/UI 结构化动作 + 离线纯文本编辑”，删除 `_INCOMPLETE` 与“只讨论”等拒收正则，其余交模型？离线 `local_only` 还要支持哪些说法？
2. **模型目录与价格谁是唯一来源**：以 Pi catalog 为准加商业覆盖表，还是继续项目自维护？是否允许升级到 Pi 1.11.0（会动版本钉死处）？
3. **Python 大模型调用收敛方式**：抽共享 Python 客户端（推荐，成本低），还是把批量生成/翻译逐步迁到 Pi/Node 桥（能力更统一但工程量大）？
4. **遗留代码去留**：`llm.py`、旧 `DeepSeekTopicGenerator`、`workflow.py` 的 LangGraph 是否确认不可达并删除？删前需要谁确认？
5. **用量/费用单一事实源**：`agent_runtime` 原始事件、`agent_runs`、`assistant/trace`、`model_usage` 以哪一层为准？
6. **顺手项**：是否允许为工具参数校验引入 `jsonschema`（否则维持自研受限子集）；是否统一子进程封装（不引入第三方库）。

---

### 附：Pi 相关证据路径速查

- Pi 安装根：`/Users/Zhuanz/.pi/agent/install/releases/1.10.0/node_modules/@earendil-works/`
- SDK 类型：`pi-coding-agent/dist/index.d.ts`
- 文档：`pi-coding-agent/docs/sdk.md`、`compaction.md`、`models.md`、`rpc.md`、`rpc-commands.md`、`cli-integration.md`、`extensions.md`
- 模型数据与成本：`pi-ai/dist/models.js`、`pi-ai/dist/providers/data/*.json`
- 最新版：`https://registry.npmjs.org/@earendil-works/pi-coding-agent/latest`（1.11.0，2026-12-21）；CHANGELOG 临时副本 `/tmp/pi-audit.2s98nr/package/CHANGELOG.md`
- 项目复用点：`apps/api/agent_runtime/session.mjs`（`createAgentSession`、`ModelRuntime.create`、`DefaultResourceLoader`）、`context-policy.mjs`（压缩设置）、`native-tools.mjs`（Pi 原生工具定义）、`model-attempts.mjs`（`sdkUsage.cost.total`）、`apps/api/app/agent_tools/diary_tools.ts`（Pi extension）
