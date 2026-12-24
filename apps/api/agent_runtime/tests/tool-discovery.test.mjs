import assert from "node:assert/strict";
import test from "node:test";
import {mkdtemp, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {pathToFileURL} from "node:url";
import {createDiaryExtension, compactTaskCodemodePrompt} from "../../agent_tools/diary_tools.ts";
import {creationInputExtension} from "../input-delivery.mjs";
import {modulePath} from "../../tests/installed-pi-sdk.mjs";

const sdk = await import(pathToFileURL(modulePath).href);
process.env.AI_VIDEO_DIARY_AGENT_PI_MODULE = pathToFileURL(modulePath).href;
globalThis.fetch = async () => { throw Error("External transport disabled in the discovery tests"); };
const materialTool = "update_selected_material_tags";
const unrelatedTool = "read_video_templates";
const hostTools = ["read_material_library_status", "search_material_library", "read_material_candidate_bundle",
  "read_material_governance", "read_selected_material", "suggest_selected_material_tags", materialTool];
const nonProduct = "fixture_skill";
const scope = {
  AI_VIDEO_DIARY_AGENT_BUSINESS_TOOLS: hostTools.join(","),
  AI_VIDEO_DIARY_AGENT_PI_MODULE: pathToFileURL(modulePath).href,
  AI_VIDEO_DIARY_AGENT_API_BASE: "http://127.0.0.1:9",
  AI_VIDEO_DIARY_AGENT_STAGE: "material",
  AI_VIDEO_DIARY_AGENT_TURN_ID: "synthetic-turn",
  AI_VIDEO_DIARY_AGENT_MATERIAL_SELECTION: JSON.stringify({scope: "segment", assetId: "chosen", segmentId: "segment"}),
};
const verifiedAppend = {
  AI_VIDEO_DIARY_AGENT_INPUT_ID: "synthetic-append",
  AI_VIDEO_DIARY_AGENT_INPUT_TURN_ID: "synthetic-turn",
  AI_VIDEO_DIARY_AGENT_USER_INSTRUCTION: "改为查看当前素材库",
  AI_VIDEO_DIARY_AGENT_SELECTED_REFS: "[]",
  AI_VIDEO_DIARY_AGENT_SELECTED_REFERENCES: "[]",
  AI_VIDEO_DIARY_AGENT_MATERIAL_SELECTION: "",
  AI_VIDEO_DIARY_AGENT_TASK_READ_READY: "",
  AI_VIDEO_DIARY_AGENT_EDIT_CAPABILITIES: "",
  AI_VIDEO_DIARY_AGENT_MEDIA_SCRIPT_CAPABILITIES: "",
  AI_VIDEO_DIARY_AGENT_SCRIPT_TOOL_CAPABILITIES: "",
};
const makeProduct = (names = hostTools, businessCall) => createDiaryExtension(scope, businessCall, new Set(names), {
  mode: "tool_search", createToolSearchExtension: sdk.createToolSearchExtension,
});

function toolRegistry() {
  const definitions = new Map();
  let active = [];
  return {
    definitions,
    registerTool: tool => definitions.set(tool.name, tool),
    on() {},
    getAllTools: () => [...definitions.values()],
    getActiveTools: () => active,
    setActiveTools: names => { active = names; },
  };
}

const pickedNames = outcome => outcome.details.loaded;
const freshQuery = (query, limit = 1) => ({query, limit});

test("native search, direct dispatch and request declarations share the admitted input scope", async () => {
  let businessCalls = 0;
  const product = makeProduct(hostTools, async () => { businessCalls++; throw Error("unexpected synthetic business call"); });
  const registry = toolRegistry();
  await product.extension(registry);
  registry.setActiveTools(product.initialActiveToolNames([...hostTools, nonProduct]));
  assert.ok(registry.getActiveTools().includes(nonProduct));
  assert.ok(registry.getActiveTools().includes("tool_search"));
  assert.ok(!registry.getActiveTools().includes(materialTool));
  assert.equal(registry.definitions.has(unrelatedTool), false);
  const search = registry.definitions.get("tool_search");
  assert.deepEqual(pickedNames(await search.execute("find", freshQuery(materialTool))), [materialTool]);
  assert.ok(registry.getActiveTools().includes(materialTool));
  const before = [
    {role: "system", content: "keep system", toolsAdded: [{name: nonProduct}, {name: "search_material_library"}]},
    {role: "system", content: "keep change", toolsAdded: [{name: materialTool}],
      toolsRemoved: [{name: "search_material_library"}, {name: materialTool}]},
    {role: "toolResult", toolName: materialTool, content: [{type: "text", text: "keep earlier receipt"}]},
  ];
  assert.deepEqual(product.projectToolDeclarations(before), before);
  await product.rebind({...scope, ...verifiedAppend});
  registry.setActiveTools(product.initialActiveToolNames(registry.getActiveTools()));
  const [system, changed, receipt] = product.projectToolDeclarations(before);
  assert.equal(system, before[0]);
  assert.deepEqual(changed, {role: "system", content: "keep change", toolsRemoved: [{name: "search_material_library"}]});
  assert.equal(receipt, before[2]);
  assert.ok(registry.getActiveTools().includes("read_selected_material"));
  await assert.rejects(async () => registry.definitions.get("read_selected_material").execute("unbound", {}), /当前已消费输入/);
  const stillApplicable = "read_material_candidate_bundle";
  assert.deepEqual(pickedNames(await search.execute("new-input-search", freshQuery(stillApplicable))), [stillApplicable]);
  assert.ok(registry.getActiveTools().includes(stillApplicable));
  assert.ok(!pickedNames(await search.execute("recheck", freshQuery(materialTool, 50))).includes(materialTool));
  assert.ok(!pickedNames(await search.execute("unrelated", freshQuery(unrelatedTool, 50))).includes(unrelatedTool));
  await assert.rejects(async () => registry.definitions.get(materialTool).execute("blocked", {action: "add", tags: ["fixture"]}), /当前已消费输入/);
  assert.equal(businessCalls, 0);
});

test("narrow product tools and non-product tools remain active without adding discovery", async () => {
  const product = makeProduct(["read_material_library_status"]);
  const registry = toolRegistry();
  await product.extension(registry);
  assert.deepEqual(product.initialActiveToolNames([nonProduct, "read_material_library_status"]), [nonProduct, "read_material_library_status"]);
  assert.equal(registry.definitions.has("tool_search"), false);
});

function streamResponse(api, call) {
  const headers = {"content-type": "text/event-stream"};
  if (api === "openai-completions") {
    const chunk = (delta, finish_reason = null) => ({
      id: "synthetic-reply", object: "chat.completion.chunk", created: 1, model: "synthetic-discovery",
      choices: [{index: 0, delta, finish_reason}],
    });
    const delta = call ? {tool_calls: [{index: 0, id: call.id, type: "function",
      function: {name: call.name, arguments: JSON.stringify(call.arguments)}}]} : {content: "已核对。"};
    const events = [chunk({role: "assistant", ...delta}), chunk({}, call ? "tool_calls" : "stop")];
    return new Response(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join("") + "data: [DONE]\n\n", {headers});
  }
  const events = [
    {type: "message_start", message: {id: "msg_fixture", type: "message", role: "assistant",
      model: "synthetic-discovery", content: [], stop_reason: null, stop_sequence: null,
      usage: {input_tokens: 1, output_tokens: 0}}},
    {type: "content_block_start", index: 0, content_block: call ? {type: "tool_use", id: call.id, name: call.name, input: {}}
      : {type: "text", text: ""}},
    {type: "content_block_delta", index: 0, delta: call ? {type: "input_json_delta", partial_json: JSON.stringify(call.arguments)}
      : {type: "text_delta", text: "已核对。"}},
    {type: "content_block_stop", index: 0},
    {type: "message_delta", delta: {stop_reason: call ? "tool_use" : "end_turn", stop_sequence: null}, usage: {output_tokens: 1}},
    {type: "message_stop"},
  ];
  return new Response(events.map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join(""), {headers});
}

async function openFixture(t, {api, env, names, messages, mode, withAppend, appendEnvironment = verifiedAppend,
  rejectAppend, businessCall, saved}) {
  const cwd = saved?.cwd ?? await mkdtemp(join(tmpdir(), "diary-discovery-"));
  if (!saved) t.after(() => rm(cwd, {recursive: true, force: true}));
  const provider = api === "anthropic-messages" ? "anthropic" : "ai-video-diary";
  const modelId = "synthetic-discovery";
  const modelsPath = join(cwd, "models.json");
  if (!saved) await writeFile(modelsPath, JSON.stringify({providers: {[provider]: {
    api, baseUrl: "http://127.0.0.1:9", apiKey: "synthetic", models: [{id: modelId, contextWindow: 32000, maxTokens: 1000}],
  }}}));
  const runtime = await sdk.ModelRuntime.create({modelsPath, authPath: join(cwd, "auth.json"), allowModelNetwork: false});
  const stream = runtime.streamSimple.bind(runtime);
  const requests = [];
  runtime.streamSimple = (model, context, options) => stream(model, context, {...options, fetch: async (input, init) => {
    requests.push(await new Request(input, init).json());
    assert.ok(requests.length <= messages.length, "unexpected synthetic model call");
    return streamResponse(api, messages[requests.length - 1]);
  }});
  const product = createDiaryExtension(env, businessCall, mode ? new Set(names) : undefined,
    mode && {mode, createToolSearchExtension: sdk.createToolSearchExtension});
  let session;
  const extensionFactories = [product.extension];
  if (withAppend) {
    let queued = false;
    extensionFactories.push(creationInputExtension({
      ask(phase) {
        if (phase === "next" && !queued && requests.length === 2) {
          queued = true;
          return {input_id: "synthetic-append", message: "改为查看素材库", mode: "steer"};
        }
        if (phase === "consume" && !rejectAppend) {
          return {environment: appendEnvironment, frozen_context: {
            kind: env.AI_VIDEO_DIARY_AGENT_TASK_ID ? "task" : "material",
            target_snapshot: {selected_references: JSON.parse(appendEnvironment.AI_VIDEO_DIARY_AGENT_SELECTED_REFERENCES)},
          }};
        }
        return null;
      }, getSession: () => session, async rebind(environment) {
        await product.rebind({...env, ...environment});
        session.setActiveToolsByName(product.initialActiveToolNames(session.getActiveToolNames()));
      },
    }));
  }
  if (mode === "codemode") extensionFactories.push(compactTaskCodemodePrompt);
  if (mode) extensionFactories.push(agent => agent.on("context_with_system", event => ({
    messages: product.projectToolDeclarations(event.messages),
  })));
  const settingsManager = sdk.SettingsManager.inMemory({
    ...(mode === "codemode" ? {codemode: {mode: "only", inlineBudget: 0}} : {}),
    retry: {enabled: false, provider: {maxRetries: 0}}, steeringMode: "one-at-a-time",
  });
  const resourceLoader = new sdk.DefaultResourceLoader({cwd, agentDir: cwd, settingsManager, extensionFactories,
    noExtensions: true, noSkills: true, noContextFiles: true, noPromptTemplates: true, noThemes: true,
    systemPrompt: `fixture object facts${mode ? "" : `\n${JSON.stringify({tool_names: names})}`}`,
  });
  await resourceLoader.reload();
  assert.deepEqual(resourceLoader.getExtensions().errors, []);
  const sessionDir = join(cwd, "sessions");
  const sessionManager = saved ? sdk.SessionManager.open(saved.path, sessionDir, cwd) : sdk.SessionManager.create(cwd, sessionDir);
  ({session} = await sdk.createAgentSession({cwd, agentDir: cwd, modelRuntime: runtime, model: runtime.getModel(provider, modelId),
    settingsManager, sessionManager, resourceLoader, noTools: "builtin",
    tools: [...names, nonProduct, ...(mode === "tool_search" ? ["tool_search"] : [])],
    customTools: [{name: nonProduct, label: nonProduct, description: "Unrelated synthetic skill",
      parameters: {type: "object", properties: {}, additionalProperties: false},
      execute: async () => ({content: [{type: "text", text: "synthetic receipt survives"}]}),
    }],
  }));
  if (mode) session.setActiveToolsByName(product.initialActiveToolNames(session.getActiveToolNames()));
  t.after(() => session.dispose());
  return {session, requests, persisted: () => ({cwd, path: sessionManager.getSessionFile()})};
}

const wireNames = body => (body.tools ?? []).map(tool => tool.function?.name ?? tool.name);
const wirePrompt = body => body.system?.map(block => block.text).join("\n") ??
  body.messages.filter(message => message.role === "system").map(message => message.content).join("\n");
const searchCall = name => ({name: "tool_search", id: `toolu_find_${name}`, arguments: freshQuery(name)});
const fixtureCall = {name: nonProduct, id: "toolu_receipt", arguments: {}};
const writeCall = {name: materialTool, id: "toolu_write", arguments: {action: "add", tags: ["synthetic saved tag"]}};

function syntheticMaterialWrite(t) {
  const version = "2026-12-23T12:00:00Z";
  const nextVersion = "2026-12-23T12:00:01Z";
  const asset = {id: "chosen", updated_at: version, segments: [
    {id: "segment", asset_id: "chosen", updated_at: version, user_tags: [], system_tags: [], start_seconds: 1,
      end_seconds: 2, description: "当前素材片段", transcript: ""},
  ]};
  const operations = [];
  t.mock.method(globalThis, "fetch", async (input, init) => {
    const path = new URL(input).pathname;
    operations.push([init?.method ?? "GET", path]);
    if (init?.method === "PUT") {
      assert.equal(path, "/api/production/materials/chosen/segments/segment");
      const payload = JSON.parse(init.body);
      assert.equal(payload.expected_asset_updated_at, version);
      assert.equal(payload.expected_segment_updated_at, version);
      asset.updated_at = nextVersion;
      Object.assign(asset.segments[0], {updated_at: nextVersion, user_tags: payload.user_tags});
    } else assert.equal(path, "/api/production/materials/chosen");
    return Response.json(asset);
  });
  return operations;
}

for (const api of ["openai-completions", "anthropic-messages"]) {
  test(`${api} serializes discovery, scoped append and resumed sessions`, async t => {
    const baseline = await openFixture(t, {api, env: scope, names: hostTools, messages: [null]});
    await baseline.session.prompt("比较本轮能力");
    assert.ok(wireNames(baseline.requests[0]).includes(materialTool));
    const operations = syntheticMaterialWrite(t);
    const candidate = await openFixture(t, {api, env: scope, names: hostTools, mode: "tool_search", withAppend: true,
      messages: [searchCall(materialTool), writeCall, searchCall("read_material_candidate_bundle"), null]});
    await candidate.session.prompt("先查看如何处理选中片段的标签");
    assert.equal(candidate.requests.length, 4);
    const [first, loaded, append, following] = candidate.requests;
    const firstNames = wireNames(first);
    assert.equal(new Set(firstNames).size, firstNames.length);
    assert.ok(firstNames.includes("tool_search") && firstNames.includes(nonProduct));
    assert.ok(!firstNames.includes(materialTool));
    assert.ok(wireNames(loaded).includes(materialTool));
    assert.ok(wireNames(append).includes(nonProduct));
    assert.ok(!wireNames(append).includes(materialTool));
    assert.ok(!wireNames(append).includes("read_selected_material"));
    assert.ok(!wireNames(following).includes(materialTool));
    assert.ok(wireNames(following).includes("read_material_candidate_bundle"));
    assert.match(JSON.stringify(append.messages), /synthetic saved tag/);
    assert.match(JSON.stringify(following.messages), /synthetic saved tag/);
    const receipt = candidate.session.messages.find(message => message.role === "toolResult" && message.toolName === materialTool);
    assert.deepEqual(receipt?.details?.user_tags, ["synthetic saved tag"]);
    assert.equal(receipt?.details?.changed, true);
    assert.doesNotMatch(wirePrompt(first), /"tool_names"|update_selected_material_tags/);
    assert.ok(Buffer.byteLength(JSON.stringify(first.tools)) < Buffer.byteLength(JSON.stringify(baseline.requests[0].tools)));
    const persisted = candidate.persisted();
    candidate.session.dispose();
    const resumed = await openFixture(t, {api, env: {...scope, ...verifiedAppend}, names: hostTools,
      mode: "tool_search", messages: [null], saved: persisted});
    await resumed.session.prompt("继续检查当前范围");
    assert.ok(wireNames(resumed.requests[0]).includes(nonProduct));
    assert.ok(!wireNames(resumed.requests[0]).includes(materialTool));
    assert.match(JSON.stringify(resumed.requests[0].messages), /synthetic saved tag/);
    assert.deepEqual(operations.map(([method]) => method), ["GET", "PUT", "GET"]);
    t.diagnostic(`${wireNames(baseline.requests[0]).length} → ${firstNames.length} declarations; ${Buffer.byteLength(JSON.stringify(baseline.requests[0].tools))} → ${Buffer.byteLength(JSON.stringify(first.tools))} tool bytes`);
  });
}

for (const api of ["openai-completions", "anthropic-messages"]) {
  for (const target of ["material", "reference"]) {
    test(`${api} declares and executes the newly bound ${target} read in the same request`, async t => {
      const material = target === "material";
      const toolName = material ? "read_selected_material" : "read_selected_reference";
      const names = material ? ["read_material_library_status", toolName, materialTool] : ["read_current_task", toolName, "codemode"];
      const env = {...scope, AI_VIDEO_DIARY_AGENT_BUSINESS_TOOLS: names.join(","), AI_VIDEO_DIARY_AGENT_MATERIAL_SELECTION: ""};
      const appendEnvironment = {...verifiedAppend};
      const mode = !material && api === "openai-completions" ? "codemode" : "tool_search";
      const operations = material ? syntheticMaterialWrite(t) : [];
      if (material) {
        appendEnvironment.AI_VIDEO_DIARY_AGENT_MATERIAL_SELECTION = scope.AI_VIDEO_DIARY_AGENT_MATERIAL_SELECTION;
      } else {
        Object.assign(env, {AI_VIDEO_DIARY_AGENT_TASK_ID: "synthetic-task", AI_VIDEO_DIARY_AGENT_STAGE: "montage"});
        appendEnvironment.AI_VIDEO_DIARY_AGENT_SELECTED_REFERENCES = '[{"kind":"skill","skill_name":"source-speech"}]';
      }
      const firstCall = mode === "codemode" ? {id: "toolu_search_unbound", name: "codemode", arguments: {
        code: 'return (await searchTools("read_selected_reference", {limit: 10})).map(({name}) => name);',
      }} : fixtureCall;
      const read = {id: "toolu_read_current", name: toolName, arguments: material ? {} : {reference_index: 1}};
      const candidate = await openFixture(t, {api, env, names, withAppend: true, mode, appendEnvironment,
        messages: [firstCall, {...fixtureCall, id: "toolu_second"}, read, null]});
      await candidate.session.prompt("等待下一条已核验输入");
      const [first, beforeAppend, append, afterRead] = candidate.requests;
      assert.equal(candidate.requests.length, 4);
      assert.ok(!wireNames(first).includes(toolName));
      assert.ok(!wireNames(beforeAppend).includes(toolName));
      assert.equal(wireNames(append).filter(name => name === toolName).length, 1);
      assert.equal(wireNames(afterRead).filter(name => name === toolName).length, 1);
      // Pi's Codemode-only loadout hides the unrelated direct declaration in every request.
      assert.equal(wireNames(first).includes(nonProduct), mode !== "codemode");
      assert.equal(wireNames(append).includes(nonProduct), mode !== "codemode");
      assert.ok(!wireNames(append).includes(materialTool));
      assert.match(JSON.stringify(append.messages), /synthetic receipt survives/);
      const result = candidate.session.messages.find(message => message.role === "toolResult" && message.toolName === toolName);
      assert.equal(result?.isError, false);
      if (material) {
        assert.equal(result.details.segment_ref, "segment:segment");
        assert.deepEqual(operations, [["GET", "/api/production/materials/chosen"]]);
        assert.ok(!wireNames(first).includes("tool_search"));
        assert.ok(wireNames(append).includes("tool_search"));
      } else {
        assert.equal(result.details.reference.skill_name, "source-speech");
        if (mode === "codemode") {
          const search = candidate.session.messages.find(message => message.role === "toolResult" && message.toolName === "codemode");
          assert.equal(search?.isError, false);
          assert.doesNotMatch(JSON.stringify(search.content), /read_selected_reference/);
        }
      }
    });
  }
}

for (const api of ["openai-completions", "anthropic-messages"]) {
  test(`${api} reads a newly bound workspace reference without adding material permissions`, async t => {
    const operations = syntheticMaterialWrite(t);
    const toolName = "read_selected_reference";
    const names = ["read_material_library_status", "search_material_library", toolName];
    const env = {...scope, AI_VIDEO_DIARY_AGENT_STAGE: "", AI_VIDEO_DIARY_AGENT_MATERIAL_SELECTION: "",
      AI_VIDEO_DIARY_AGENT_BUSINESS_TOOLS: names.join(",")};
    const appendEnvironment = {...verifiedAppend,
      AI_VIDEO_DIARY_AGENT_MATERIAL_SELECTION: scope.AI_VIDEO_DIARY_AGENT_MATERIAL_SELECTION,
      AI_VIDEO_DIARY_AGENT_SELECTED_REFERENCES: JSON.stringify([{kind: "material",
        selection: {scope: "segment", asset_id: "chosen", segment_id: "segment"}}]),
    };
    const read = {id: "toolu_read_reference", name: toolName, arguments: {reference_index: 1}};
    const candidate = await openFixture(t, {api, env, names, mode: "tool_search", withAppend: true, appendEnvironment,
      messages: [fixtureCall, {...fixtureCall, id: "toolu_second"}, read, null]});
    await candidate.session.prompt("查看附上的素材片段");
    assert.equal(candidate.requests.length, 4);
    assert.ok(!wireNames(candidate.requests[0]).includes(toolName));
    const namesAfterAppend = wireNames(candidate.requests[2]);
    assert.equal(namesAfterAppend.filter(name => name === toolName).length, 1);
    for (const name of ["read_selected_material", "suggest_selected_material_tags", materialTool]) {
      assert.ok(!namesAfterAppend.includes(name));
    }
    const receipt = candidate.session.messages.find(message => message.role === "toolResult" && message.toolName === toolName);
    assert.equal(receipt?.isError, false);
    assert.equal(receipt.details.segment_ref, "segment:segment");
    assert.deepEqual(operations, [["GET", "/api/production/materials/chosen"]]);
  });
}

test("task Codemode finds cross-stage tools and omits the old selection from its search index", async t => {
  const names = [...hostTools, "codemode", "read_current_task", "read_selected_reference", "generate_creation_task_topics", "read_script_sections"];
  const operations = [];
  const env = {...scope, AI_VIDEO_DIARY_AGENT_TASK_ID: "synthetic-task", AI_VIDEO_DIARY_AGENT_STAGE: "montage",
    AI_VIDEO_DIARY_AGENT_SELECTED_REFS: '["clip:synthetic-clip"]',
    AI_VIDEO_DIARY_AGENT_SELECTED_REFERENCES: '[{"kind":"skill","skill_name":"source-speech"}]',
    AI_VIDEO_DIARY_AGENT_BUSINESS_TOOLS: names.join(","),
  };
  const search = 'const found = (await searchTools("generate_creation_task_topics update_selected_material_tags", {limit: 20})).map(({name}) => name);';
  const scriptCall = (id, code) => ({name: "codemode", id, arguments: {code}});
  const fixture = await openFixture(t, {api: "openai-completions", env, names, mode: "codemode", withAppend: true,
    messages: [scriptCall("before", `${search}\nreturn found;`), fixtureCall,
      scriptCall("after", `${search}\nreturn {found, page: await tools.read_script_sections({script_id: "synthetic-script"})};`), null],
    async businessCall(operation, args) {
      operations.push([operation, args]);
      return {ok: true, value: {task_id: "synthetic-task", script_id: "synthetic-script", sections: []}};
    },
  });
  await fixture.session.prompt("比较跨阶段能力和本轮素材标签范围");
  assert.equal(fixture.requests.length, 4);
  const first = fixture.requests[0];
  assert.ok(wireNames(first).includes("codemode") && wireNames(first).includes("read_selected_reference"));
  assert.ok(!wireNames(first).includes("generate_creation_task_topics"));
  assert.doesNotMatch(wirePrompt(first), /update_selected_material_tags|Tools scripts can call:/);
  const toolResults = fixture.session.messages.filter(message => message.role === "toolResult" && message.toolName === "codemode");
  assert.equal(toolResults.length, 2);
  assert.match(JSON.stringify(toolResults[0].content), /generate_creation_task_topics/);
  assert.match(JSON.stringify(toolResults[0].content), /update_selected_material_tags/);
  assert.match(JSON.stringify(toolResults[1].content), /generate_creation_task_topics/);
  assert.doesNotMatch(JSON.stringify(toolResults[1].content), /update_selected_material_tags/);
  assert.ok(!wireNames(fixture.requests[2]).includes("read_selected_reference"));
  assert.deepEqual(operations, [["read_script_sections", {
    task_id: "synthetic-task", script_id: "synthetic-script", after_ordinal: 0,
  }]]);
  assert.equal(toolResults[1].details.business_receipts[0].result.kind, "script_sections");
});

test("refused appended input sends zero further requests after search and a completed tool receipt", async t => {
  const fixture = await openFixture(t, {api: "openai-completions", env: scope, names: hostTools,
    mode: "tool_search", withAppend: true, rejectAppend: true,
    messages: [searchCall(materialTool), fixtureCall],
  });
  await fixture.session.prompt("比较所选素材的标签工具");
  assert.equal(fixture.requests.length, 2);
  assert.ok(fixture.session.messages.some(message => message.role === "toolResult" && message.toolName === nonProduct));
});
