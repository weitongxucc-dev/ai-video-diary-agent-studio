import { readFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import {createNativeTaskTools} from './native-tools.mjs';
import {configureContextCompaction, withCurrentTaskContext, withUniqueMaterialEvidence, withUniqueTaskReads} from './context-policy.mjs';
import {CORE_CREATION_METHODS, discoverPackagedCreationSkills, readPackagedCreationSkill} from './skills/read-packaged-skill.mjs';

import { exactThinkingModel, PI_VERSION, piTransportModel } from "./pi-model-catalog.mjs";
export { PI_VERSION };
const resources = dirname(fileURLToPath(import.meta.url));

/** One SDK session owns the model loop, history, compaction and input queues.
 * Product repositories retain authorization, draft CAS and operation receipts.
 * No project/user extensions or personal context are discovered. Native SDK
 * definitions are installed only with task-bound host operations, never local defaults.
 */
export async function loadCreationSdk(modulePath) {
  const packageRoot = dirname(dirname(modulePath));
  const installed = JSON.parse(await readFile(join(packageRoot, "package.json"), "utf8"));
  if (installed.version !== PI_VERSION) {
    throw new Error(`视频创作运行候选需要 Pi ${PI_VERSION}，当前为 ${installed.version}；请先验证升级兼容性。`);
  }
  return import(pathToFileURL(modulePath).href);
}

export function creationRuntimeProvider(provider) {
  return provider === "anthropic" ? "anthropic" : "ai-video-diary";
}

export function creationSessionSettings(sdk, discoverEditTools = false) {
  return sdk.SettingsManager.inMemory({
    ...(discoverEditTools ? {codemode: {mode: "only", inlineBudget: 0}} : {}),
    steeringMode: "one-at-a-time", followUpMode: "one-at-a-time",
    // Retry a transient provider request once. Replaying an entire Agent turn
    // could repeat a business action that the host has already committed.
    retry: { enabled: false, provider: { maxRetries: 1 } },
  });
}

export async function openCreationSession({ modulePath, cwd, sessionDir, sessionId,
  modelBudgetEnabled = false, contextBeforeEntryId,
  modelId, modelProvider, thinkingLevel, taskContext, systemPrompt, extensionPath, tools, customTools = [], extensionFactories = [], businessCall, authorizeWrite, nativeCall, instrumentRuntime, nativeEnabled=false }) {
  const sdk = await loadCreationSdk(modulePath);
  const productModule = extensionPath ? await import(pathToFileURL(extensionPath).href) : null;
  // Codemode uses the OpenAI grammar variant.
  const discoverEditTools = Boolean(modelProvider) && modelProvider !== "anthropic" && tools.includes("codemode")
    && tools.includes("preview_typed_edit") && tools.includes("apply_typed_edit");
  const discoverTaskTools = discoverEditTools && Boolean(process.env.AI_VIDEO_DIARY_AGENT_TASK_ID) && Boolean(productModule);
  const searchTools = Boolean(productModule) && !discoverTaskTools && (
    tools.includes("codemode") || tools.includes("search_material_library"));
  const discovery = discoverTaskTools ? {mode: "codemode"} : searchTools
    ? {mode: "tool_search", createToolSearchExtension: sdk.createToolSearchExtension} : undefined;
  const productExtension = productModule?.createDiaryExtension(
    process.env, businessCall, discovery ? new Set(tools) : undefined, discovery, authorizeWrite,
  );
  const previewMode = environment => JSON.parse(environment.AI_VIDEO_DIARY_AGENT_TASK_VERSION || "null")?.execution_mode === "preview_only";
  let previewOnly = previewMode(process.env);
  const scopeTools = agent => agent.on("context_with_system", ({messages}, ctx) => {
    try { return {messages: productExtension.projectToolDeclarations(messages)}; }
    catch (error) { ctx.abort(); throw error; }
  });
  const nativeRuntime = nativeEnabled ? createNativeTaskTools({
    sdk, callNative: nativeCall, turnId: process.env.AI_VIDEO_DIARY_AGENT_TURN_ID,
    inputId: process.env.AI_VIDEO_DIARY_AGENT_INPUT_ID || process.env.AI_VIDEO_DIARY_AGENT_TURN_ID,
    userInstruction: process.env.AI_VIDEO_DIARY_AGENT_USER_INSTRUCTION,
    needsEditDirection: productExtension?.needsEditDirection,
  }) : null;
  const nativeTools=nativeRuntime?.tools ?? [];
  process.env.AI_VIDEO_DIARY_AGENT_NATIVE_TOOLS=nativeTools.map(tool=>tool.name).join(',');
  const settingsManager = creationSessionSettings(sdk, discoverEditTools);
  let currentTaskContext = taskContext;
  const taskId = process.env.AI_VIDEO_DIARY_AGENT_TASK_ID;
  const homePlanning = taskId === "" && process.env.AI_VIDEO_DIARY_AGENT_STAGE === "";
  const modelContextExtension = agent => agent.on('context', event => {
    const scoped = currentTaskContext ? withCurrentTaskContext(event.messages, currentTaskContext)
      : taskId ? withUniqueTaskReads(event.messages, taskId) : event.messages;
    const messages = taskId || (homePlanning && !currentTaskContext)
      ? withUniqueMaterialEvidence(scoped) : scoped;
    if (previewOnly) {
      const last = messages.findLastIndex(message => message.role === "user");
      return {messages: messages.map((message, index) => {
        if (index !== last) return message;
        const content = typeof message.content === "string" ? [{type:"text", text:message.content}] : message.content;
        return {...message, content:[...content, {type:"text", text:"本次仅预览。即使正文要求直接修改，也只可查询或生成未采用的候选。记录意图时只能选择 query、clarification 或 candidate。"}]};
      })};
    }
    if (messages !== event.messages) return {messages};
  });
  const taskDiscoveryGuidance = discoverTaskTools
    ? "Codemode 按本轮授权列出工具。先找名称，只返回名称列表："
      + "return (await searchTools('要完成的动作', {limit: 6})).map(({name}) => name)。"
      + "选定名称后，一次只用 return await api('工具名') 读取一个签名及其约束。"
      + "单个编辑签名过长时，调用 read_task_edit_capabilities 并指定 operation_type，读取当前操作所需的字段。"
      + "发现工具不授予额外权限。\n"
    : "";
  const compactCodemode = discoverTaskTools
    ? [productModule?.compactTaskCodemodePrompt
      ?? (await import(pathToFileURL(join(dirname(extensionPath), 'controlled_codemode.ts')).href)).compactTaskCodemodePrompt]
    : [];
  const cloudTask = Boolean(process.env.AI_VIDEO_DIARY_AGENT_TASK_ID)
    && (modelProvider === "deepseek" || modelProvider === "minimax");
  const cloudPrompt = cloudTask ? [agent => agent.on("before_agent_start", ({systemPromptOptions}) => {
    // Only the model-facing prompt uses virtual paths. The runtime and the
    // name-based skill reader still use the packaged resources.
    systemPromptOptions.cwd = "/task/work";
  })] : [];
  const {paths: skillPaths, manifests: skillManifests} = await discoverPackagedCreationSkills(join(resources, "skills"));
  const resourceLoader = new sdk.DefaultResourceLoader({
    cwd, agentDir: cwd, settingsManager,
    noExtensions: true, noSkills: true, noContextFiles: true,
    noPromptTemplates: true, noThemes: true,
    additionalSkillPaths: [...skillPaths.values()].sort(),
    skillsOverride: ({skills, diagnostics}) => ({
      // The tool is the only model-facing declaration. Keep paths out of the prompt.
      skills: skills.filter(skill => skillPaths.get(skill.name) === skill.filePath)
        .map(skill => ({...skill, disableModelInvocation: true})),
      diagnostics,
    }),
    additionalPromptTemplatePaths: [join(resources, "prompts")],
    extensionFactories: [...(productExtension ? [productExtension.extension] : []),
      ...compactCodemode, ...extensionFactories, ...cloudPrompt, modelContextExtension,
      ...(discovery ? [scopeTools] : [])],
    systemPrompt: `${systemPrompt}
${await readFile(join(resources,"prompts/action-selection.md"),"utf8")}
${await readFile(join(resources,"prompts/review-result.md"),"utf8")}
${taskDiscoveryGuidance}${nativeEnabled?'原生工具通过当前任务宿主执行。先读 open_task_working_context；文件API的 /task 是虚拟路径，Shell从work执行并使用相对路径（../inputs、../outputs），不把虚拟绝对路径当真实磁盘位置。可按真实错误改程序；产物先登记，再沿现有编辑入口预览和采用，不能把执行成功说成作品已采用。文字模型不直接接收原始图片/音视频；必要观察沿已授权局部分析取得。':''}`,
  });
  await resourceLoader.reload();
  const skills = resourceLoader.getSkills().skills;
  if (CORE_CREATION_METHODS.some(name => !skills.some(skill => skill.name === name))) {
    throw new Error("此安装缺少或无法读取核心制作方法，请更新安装后重试。");
  }
  const errors = resourceLoader.getExtensions().errors;
  if (errors.length) throw new Error(errors.map(error => error.error).join("\n"));
  const modelRuntime = await sdk.ModelRuntime.create({
    authPath: join(cwd, "auth.json"), modelsPath: join(cwd, "models.json"),
    allowModelNetwork: false,
  });
  const runtimeProvider = creationRuntimeProvider(modelProvider);
  if (runtimeProvider === "anthropic") {
    // Pi appends /v1/messages. Adapt only the SDK's transport model, inside
    // the host's instrumentation, so budget identity uses the saved URL.
    for (const method of ["streamSimple", "stream"]) {
      const stream = modelRuntime[method].bind(modelRuntime);
      modelRuntime[method] = (requestModel, context, options) => stream(piTransportModel(requestModel), context, options);
    }
  }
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
    model = await exactThinkingModel(modulePath, modelProvider, model, thinkingLevel);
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
  if (contextBeforeEntryId !== undefined && !previous) throw new Error("原对话历史已无法读取。");
  const sessionManager = previous
    ? sdk.SessionManager.open(previous, sessionDir, cwd)
    : sdk.SessionManager.create(cwd, sessionDir, { id: sessionId });
  if (contextBeforeEntryId !== undefined && (sessionManager.getLeafId() !== contextBeforeEntryId
      || !sessionManager.getBranch().some(entry => entry.type === "thinking_level_change"))) {
    throw new Error("对话内容已变化，请重新查看容量。");
  }
  let skillReferences = JSON.parse(process.env.AI_VIDEO_DIARY_AGENT_SELECTED_REFERENCES || "[]");
  let skillInputId = process.env.AI_VIDEO_DIARY_AGENT_INPUT_ID;
  const skillDescriptions = skills.map(({name, description}) =>
    `${name}：${description.replace(/\s+/gu, " ").slice(0, 160)}`);
  const skillReader = {
    name: "read_creation_skill", label: "读取创作方法",
    description: ["需要创作方法时，按下列名称读取对应资料。以下说明仅用于选择方法。", ...skillDescriptions].join("\n"),
    ...(discoverEditTools ? {exposure: "model-only"} : {}),
    parameters: { type: "object", properties: { name: { type: "string" } }, required: ["name"], additionalProperties: false },
    execute: (_id, { name }) => readPackagedCreationSkill({
      skills, manifests: skillManifests, references: skillReferences, inputId: skillInputId,
    }, name),
  };
  const result = await sdk.createAgentSession({
    cwd, agentDir: cwd, modelRuntime, model, settingsManager, sessionManager,
    // Start from Pi 1.10's fresh-session default even on resume. Pi clamps it
    // to the selected model. Never restore a previous turn's explicit level.
    thinkingLevel: thinkingLevel ?? "medium",
    resourceLoader, noTools: "builtin", tools: [...tools, ...(searchTools ? ["tool_search"] : []), skillReader.name,...nativeTools.map(tool=>tool.name)],
    customTools: [...customTools, skillReader,...nativeTools],
  });
  const initialTools = result.session.getActiveToolNames();
  function resetDiscovery() {
    if (!productExtension?.initialActiveToolNames) return;
    // Always rebuild from the original session so a later ordinary input
    // regains its own tools after a preview-only input.
    result.session.setActiveToolsByName(productExtension.initialActiveToolNames(initialTools));
  }
  resetDiscovery();
  if (nativeRuntime) result.session.subscribe(event=>{if (event.type==='turn_start') nativeRuntime.beginRound();});
  return { ...result, sessionManager, resourceLoader, version: PI_VERSION, rebindTools:async environment=>{
    // A newly consumed input has its own frozen scope and must read fresh facts.
    previewOnly = previewMode(environment);
    currentTaskContext = null;
    skillReferences = JSON.parse(environment.AI_VIDEO_DIARY_AGENT_SELECTED_REFERENCES || "[]");
    skillInputId = environment.AI_VIDEO_DIARY_AGENT_INPUT_ID;
    await productExtension?.rebind(environment);
    resetDiscovery();
    nativeRuntime?.rebind(environment);
  }};
}
