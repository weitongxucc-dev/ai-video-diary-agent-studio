import test from "node:test";
import assert from "node:assert/strict";
import {mkdtemp, mkdir, rm, writeFile} from "node:fs/promises";
import {realpathSync} from "node:fs";
import {tmpdir} from "node:os";
import {dirname, join} from "node:path";
import {execFileSync, spawn} from "node:child_process";
import {once} from "node:events";
import {pathToFileURL, fileURLToPath} from "node:url";
import {homeEvidenceContinuationDecision} from "../home-evidence-continuation.mjs";

const piExecutable = execFileSync("which", ["pi"], {encoding: "utf8"}).trim();
const modulePath = join(dirname(dirname(realpathSync(piExecutable))), "index.js");
const streamModule = pathToFileURL(join(dirname(dirname(modulePath)),
  "node_modules/@earendil-works/pi-ai/dist/utils/event-stream.js")).href;
const hostPath = fileURLToPath(new URL("../host.mjs", import.meta.url));
const usage = {
  input: 1, output: 1, cacheRead: 0, cacheWrite: 0, totalTokens: 2,
  cost: {input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0},
};

async function runHost({message, initialCreate = false}) {
  const root = await mkdtemp(join(tmpdir(), "diary-home-evidence-"));
  const sdkRoot = join(root, "sdk");
  const dist = join(sdkRoot, "dist");
  await mkdir(dist, {recursive: true});
  await writeFile(join(sdkRoot, "package.json"), JSON.stringify({type: "module", version: "1.5.2"}));
  await writeFile(join(root, "models.json"), JSON.stringify({
    providers: {"ai-video-diary": {
      baseUrl: "http://127.0.0.1:9", api: "openai-completions", apiKey: "synthetic",
      models: [{id: "synthetic", contextWindow: 16384, maxTokens: 1024}],
    }},
  }));
  await writeFile(join(dist, "index.js"), `
    export * from ${JSON.stringify(pathToFileURL(modulePath).href)};
    import {createAgentSession as open} from ${JSON.stringify(pathToFileURL(modulePath).href)};
    import {AssistantMessageEventStream} from ${JSON.stringify(streamModule)};

    const usage = ${JSON.stringify(usage)};
    const initialCreate = ${JSON.stringify(initialCreate)};
    const text = content => ({
      role: "assistant", content, api: "openai-completions",
      provider: "ai-video-diary", model: "synthetic",
      stopReason: content[0].type === "toolCall" ? "toolUse" : "stop",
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
      const create = {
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
      const current = await open({
        ...options,
        tools: [...(options.tools ?? []), find.name, create.name],
        customTools: [...(options.customTools ?? []), find, create],
      });
      current.session.agent.streamFunction = (_model, context) => {
        const stream = new AssistantMessageEventStream();
        const originalUser = context.messages.find(item => item.role === "user");
        const consultation = JSON.stringify(originalUser?.content ?? "").includes("咨询");
        const index = calls.model++;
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
          content = [{type: "toolCall", id: "source-initial", name: create.name, arguments: {}}];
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
      if (event.type === "diary_input_checkpoint") {
        child.stdin.write(JSON.stringify({
          type: "diary_input_response", checkpoint_id: event.checkpoint_id, result: null,
        }) + "\n");
      }
    }
  });
  child.stdin.write(JSON.stringify({
    modulePath: join(dist, "index.js"), cwd: root, sessionDir: join(root, "sessions"),
    sessionId: "11111111-1111-4111-8111-111111111111", modelId: "synthetic",
    systemPrompt: "synthetic home evidence continuation",
    tools: ["find_evidence_cuts", "create_evidence_source_task"],
    message, inputEnabled: true, controlEnabled: true, businessEnabled: false,
    continuationPolicy: {kind: "home_evidence_source_task", maxTurns: 1},
  }) + "\n");
  const [code] = await once(child, "exit");
  await rm(root, {recursive: true, force: true});
  assert.equal(code, 0, stderr);
  return {
    events,
    result: events.find(event => event.type === "creation_session_result"),
  };
}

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
