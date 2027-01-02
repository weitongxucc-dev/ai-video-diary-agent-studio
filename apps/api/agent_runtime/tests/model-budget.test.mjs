import test from "node:test";
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {once} from "node:events";
import {mkdtemp, rm, writeFile} from "node:fs/promises";
import {createServer} from "node:http";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {createInterface} from "node:readline";
import {fileURLToPath} from "node:url";

import {modulePath} from "../../tests/installed-pi-sdk.mjs";

const host = fileURLToPath(new URL("../host.mjs", import.meta.url));
const transport = new URL("../../agent_tools/diary/transport.ts", import.meta.url).href;
const settings = {id:"loopback-model", contextWindow:16384, maxTokens:730};
let invocation = 0;

function reply(response, choice = {delta:{role:"assistant", content:"合成回执"}, finish_reason:"stop"}) {
  response.writeHead(200, {"content-type":"text/event-stream", "x-request-id":"fixture-provider-request"});
  const chunk = {id:"fixture", model:settings.id, choices:[{index:0, ...choice}], usage:{
    prompt_tokens:5, completion_tokens:2, total_tokens:7,
    prompt_tokens_details:{cached_tokens:0, cache_write_tokens:0},
  }};
  response.end(`data: ${JSON.stringify(chunk)}\n\ndata: [DONE]\n\n`);
}

async function open(t, answerProvider, {provider = "deepseek", tool = false, explicitContext = true,
  failWrite = false, businessEnabled = false, modelBudgetEnabled = true} = {}) {
  const cwd = await mkdtemp(join(tmpdir(), "diary-budget-"));
  t.after(() => rm(cwd, {recursive:true, force:true}));
  const requests = [];
  const writes = [];
  const server = createServer(async (request, response) => {
    if (request.url === "/api/finish-edit") {
      response.writeHead(500, {"content-type":"text/plain"}).end("fixture-internal-error");
      writes.push({method:request.method, at:Date.now()});
      return;
    }
    let body = "";
    for await (const chunk of request) body += chunk;
    requests.push({url:request.url, body:body && JSON.parse(body)});
    answerProvider(response, requests.length);
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => {server.closeAllConnections(); server.close();});
  const baseUrl = `http://127.0.0.1:${server.address().port}/v1`;
  const models = [{...settings, contextWindow:explicitContext ? settings.contextWindow : undefined}];
  await writeFile(join(cwd, "models.json"), JSON.stringify({providers:{"ai-video-diary":{
    api:"openai-completions", baseUrl, apiKey:"fixture-key", models,
  }}}));
  let extensionPath;
  if (tool) {
    extensionPath = join(cwd, "tool.mjs");
    const execute = businessEnabled
      ? `async () => {
        const result = await businessCall("fixture_write", {}, {callId:"fixture-write", signal:new AbortController().signal});
        if (!result.ok) throw new Error("作品修改没有完成");
        return {content:[{type:"text",text:"fixture receipt"}],details:{}};
      }`
      : failWrite ? `async () => {
        const {createBusinessRequest} = await import(${JSON.stringify(transport)});
        const request = createBusinessRequest({apiBase:${JSON.stringify(baseUrl.slice(0, -3))},
          selectedTaskVersion:null, readCredentials:() => ({}), getSignal:() => undefined, fetchRequest:fetch});
        await request("/api/finish-edit", {method:"POST"});
        return {content:[{type:"text",text:"fixture receipt"}],details:{}};
      }` : `async () => ({content:[{type:"text", text:"fixture receipt"}], details:{}})`;
    await writeFile(extensionPath, `export function createDiaryExtension(_env, businessCall) {
      return {extension: agent => agent.registerTool({name:"budget_fixture", label:"回环核查",
        description:"Return a fixed receipt", parameters:{type:"object", properties:{}},
        execute:${execute}})};
    }`);
  }

  const child = spawn(process.execPath, [host], {stdio:["pipe", "pipe", "pipe"], env:{
    ...process.env, AI_VIDEO_DIARY_AGENT_TASK_ID:"", AI_VIDEO_DIARY_LLM_ANONYMOUS_LOCAL:"",
  }});
  t.after(() => {if (child.exitCode === null) child.kill();});
  let stderr = "";
  child.stderr.setEncoding("utf8").on("data", text => {stderr += text;});
  const events = [];
  const lines = createInterface({input:child.stdout});
  const closed = once(child, "close").then(([code]) => ({code, stderr, events}));
  const send = data => child.stdin.write(JSON.stringify(data) + "\n");
  lines.on("line", async line => {
    const event = JSON.parse(line);
    events.push(event);
    if (event.type === "diary_business_call" && businessEnabled) {
      const result = await fetch(`${baseUrl.slice(0, -3)}/api/finish-edit`, {method:"POST"});
      await result.text();
      send({type:"diary_business_result", call_id:event.call_id, ok:false,
        failure:{status_code:result.status, submission_effect:"unknown"}});
    }
  });
  send({modulePath, cwd, sessionDir:join(cwd, "sessions"), modelId:settings.id, modelProvider:provider, businessEnabled,
    sessionId:`11111111-1111-4111-8111-${String(++invocation).padStart(12, "0")}`,
    modelConnectionOrigin:"extra", modelBudgetEnabled, extensionPath,
    tools:tool ? ["budget_fixture"] : [], systemPrompt:"Loopback test", message:"测试本地回环"});

  async function reservation(index = 0) {
    const reserved = () => events.filter(event => event.type === "diary_model_reserve")[index];
    const already = reserved();
    if (already) return already;
    const found = await Promise.race([
      new Promise(resolve => {
        function check() {
          if (!reserved()) return;
          lines.off("line", check);
          resolve(reserved());
        }
        lines.on("line", check);
      }),
      closed.then(() => null),
    ]);
    assert.ok(found, stderr);
    return found;
  }

  return {requests, writes, events, closed, reservation, send, disconnect:() => child.stdin.end(),
    decide: (reservation, allowed) => send({type:"diary_model_decision", attempt_id:reservation.attempt.id, allowed})};
}

function attempts(events) {
  return events.filter(event => event.type === "diary_model_attempt").map(event => event.attempt);
}

test("Pi waits before initial and rate-limit retry transport and emits raw usage separately", {timeout:15000}, async t => {
  const run = await open(t, (response, count) => count === 1
    ? response.writeHead(429, {"retry-after":"0"}).end("synthetic rate limit") : reply(response));
  const first = await run.reservation();
  assert.deepEqual(run.requests, []);
  assert.deepEqual(attempts(run.events), []);
  assert.equal(first.context_window, 16384);
  assert.ok(first.estimated_input > 0 && first.estimated_input < first.context_window);
  assert.equal(first.max_output, 730);
  assert.deepEqual(Object.keys(first.attempt).sort(), ["connection", "id", "model", "provider", "retry_of"]);
  run.decide(first, true);

  const retry = await run.reservation(1);
  assert.equal(run.requests.length, 1);
  assert.equal(retry.attempt.retry_of, first.attempt.id);
  assert.notEqual(retry.attempt.id, first.attempt.id);
  assert.equal(retry.max_output, run.requests[0].body.max_completion_tokens ?? run.requests[0].body.max_tokens);
  assert.ok(attempts(run.events).every(attempt => attempt.id === first.attempt.id && !attempt.usage_source));
  run.decide(retry, true);

  const {code, stderr, events} = await run.closed;
  assert.equal(code, 0, stderr);
  assert.equal(run.requests.length, 2);
  const persisted = attempts(events).at(-1);
  assert.equal(persisted.usage_source, "provider");
  const final = events.find(event => event.type === "creation_session_result");
  assert.equal(final.model_attempts[1].provider_usage.totalTokens, 7);
  assert.equal(final.model_attempts[1].provider_request_id, "fixture-provider-request");
  assert.ok(final.model_attempts[1].prompt_sections_bytes.system > 0);
  assert.ok(final.model_attempts[1].prompt_sections_bytes.current_input > 0);
  assert.equal(final.model_attempts[1].usage_source, undefined);
});

for (const businessEnabled of [false, true]) {
  test(`Pi stops at a real HTTP 500 with zero later model requests (${businessEnabled ? "host receipt" : "direct HTTP"})`,
    {timeout:15000}, async t => {
      const run = await open(t, (response, count) => count === 1 ? reply(response, {delta:{role:"assistant", tool_calls:[{
        index:0, id:"faulted-write", type:"function", function:{name:"budget_fixture", arguments:"{}"},
      }]}, finish_reason:"tool_calls"}) : reply(response),
      {tool:true, failWrite:true, businessEnabled, modelBudgetEnabled:businessEnabled});
      if (businessEnabled) run.decide(await run.reservation(), true);
      const {code, stderr, events} = await run.closed;
      assert.equal(code, 1, stderr);
      assert.deepEqual(run.writes.map(write => write.method), ["POST"]);
      assert.equal(run.requests.length, 1);
      const final = events.find(event => event.type === "creation_session_result");
      assert.equal(final.status, "failed");
      assert.equal(final.failure_cause, "server_error");
      assert.match(final.failure, /服务异常中止/);
      assert.doesNotMatch(final.failure, /500|fixture-internal-error|unknown/);
      assert.equal(final.model_attempts.length, run.requests.length);
      assert.equal(events.filter(event => event.type === "diary_model_reserve").length, Number(businessEnabled));
      const elapsed = Date.now() - run.writes[0].at;
      assert.ok(elapsed < 2000, `HTTP 500 to process exit: ${elapsed}ms`);
      t.diagnostic(`HTTP 500 to process exit: ${elapsed}ms, provider requests after failure: 0`);
    });
}

test("Pi caps model transmissions at six across tool turns", {timeout:15000}, async t => {
  const run = await open(t, (response, count) => reply(response, {delta:{role:"assistant", tool_calls:[{
    index:0, id:`repeated-tool-${count}`, type:"function", function:{name:"budget_fixture", arguments:"{}"},
  }]}, finish_reason:"tool_calls"}), {tool:true, modelBudgetEnabled:false});
  const {code, events} = await run.closed;
  assert.equal(code, 1);
  assert.equal(run.requests.length, 6);
  assert.equal(events.find(event => event.type === "creation_session_result").failure_cause, "step_limit");
});

test("Pi blocks tool execution beyond twelve even in a single batch", {timeout:15000}, async t => {
  const run = await open(t, (response, count) => reply(response, {delta:{role:"assistant", tool_calls:
    Array.from({length:count === 1 ? 7 : 6}, (_, index) => ({index, id:`batch-tool-${count}-${index}`, type:"function",
      function:{name:"budget_fixture", arguments:"{}"}}))}, finish_reason:"tool_calls"}),
    {tool:true, modelBudgetEnabled:false});
  const {code, events} = await run.closed;
  const final = events.find(event => event.type === "creation_session_result");
  assert.equal(code, 1);
  assert.equal(run.requests.length, 2);
  assert.equal(final.failure_cause, "step_limit");
  const completed = final.tool_results.filter(event => !event.isError);
  assert.ok(completed.length >= 7 && completed.length <= 12);
  assert.ok(!completed.some(event => event.toolCallId === "batch-tool-2-5"));
});

test("Pi refuses unapproved tool follow-up without recording a paid attempt", {timeout:15000}, async t => {
  const run = await open(t, response => reply(response, {delta:{role:"assistant", tool_calls:[{
    index:0, id:"budget-tool", type:"function", function:{name:"budget_fixture", arguments:"{}"},
  }]}, finish_reason:"tool_calls"}), {provider:"minimax", tool:true});
  const first = await run.reservation();
  assert.equal(first.attempt.provider, "minimax");
  run.decide(first, true);
  const next = await run.reservation(1);
  assert.equal(next.attempt.retry_of, null);
  assert.ok(run.events.some(event => event.type === "tool_execution_end" && event.toolName === "budget_fixture"));
  run.decide(next, false);
  await run.closed;
  assert.equal(run.requests.length, 1);
  assert.ok(attempts(run.events).every(attempt => attempt.id === first.attempt.id));
});

for (const outcome of ["invalid id", "non-boolean decision", "cancelled", "disconnected"]) {
  test(`Pi sends nothing when authorization is ${outcome}`, {timeout:15000}, async t => {
    const run = await open(t, reply, {explicitContext:false});
    const first = await run.reservation();
    assert.equal(first.context_window, null);
    if (outcome === "invalid id") run.decide({attempt:{id:"wrong-invocation:1"}}, true);
    else if (outcome === "non-boolean decision") run.decide(first, "true");
    else if (outcome === "cancelled") {
      run.send({type:"diary_abort"});
      run.decide(first, true);
    } else run.disconnect();
    await run.closed;
    assert.deepEqual(run.requests, []);
    assert.deepEqual(attempts(run.events), []);
  });
}

test("Pi does not replay an authorized POST across a 307 redirect", {timeout:15000}, async t => {
  const run = await open(t, (response, count) => count === 1
    ? response.writeHead(307, {location:"/unapproved"}).end() : reply(response));
  run.decide(await run.reservation(), true);
  await run.closed;
  assert.deepEqual(run.requests.map(request => request.url), ["/v1/chat/completions"]);
  assert.equal(run.events.filter(event => event.type === "diary_model_reserve").length, 1);
});
