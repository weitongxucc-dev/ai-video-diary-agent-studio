import { readFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import {createNativeTaskTools} from './native-tools.mjs';
import {configureContextCompaction, withCurrentTaskContext, withUniqueMaterialEvidence, subtitleEditView} from './context-policy.mjs';
import {loadSkillManifests} from './skills/manifest.mjs';
import {readPackagedCreationSkill} from './skills/read-packaged-skill.mjs';

export const PI_VERSION = "1.10.0";
const resources = dirname(fileURLToPath(import.meta.url));
const TASK_OBJECT_TOOL = "read_task_object";

function withUniqueTaskObjectPages(messages, taskId) {
  // Match only consecutive reads in one input. Other tools and missing receipts
  // break the chain. The SDK keeps each complete original in session history.
  const callIds = new Set();
  const receiptIds = new Set();
  const ambiguous = new Set();
  for (const message of messages) {
    if (message.role === "assistant") {
      for (const call of message.content) {
        if (call.type !== "toolCall" || !call.id) continue;
        if (callIds.has(call.id)) ambiguous.add(call.id);
        callIds.add(call.id);
      }
    } else if (message.role === "toolResult" && message.toolCallId) {
      if (receiptIds.has(message.toolCallId)) ambiguous.add(message.toolCallId);
      receiptIds.add(message.toolCallId);
    }
  }

  const pending = new Map();
  const pages = new Map();
  const references = new Map();
  let pageReadNumber = 0;
  let scope;
  for (const [index, message] of messages.entries()) {
    if (message.role === "assistant" && message.stopReason === "toolUse") {
      if (pending.size) pages.clear();
      pending.clear();
      const calls = message.content.filter(block => block.type === "toolCall");
      if (calls.length && calls.every(call => call.name === TASK_OBJECT_TOOL && call.id && !ambiguous.has(call.id))) {
        for (const call of calls) pending.set(call.id, call.arguments);
      } else {
        pages.clear();
      }
      continue;
    }
    const args = pending.get(message.toolCallId);
    if (message.role !== "toolResult" || message.toolName !== TASK_OBJECT_TOOL || !args) {
      pending.clear();
      pages.clear();
      continue;
    }
    pending.delete(message.toolCallId);
    const {invocation_input_id: inputId, ...page} = message.details ?? {};
    const body = message.content?.length === 1 && message.content[0].type === "text" && message.content[0].text;
    if (message.isError !== false || typeof inputId !== "string" || !inputId
        || page.task_id !== taskId || typeof page.timeline_version_id !== "string" || !page.timeline_version_id
        || !Number.isSafeInteger(page.timeline_sequence)
        || page.kind !== args.kind || !Array.isArray(page.items) || body !== JSON.stringify(page)) {
      pages.clear();
      continue;
    }
    const currentScope = JSON.stringify([inputId, page.timeline_version_id, page.timeline_sequence]);
    if (scope !== currentScope) pages.clear();
    scope = currentScope;
    const key = JSON.stringify(args);
    const readNumber = ++pageReadNumber;
    const anchor = pages.get(key);
    if (anchor?.body === body) {
      // Point to the exact earlier full receipt, even after a change on the same page.
      const reference = `读取成功。正文与本次输入中往前数第 ${readNumber - anchor.readNumber} 条任务对象回执的完整正文逐字一致，请使用那条同参数回执。`;
      if (Buffer.byteLength(body) > Buffer.byteLength(reference)) {
        references.set(index, reference);
        continue;
      }
    }
    pages.set(key, {body, readNumber});
  }
  return references.size ? messages.map((message, index) => references.has(index)
    ? {...message, content: [{type: "text", text: references.get(index)}]} : message) : messages;
}

/** One SDK session owns the model loop, history, compaction and input queues.
 * Product repositories retain authorization, draft CAS and operation receipts.
 * No project/user extensions or personal context are discovered. Native SDK
 * definitions are installed only with task-bound host operations, never local defaults.
 */
export async function openCreationSession({ modulePath, cwd, sessionDir, sessionId,
  subtitleOnly = false, message: originalInput, modelBudgetEnabled = false,
  modelId, modelProvider, thinkingLevel, taskContext, systemPrompt, extensionPath, tools, customTools = [], extensionFactories = [], businessCall, nativeCall, instrumentRuntime, nativeEnabled=false }) {
  const packageRoot = dirname(dirname(modulePath));
  const installed = JSON.parse(await readFile(join(packageRoot, "package.json"), "utf8"));
  if (installed.version !== PI_VERSION) {
    throw new Error(`视频创作运行候选需要 Pi ${PI_VERSION}，当前为 ${installed.version}；请先验证升级兼容性。`);
  }
  const sdk = await import(pathToFileURL(modulePath).href);
  const productModule = extensionPath ? await import(pathToFileURL(extensionPath).href) : null;
  const discoverEditTools = modelProvider === "lmstudio" && tools.includes("codemode")
    && tools.includes("preview_typed_edit") && tools.includes("apply_typed_edit");
  const discoverTaskTools = discoverEditTools && Boolean(process.env.AI_VIDEO_DIARY_AGENT_TASK_ID) && Boolean(productModule);
  const productExtension = productModule?.createDiaryExtension(
    process.env, businessCall, discoverTaskTools ? new Set(tools) : undefined,
  );
  const nativeRuntime = nativeEnabled ? createNativeTaskTools({
    sdk, callNative: nativeCall, turnId: process.env.AI_VIDEO_DIARY_AGENT_TURN_ID,
    inputId: process.env.AI_VIDEO_DIARY_AGENT_INPUT_ID || process.env.AI_VIDEO_DIARY_AGENT_TURN_ID,
    userInstruction: process.env.AI_VIDEO_DIARY_AGENT_USER_INSTRUCTION,
    needsEditDirection: productExtension?.needsEditDirection,
  }) : null;
  const nativeTools=nativeRuntime?.tools ?? [];
  process.env.AI_VIDEO_DIARY_AGENT_NATIVE_TOOLS=nativeTools.map(tool=>tool.name).join(',');
  const settingsManager = sdk.SettingsManager.inMemory({
    ...(discoverEditTools ? {codemode: {mode: "only", inlineBudget: 0}} : {}),
    steeringMode: "one-at-a-time", followUpMode: "one-at-a-time",
    // Retry a transient provider request once. Replaying an entire Agent turn
    // could repeat a business action that the host has already committed.
    retry: { enabled: false, provider: { maxRetries: 1 } },
  });
  let currentTaskContext = taskContext;
  const taskId = process.env.AI_VIDEO_DIARY_AGENT_TASK_ID;
  const homePlanning = taskId === "" && process.env.AI_VIDEO_DIARY_AGENT_STAGE === "";
  const modelContextExtension = agent => agent.on('context', event => {
    const scoped = currentTaskContext ? withCurrentTaskContext(event.messages, currentTaskContext, {keepTaskReads:subtitleOnly}) : event.messages;
    const evidence = taskId || (homePlanning && !currentTaskContext) ? withUniqueMaterialEvidence(scoped) : scoped;
    const messages = taskId ? withUniqueTaskObjectPages(evidence, taskId) : evidence;
    if (messages !== event.messages) return {messages};
  });
  // Pi folds prompt/tool deltas after the context handler inserts our snapshot.
  const subtitleExtension = agent => agent.on('context_with_system', ({messages}) => {
    if (taskId && currentTaskContext?.task_id === taskId && originalInput) {
      return {messages:subtitleEditView(messages, originalInput, currentTaskContext)};
    }
  });
  const taskDiscoveryGuidance = discoverTaskTools
    ? "Codemode 按本轮授权列出工具。先找名称，只返回名称列表："
      + "return (await searchTools('要完成的动作', {limit: 6})).map(({name}) => name)。"
      + "选定名称后，一次只用 return await api('工具名') 读取一个签名及其约束。"
      + "单个编辑签名过长时，调用 read_task_edit_capabilities，只返回当前操作所需的字段。"
      + "发现工具不授予额外权限。\n"
    : "";
  const compactCodemode = discoverTaskTools
    ? [(await import('../agent_tools/controlled_codemode.ts')).compactTaskCodemodePrompt]
    : [];
  const cloudTask = Boolean(process.env.AI_VIDEO_DIARY_AGENT_TASK_ID)
    && (modelProvider === "deepseek" || modelProvider === "minimax");
  const cloudPrompt = cloudTask ? [agent => agent.on("before_agent_start", ({systemPromptOptions}) => {
    // Only the model-facing prompt uses virtual paths. The runtime and the
    // name-based skill reader still use the packaged resources.
    systemPromptOptions.cwd = "/task/work";
    systemPromptOptions.skills = [];
  })] : [];
  const resourceLoader = new sdk.DefaultResourceLoader({
    cwd, agentDir: cwd, settingsManager,
    noExtensions: true, noSkills: true, noContextFiles: true,
    noPromptTemplates: true, noThemes: true,
    additionalSkillPaths: [join(resources, "skills")],
    additionalPromptTemplatePaths: [join(resources, "prompts")],
    extensionFactories: [...(productExtension ? [productExtension.extension] : []),
      ...compactCodemode, ...extensionFactories, ...cloudPrompt, modelContextExtension,
      ...(subtitleOnly ? [subtitleExtension] : [])],
    systemPrompt: `${systemPrompt}
创作方法按需用 read_creation_skill 读取：原声口播 source-speech、旁白配素材 narration-materials、局部修改 local-edit、动画模板与程序化制作 visual-template、受控粗剪适配 cut-as-code-video-cut、参考视频复刻适配 openfilm-replicate。
${await readFile(join(resources,"prompts/action-selection.md"),"utf8")}
${await readFile(join(resources,"prompts/review-result.md"),"utf8")}
${taskDiscoveryGuidance}${nativeEnabled?'原生工具通过当前任务宿主执行。先读 open_task_working_context；文件API的 /task 是虚拟路径，Shell从work执行并使用相对路径（../inputs、../outputs），不把虚拟绝对路径当真实磁盘位置。可按真实错误改程序；产物先登记，再沿现有编辑入口预览和采用，不能把执行成功说成作品已采用。文字模型不直接接收原始图片/音视频；必要观察沿已授权局部分析取得。':''}`,
  });
  const skillManifests = await loadSkillManifests(join(resources, "skills"));
  await resourceLoader.reload();
  const errors = resourceLoader.getExtensions().errors;
  if (errors.length) throw new Error(errors.map(error => error.error).join("\n"));
  const modelRuntime = await sdk.ModelRuntime.create({
    authPath: join(cwd, "auth.json"), modelsPath: join(cwd, "models.json"),
    allowModelNetwork: false,
  });
  const runtimeProvider = modelProvider === "anthropic" ? "anthropic" : "ai-video-diary";
  let model = modelRuntime.getModel(runtimeProvider, modelId);
  if (!model) throw new Error("当前视频创作模型没有加载；未选择其他服务。");
  const known = modelProvider ? modelRuntime.getModel(modelProvider, modelId) : undefined;
  const endpoint = model.baseUrl.replace(/\/+$/,'');
  const knownEndpoint = known?.api === model.api && known.baseUrl.replace(/\/+$/,'') === endpoint;
  const minimaxOpenAI = modelProvider === 'minimax'
    && ['https://api.minimax.cn/v1','https://api.minimax.io/v1'].includes(endpoint);
  const matchingCatalog = knownEndpoint || minimaxOpenAI ? known : undefined;
  let budgetContextWindow = null;
  if (model.api === 'openai-completions' && (matchingCatalog || modelBudgetEnabled === true)) {
    const configured = JSON.parse(await readFile(join(cwd,'models.json'),'utf8'))
      .providers['ai-video-diary'].models.find(value => value.id === modelId);
    budgetContextWindow = configured.contextWindow ?? matchingCatalog?.contextWindow ?? null;
    // Preserve the selected protocol's output cap, API and endpoint. Only
    // model-level capabilities come from the SDK's existing model catalog.
    if (matchingCatalog) model = {...model,contextWindow:budgetContextWindow,
      reasoning:configured.reasoning ?? matchingCatalog.reasoning};
  } else if (matchingCatalog) {
    budgetContextWindow = matchingCatalog.contextWindow;
  }
  if (thinkingLevel !== undefined) {
    // The saved connection has already checked the model's supported levels.
    // Pi otherwise clamps max to high for a custom OpenAI-compatible model.
    if (modelProvider !== "deepseek" || endpoint !== "https://api.deepseek.com"
        || model.api !== "openai-completions") {
      throw new Error("当前连接不支持所选的思考强度，请重新选择。");
    }
    model = {...model, reasoning: true, thinkingLevelMap: {...model.thinkingLevelMap, max: "max"}};
  }
  instrumentRuntime?.(modelRuntime, requestModel =>
    requestModel.id === model.id && requestModel.provider === model.provider && requestModel.api === model.api
    && requestModel.baseUrl.replace(/\/+$/,'') === endpoint ? budgetContextWindow : null);
  if (process.env.AI_VIDEO_DIARY_LLM_ANONYMOUS_LOCAL === "1") {
    model = { ...model, headers: { ...model.headers, Authorization: null } };
    const stream = modelRuntime.streamSimple.bind(modelRuntime);
    modelRuntime.streamSimple = (requestModel, context, options = {}) => {
      const transport = options.fetch ?? globalThis.fetch;
      return stream(requestModel, context, { ...options, fetch: (request, init) =>
        transport(request, { ...init, redirect: "error" }) });
    };
  }
  configureContextCompaction(settingsManager, model);
  const previous = sdk.SessionManager.findById(cwd, sessionId, sessionDir);
  const sessionManager = previous
    ? sdk.SessionManager.open(previous, sessionDir, cwd)
    : sdk.SessionManager.create(cwd, sessionDir, { id: sessionId });
  let skillReferences = JSON.parse(process.env.AI_VIDEO_DIARY_AGENT_SELECTED_REFERENCES || "[]");
  let skillInputId = process.env.AI_VIDEO_DIARY_AGENT_INPUT_ID;
  const skillReader = {
    name: "read_creation_skill", label: "读取创作方法",
    description: "按名称读取本产品随版本发布的创作 Skill；不接受文件路径或用户提供的执行代码。",
    ...(discoverEditTools ? {exposure: "model-only"} : {}),
    parameters: { type: "object", properties: { name: { type: "string" } }, required: ["name"], additionalProperties: false },
    execute: (_id, { name }) => readPackagedCreationSkill({
      skills: resourceLoader.getSkills().skills, manifests: skillManifests, references: skillReferences, inputId: skillInputId,
    }, name),
  };
  const result = await sdk.createAgentSession({
    cwd, agentDir: cwd, modelRuntime, model, settingsManager, sessionManager,
    // Start from Pi 1.10's fresh-session default even on resume. Pi clamps it
    // to the selected model. Never restore a previous turn's explicit level.
    thinkingLevel: thinkingLevel ?? "medium",
    resourceLoader, noTools: "builtin", tools: [...tools, skillReader.name,...nativeTools.map(tool=>tool.name)],
    customTools: [...customTools, skillReader,...nativeTools],
  });
  if (discoverTaskTools) {
    // Keep the SDK allowlist intact. Codemode tools stay callable and
    // discoverable without appearing as active function declarations.
    const active = result.session.getActiveToolNames();
    result.session.setActiveToolsByName(active.filter(name => !productExtension.onDemandTools.has(name)));
  }
  if (nativeRuntime) result.session.subscribe(event=>{if (event.type==='turn_start') nativeRuntime.beginRound();});
  return { ...result, resourceLoader, version: installed.version, rebindTools:async environment=>{
    // A newly consumed input has its own frozen scope and must read fresh facts.
    currentTaskContext = null;
    skillReferences = JSON.parse(environment.AI_VIDEO_DIARY_AGENT_SELECTED_REFERENCES || "[]");
    skillInputId = environment.AI_VIDEO_DIARY_AGENT_INPUT_ID;
    await productExtension?.rebind(environment);nativeRuntime?.rebind(environment);
  }};
}
