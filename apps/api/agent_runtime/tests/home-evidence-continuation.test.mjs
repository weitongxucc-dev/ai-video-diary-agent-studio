import test from "node:test";
import assert from "node:assert/strict";
import {mkdtemp, mkdir, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {spawn} from "node:child_process";
import {once} from "node:events";
import {pathToFileURL, fileURLToPath} from "node:url";
import {homeEvidenceContinuationDecision} from "../home-evidence-continuation.mjs";
import {outputReviewContinuationMessage} from "../output-review-continuation.mjs";

import {modulePath, streamModule} from "../../tests/installed-pi-sdk.mjs";
const hostPath = fileURLToPath(new URL("../host.mjs", import.meta.url));
const frozenOutput = {
  task_id:"task", timeline_version_id:"delivery", timeline_sequence:2,
  artifact_id:"mp4", sha256:"registered-digest", producer_job_id:"render",
};
const usage = {
  input: 1, output: 1, cacheRead: 0, cacheWrite: 0, totalTokens: 2,
  cost: {input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0},
};

async function runHost({message, initialCreate = false, referenceIntent = null, reviewIntent = null}) {
  const root = await mkdtemp(join(tmpdir(), "diary-home-evidence-"));
  const sdkRoot = join(root, "sdk");
  const dist = join(sdkRoot, "dist");
  await mkdir(dist, {recursive: true});
  await writeFile(join(sdkRoot, "package.json"), JSON.stringify({type: "module", version: "1.10.0"}));
  await writeFile(join(root, "models.json"), JSON.stringify({
    providers: {"ai-video-diary": {
      baseUrl: "http://127.0.0.1:9", api: "openai-completions", apiKey: "synthetic",
      models: [{id: "synthetic", contextWindow: 16384, maxTokens: 1024}],
    }},
  }));
  const extensionPath = join(root, "fixture-extension.mjs");
  if (reviewIntent) await writeFile(extensionPath, `
    const output = ${JSON.stringify(frozenOutput)};
    export function createDiaryExtension(_env, business) {
      return { rebind: async () => {}, extension(agent) {
        for (const name of ["observe_task_output", "apply_typed_edit"]) agent.registerTool({name, label: name,
          description: "fixture over real host business pipe",
          parameters:{type:"object",properties:{target:{type:"object",properties:{kind:{type:"string"}}}},additionalProperties:false},
          execute: async (id, parameters, signal) => {
            const receipt = await business(name, {task_id:output.task_id, payload:{...parameters,
              request_id:id, expected_timeline_version_id:output.timeline_version_id,
              expected_timeline_sequence:output.timeline_sequence}}, {callId:id, toolCallId:id, signal});
            return {content:[{type:"text",text:JSON.stringify(receipt)}],details:receipt};
          },
        });
      }};
    }
  `);
  await writeFile(join(dist, "index.js"), `
    export * from ${JSON.stringify(pathToFileURL(modulePath).href)};
    import {createAgentSession as open} from ${JSON.stringify(pathToFileURL(modulePath).href)};
    import {AssistantMessageEventStream} from ${JSON.stringify(streamModule)};

    const usage = ${JSON.stringify(usage)};
    const initialCreate = ${JSON.stringify(initialCreate)};
    const referenceIntent = ${JSON.stringify(referenceIntent)};
    const reviewIntent = ${JSON.stringify(reviewIntent)};
    const text = content => ({
      role: "assistant", content, api: "openai-completions",
      provider: "ai-video-diary", model: "synthetic",
      stopReason: content.some(item => item.type === "toolCall") ? "toolUse" : "stop",
      timestamp: Date.now(), usage,
    });

    export async function createAgentSession(options) {
      const calls = {model: 0, source: 0};
      const find = {
        name: "find_evidence_cuts", label: "检索原片选段证据",
        description: "synthetic evidence lookup",
        parameters: {type: "object", properties: {query: {type: "string"}}, required: ["query"], additionalProperties: false},
        execute: async () => ({
          content: [{type: "text", text: JSON.stringify({candidates: [{evidence_ref: "cut-camera-a"}, {evidence_ref: "cut-camera-b"}]})}],
          details: {candidates: [{evidence_ref: "cut-camera-a"}, {evidence_ref: "cut-camera-b"}]},
        }),
      };
      let create = {
        name: "create_evidence_source_task", label: "按证据选片建作品",
        description: "synthetic source task creation",
        parameters: {type: "object", properties: {}, additionalProperties: false},
        execute: async () => {
          calls.source += 1;
          return {
            content: [{type: "text", text: "source task created"}],
            details: {kind: "source_task_created", receipt: {request_id: "source-request-1", task_id: "task-1"}},
          };
        },
      };
      if (initialCreate === "adopted") {
        const {registerSourceTasks} = await import(${JSON.stringify(new URL("../../agent_tools/diary/source-tasks.ts", import.meta.url).href)});
        const {createToolCallScope} = await import(${JSON.stringify(new URL("../../agent_tools/diary/registration.ts", import.meta.url).href)});
        const readActionSource = () => ({turnId:process.env.AI_VIDEO_DIARY_AGENT_TURN_ID});
        const registry = createToolCallScope(readActionSource).bind({registerTool(tool) {
          if (tool.name === "create_source_task") create = tool;
        }});
        registerSourceTasks(registry, {readActionSource, request:async (path, init) => {
          if (path.endsWith("/input")) return null;
          if (!init) return {media_type:"video",duration_seconds:120,updated_at:"2026-12-20T12:00:00Z"};
          const payload = JSON.parse(init.body);
          return {status:"created",request_id:payload.request_id,delivery_intent:payload.delivery_intent,
            task_id:"task",timeline_version_id:"version",plan_id:"plan"};
        }});
      }
      const understand = {name:"record_input_understanding", label:"记录要求", description:"Synthetic input understanding",
        parameters:{type:"object",properties:{kind:{type:"string",enum:["candidate","query"]}},required:["kind"],additionalProperties:false},
        execute: async (_id, args) => ({content:[{type:"text",text:args.kind}],details:{understanding:args}})};
      const preview = {name:"preview_referenced_text_overlay", label:"预览图文", description:"Synthetic edit preview",
        parameters:{type:"object",properties:{},additionalProperties:false},
        execute: async () => ({content:[{type:"text",text:"preview"}],details:{kind:"edit_preview"}})};
      const fixtureTools = reviewIntent ? [] : [find, create, ...(referenceIntent ? [understand, preview] : [])];
      const current = await open({
        ...options,
        tools: [...(options.tools ?? []), ...fixtureTools.map(tool => tool.name)],
        customTools: [...(options.customTools ?? []), ...fixtureTools],
      });
      current.session.agent.streamFunction = (_model, context) => {
        const stream = new AssistantMessageEventStream();
        const originalUser = context.messages.find(item => item.role === "user");
        const consultation = JSON.stringify(originalUser?.content ?? "").includes("咨询");
        const index = calls.model++;
        if (reviewIntent) {
          const latestUser = context.messages.filter(item => item.role === "user").at(-1);
          const internal = JSON.stringify(latestUser?.content).includes("当前回合没有提交任何工具");
          const call = {type:"toolCall",id:"observation",name:"observe_task_output",arguments:{target:{kind:"final"}}};
          let content = [{type:"text",text:reviewIntent === "plain" ? "成片可播放。" : reviewIntent === "declined"
            ? "按原要求不会调用 observe_task_output。" : "还需要调用 observe_task_output。"}];
          if (reviewIntent === "accepted" && index === 0 || reviewIntent === "planned" && internal && index === 1) content = [call];
          if (reviewIntent === "bounded" && internal && index === 1) content = [
            {type:"toolCall",id:"off-scope-edit",name:"apply_typed_edit",arguments:{}},
            {...call,id:"non-final-target",arguments:{target:{kind:"media_job"}}},
          ];
          if (reviewIntent === "bounded" && index === 2) content = [call];
          if (reviewIntent === "bounded" && index === 3) content = [{...call,id:"second-observation"}];
          if (reviewIntent === "stop" && internal && index === 1) content = [call];
          if (reviewIntent === "new-input" && index === 2 && JSON.stringify(latestUser?.content).includes("采用新的编辑要求"))
            content = [{type:"toolCall",id:"new-input-edit",name:"apply_typed_edit",arguments:{}}];
          const answer = text(content);
          const finish = () => {
            stream.push({type:"done",reason:answer.stopReason,message:answer});
            stream.end(answer);
          };
          if (reviewIntent === "stop" && internal) setTimeout(finish, 50);
          else queueMicrotask(finish);
          return stream;
        }
        if (referenceIntent) {
          const content = [{type:"text",text:index === 0 && referenceIntent === "preview" ? "先核对原片。"
            : referenceIntent === "query" ? "手册只允许在室内使用。" : "原回复"}];
          if (index === 0 && referenceIntent === "candidate") {
            content.push({type:"toolCall",id:"understanding",name:understand.name,arguments:{kind:"candidate"}});
          }
          if (index === 0 && referenceIntent === "preview") {
            content.push({type:"toolCall",id:"preview",name:preview.name,arguments:{}});
          }
          const answer = text(content);
          queueMicrotask(() => {
            stream.push({type:"start",partial:{...answer,content:[]}});
            stream.push({type:"text_delta",contentIndex:0,delta:content[0].text,partial:{...answer,content:[content[0]]}});
            stream.push({type:"done",reason:answer.stopReason,message:answer});
            stream.end(answer);
          });
          return stream;
        }
        const hasCustom = index >= 2;
        if (hasCustom) {
          const userMessages = context.messages.filter(item => item.role === "user");
          if (userMessages.length !== 2) throw new Error("custom continuation must retain one original user message");
          if (!JSON.stringify(userMessages.at(-1).content).includes("这是本轮内部的一次有限动作核实")) {
            throw new Error("custom continuation must reach the provider as context");
          }
        }
        let content;
        if (initialCreate && !hasCustom && index === 1) {
          content = [{type: "toolCall", id: "source-initial", name: create.name, arguments: initialCreate === "adopted"
            ? {asset_id:"video",name:"演示",aspect_ratio:"16:9",preserve_audio:true,delivery_intent:"render_adopted"} : {}}];
        } else if (!hasCustom && index === 0) {
          content = [{type: "toolCall", id: "evidence-read", name: find.name, arguments: {query: "两个机位"}}];
        } else if (!initialCreate && hasCustom && !consultation && index === 2) {
          content = [{type: "toolCall", id: "source-continuation", name: create.name, arguments: {}}];
        } else {
          content = [{type: "text", text: consultation ? "这是咨询，我只保留候选，不创建作品。" : "我将按当前证据继续核实。"}];
        }
        const answer = text(content);
        queueMicrotask(() => {
          stream.push({type: "done", reason: answer.stopReason, message: answer});
          stream.end(answer);
        });
        return stream;
      };
      return current;
    }
  `);

  const child = spawn(process.execPath, [hostPath], {
    cwd: root,
    env: {...process.env, AI_VIDEO_DIARY_AGENT_TURN_ID: "turn-home-evidence"},
    stdio: ["pipe", "pipe", "pipe"],
  });
  const events = [];
  let pending = "";
  let stderr = "";
  let internalStarted = false;
  let newInputQueued = false;
  child.stderr.on("data", value => { stderr += value; });
  child.stdout.on("data", value => {
    pending += value;
    for (;;) {
      const end = pending.indexOf("\n");
      if (end < 0) break;
      const line = pending.slice(0, end);
      pending = pending.slice(end + 1);
      const event = JSON.parse(line);
      events.push(event);
      if (event.type === "message_start" && event.message?.customType === "final_output_review_continuation") {
        internalStarted = true;
        if (reviewIntent === "stop") child.stdin.write('{"type":"diary_abort"}\n');
      }
      if (event.type === "diary_business_call") {
        child.stdin.write(JSON.stringify({type:"diary_business_result",call_id:event.call_id,ok:true,
          value:{job_id:"check-original-output",result_kind:"observation",status:"queued"}}) + "\n");
      }
      if (event.type === "diary_input_checkpoint") {
        let result = null;
        if (reviewIntent === "new-input" && internalStarted) {
          if (event.phase === "next" && !newInputQueued) {
            newInputQueued = true;
            result = {input_id:"replacement",message:"采用新的编辑要求",mode:"steer"};
          } else if (event.phase === "consume" && event.input_id === "replacement") {
            result = {environment:{AI_VIDEO_DIARY_AGENT_INPUT_ID:"replacement"},frozen_context:{target_snapshot:{}}};
          }
        }
        child.stdin.write(JSON.stringify({
          type: "diary_input_response", checkpoint_id: event.checkpoint_id, result,
        }) + "\n");
      }
    }
  });
  child.stdin.write(JSON.stringify({
    modulePath: join(dist, "index.js"), cwd: root, sessionDir: join(root, "sessions"),
    sessionId: "11111111-1111-4111-8111-111111111111", modelId: "synthetic",
    systemPrompt: "synthetic home evidence continuation",
    tools: reviewIntent ? ["observe_task_output", "apply_typed_edit"] : ["find_evidence_cuts",
      initialCreate === "adopted" ? "create_source_task" : "create_evidence_source_task"],
    ...(reviewIntent ? {extensionPath} : {}),
    message, inputEnabled: true, controlEnabled: true, businessEnabled: Boolean(reviewIntent),
    continuationPolicy: {kind: reviewIntent ? "final_output_review" : "home_evidence_source_task", maxTurns: 1,
      ...(reviewIntent ? {output:frozenOutput} : {})},
    referencedShot: Boolean(referenceIntent),
  }) + "\n");
  const [code] = await once(child, "exit");
  await rm(root, {recursive: true, force: true});
  assert.equal(code, 0, stderr);
  return {
    events, stderr,
    result: events.find(event => event.type === "creation_session_result"),
  };
}

const streamedText = event => event.type === "message_update" ? event.assistantMessageEvent?.delta : undefined;

test("an ordinary reference answer streams in the original model call without asking for intent again", async () => {
  const {events, result} = await runHost({message: "这本手册讲什么？", referenceIntent: "query"});
  assert.equal(result.answer, "手册只允许在室内使用。");
  assert.deepEqual(events.map(streamedText).filter(Boolean), [result.answer]);
  assert.equal(result.tool_results.length, 0);
  assert.equal(events.filter(event => event.type === "agent_start").length, 1);
});

test("original candidate intent is retained without exposing the internal tool in conversation activity", async () => {
  const {events, result} = await runHost({message: "请先给我一个候选", referenceIntent: "candidate"});
  assert.equal(result.answer, "原回复");
  assert.deepEqual(result.tool_results.map(event => event.result.details.understanding.kind), ["candidate"]);
  assert.equal(events.some(event => event.toolName === "record_input_understanding"), false);
  assert.equal(events.filter(event => event.type === "agent_start").length, 1);
});

test("the referenced candidate's narration streams before the preview tool row", async () => {
  const {events, result} = await runHost({message: "用手册做一个文字候选", referenceIntent: "preview"});
  const text = events.findIndex(event => streamedText(event) === "先核对原片。");
  const tool = events.findIndex(event => event.type === "tool_execution_start" && event.toolName === "preview_referenced_text_overlay");
  assert.ok(text >= 0 && tool > text);
  assert.equal(result.tool_results.at(-1).result.details.kind, "edit_preview");
});

test("home evidence continuation uses one custom turn and preserves the original user message", async () => {
  const {events, result} = await runHost({message: "请从两个机位自主选片创建活动回顾"});
  assert.equal(result.status, "settled");
  assert.equal(result.tool_results.filter(event => event.toolName === "create_evidence_source_task").length, 1);
  assert.equal(events.filter(event => event.type === "message_start"
    && event.message?.role === "user").length, 1);
  assert.equal(events.filter(event => event.type === "message_start"
    && event.message?.role === "custom"
    && event.message?.customType === "home_evidence_continuation").length, 1);
});

test("home evidence continuation lets a consultation finish without a source write", async () => {
  const {result} = await runHost({message: "我想咨询两个机位怎么选，不要创建作品"});
  assert.equal(result.status, "settled");
  assert.equal(result.tool_results.filter(event => event.toolName === "create_evidence_source_task").length, 0);
});

test("an existing source creation receipt prevents a duplicate continuation", async () => {
  const {events, result} = await runHost({
    message: "请从两个机位自主选片创建活动回顾", initialCreate: true,
  });
  assert.equal(result.status, "settled");
  assert.equal(result.tool_results.filter(event => event.toolName === "create_evidence_source_task").length, 1);
  assert.equal(events.filter(event => event.type === "message_start"
    && event.message?.role === "custom"
    && event.message?.customType === "home_evidence_continuation").length, 0);
});

test("a saved source with direct delivery settles in Pi without a model recap", async () => {
  const {events, result} = await runHost({message:"采用原片直接出片", initialCreate:"adopted"});
  assert.equal(result.status, "settled");
  assert.equal(result.answer, "");
  assert.equal(result.tool_results.at(-1).result.terminate, true);
  assert.equal(result.tool_results.at(-1).result.details.invocation_input_id, result.input_id);
  assert.equal(events.filter(event => event.type === "message_end" && event.message?.role === "assistant").length, 2);
});

test("continuation guard requires verified evidence and rejects unknown writes", () => {
  const base = {
    policy: {kind: "home_evidence_source_task", maxTurns: 1},
    inputEnabled: true, abortRequested: false, consumedInputId: null,
    inputFailure: null,
  };
  assert.equal(homeEvidenceContinuationDecision({
    ...base,
    toolResults: [{toolName: "find_evidence_cuts", isError: false,
      result: {details: {candidates: [{evidence_ref: "cut-a"}]}}}],
  }).run, true);
  assert.equal(homeEvidenceContinuationDecision({
    ...base,
    toolResults: [{toolName: "find_evidence_cuts", isError: false,
      result: {details: {candidates: [{evidence_ref: "cut-a"}]}}},
      {toolName: "create_evidence_source_task", isError: true,
        result: {details: {failure: {submission_effect: "unknown"}}}}],
  }).run, false);
  assert.equal(homeEvidenceContinuationDecision({
    ...base,
    toolResults: [{toolName: "find_evidence_cuts", isError: false,
      result: {details: {candidates: [{evidence_ref: "cut-a"}]}}},
      {toolName: "read_source_task", isError: false,
        result: {details: {kind: "source_task_created", receipt: {task_id: "task-1"}}}}],
  }).run, false);
  assert.equal(homeEvidenceContinuationDecision({
    ...base,
    toolResults: [{
      toolName: "codemode", isError: false,
      result: {details: {business_receipts: [{
        tool_name: "find_evidence_cuts", is_error: false,
        result: {details: {candidates: [{evidence_ref: "cut-nested"}]}},
      }]}}},
    ],
  }).run, true);
});


test("output review gives the model one chance to execute its unsent observation", async () => {
  const {events, result} = await runHost({message:"请检查已交付成片", reviewIntent:"planned"});
  assert.equal(result.status, "settled");
  assert.equal(result.tool_results.filter(event => event.toolName === "observe_task_output").length, 1);
  const followUps = events.filter(event => event.type === "message_start"
    && event.message?.customType === "final_output_review_continuation");
  assert.equal(followUps.length, 1);
  assert.equal(followUps[0].message.display, false);
});

test("internal review denies edits, alternate targets and another observation before business dispatch", async () => {
  const {events, result} = await runHost({message:"请检查当前成片", reviewIntent:"bounded"});
  const requests = events.filter(event => event.type === "diary_business_call");
  assert.deepEqual(requests.map(x => [x.operation,x.call_id]), [["observe_task_output","observation"]]);
  assert.deepEqual(requests[0].arguments.frozen_output,
    {artifact_id:frozenOutput.artifact_id,sha256:frozenOutput.sha256,producer_job_id:frozenOutput.producer_job_id});
  const denied = result.tool_results.filter(event => event.result.details.failure?.error === "output_review_scope");
  assert.deepEqual(denied.map(x => x.toolCallId), ["off-scope-edit","non-final-target","second-observation"]);
  assert.ok(denied.every(x => x.result.details.failure.submission_effect === "not_submitted"));
});

test("ordinary replies and attempted observations do not re-enter output review", async () => {
  for (const reviewIntent of ["plain", "declined", "accepted"]) {
    const {events, result} = await runHost({message:"只导出，保持原成片，无需检查。", reviewIntent});
    assert.equal(result.tool_results.length, reviewIntent === "accepted" ? 1 : 0);
    assert.ok(!events.some(event => event.message?.customType === "final_output_review_continuation"));
  }
});

test("stopping the internal review prevents its business call", async () => {
  const {events} = await runHost({message:"请检查当前成片", reviewIntent:"stop"});
  assert.ok(events.some(event => event.type === "diary_abort_ack"));
  assert.ok(!events.some(event => event.type === "diary_business_call"));
});

test("a consumed user instruction restores ordinary tool routing", async () => {
  const {events, result} = await runHost({message:"请检查当前成片", reviewIntent:"new-input"});
  assert.equal(result.input_id, "replacement");
  assert.deepEqual(events.filter(event => event.type === "diary_business_call").map(x => x.operation), ["apply_typed_edit"]);
});

test("output review respects changed input, stop, failure and its single follow-up", () => {
  const context = {policy:{kind:"final_output_review",maxTurns:1,output:frozenOutput}, inputEnabled:true, settled:true,
    answer:"还需要调用 observe_task_output 进行采样。", toolResults:[]};
  assert.ok(outputReviewContinuationMessage(context));
  assert.ok(outputReviewContinuationMessage({...context, answer:"待执行检查：observe_task_output"}));
  assert.ok(outputReviewContinuationMessage({...context,
    answer:"已生成成片。  \n当前无实际观察回执，需调用 observe_task_output 进行采样质检。  \n等待实际结果。"}));
  for (const answer of ["按原要求不会调用 observe_task_output。", "工具文档提及 observe_task_output。",
    "“需要调用 observe_task_output。”", "需要调用 observe_task_output 吗？", "无需调用 observe_task_output。"])
    assert.equal(outputReviewContinuationMessage({...context,answer}), null);
  for (const blocked of [{abortRequested:true}, {inputFailure:new Error()}, {consumedInputId:"new"},
    {continuationAttempted:true}, {settled:false}, {toolResults:[{isError:true}]}]) {
    assert.equal(outputReviewContinuationMessage({...context,...blocked}), null);
  }
});
