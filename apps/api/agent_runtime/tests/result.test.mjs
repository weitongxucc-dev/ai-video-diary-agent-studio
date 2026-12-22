import test from "node:test";
import assert from "node:assert/strict";
import { createSessionResult } from "../result.mjs";

test("SDK result preserves measured provider usage and unknown remains explicit", () => {
  const result = createSessionResult("usage-test", "minimax", "MiniMax-M3");
  result.observe({type:"message_end", message:{role:"assistant", stopReason:"stop", content:[],
    usage:{input:3, output:2, cacheRead:1, cacheWrite:0, totalTokens:6}}});
  result.observe({type:"message_end", message:{role:"assistant", stopReason:"stop", content:[]}});
  assert.deepEqual(result.value().provider_usage, {input:3, output:2, cacheRead:1, cacheWrite:0, totalTokens:6});
  assert.equal(result.value().usage_status, "known");
  assert.equal(result.value().provider, "minimax");
  assert.equal(result.value().model, "MiniMax-M3");
  const empty = createSessionResult("unknown");
  empty.observe({type:"message_end", message:{role:"assistant", stopReason:"stop", content:[],
    usage:{input:0, output:0, cacheRead:0, cacheWrite:0, totalTokens:0}}});
  const unknown = empty.value();
  assert.equal(unknown.provider_usage, null);
  assert.equal(unknown.usage_status, "unknown");
});

test("SDK result exposes token, observed latency and explicit estimated cost", () => {
  const result = createSessionResult("details-test", "minimax", "MiniMax-M3");
  result.observe({type:"turn_start", timestamp:500});
  result.observe({type:"message_start", timestamp:1000, message:{role:"assistant"}});
  result.observe({type:"message_end", timestamp:1450, message:{role:"assistant", stopReason:"stop", content:[],
    usage:{input:7, output:3, totalTokens:10, cost:{input:0.001, output:0.002, total:0.003}}}});
  result.observe({type:"turn_end", timestamp:1450});
  const details = result.value().usage_details;
  assert.deepEqual(details, {provider:"minimax", model:"MiniMax-M3", input_tokens:7,
    output_tokens:3, latency_ms:450,
    estimated_cost:{amount:0.003, currency:"USD", source:"sdk_catalog", status:"estimated"}});
});

test("SDK result records bounded runtime events without prompt or argument payloads", () => {
  const result = createSessionResult("trace-test");
  result.observe({type:"turn_start", timestamp:1000});
  result.observe({type:"tool_execution_start", timestamp:1100, toolCallId:"call-1", toolName:"read"});
  result.observe({type:"tool_execution_end", timestamp:1300, toolCallId:"call-1", toolName:"read", isError:true,
    result:{details:{failure:{error:"business_tool_failed"}, business_receipts:[
      {tool_call_id:"nested-1", tool_name:"read_job", is_error:false, request_id:"request-1"}]}}});
  result.observe({type:"compaction_start", timestamp:1400});
  result.observe({type:"compaction_end", timestamp:1600, result:{tokensBefore:8}});
  result.observe({type:"retry", timestamp:1700});
  const events = result.value().trace_events;
  assert.deepEqual(events.map(event=>event.type), ["turn_start", "tool_start", "tool_end", "nested_tool",
    "compaction_start", "compaction_end", "retry"]);
  assert.equal(events[2].parent_event_id, events[1].event_id);
  assert.equal(events[3].parent_event_id, events[2].event_id);
  assert.ok(events.every(event=>event.event_id));
  assert.equal(events.find(event=>event.type === "nested_tool").references.request_id, "request-1");
  assert.ok(!JSON.stringify(events).includes("prompt"));
});

test("Pi model boundaries remain public trace facts around action selection", () => {
  const result = createSessionResult("model-boundaries");
  result.observe({type:"agent_start", timestamp:1000});
  result.observe({type:"model_start", timestamp:1010});
  result.observe({type:"tool_execution_start", timestamp:1020, toolCallId:"read-1", toolName:"read_current_task"});
  result.observe({type:"model_end", timestamp:1030});
  result.observe({type:"agent_end", timestamp:1040, willRetry:false});
  assert.deepEqual(result.value().trace_events.map(event => event.type), [
    "agent_start", "model_start", "tool_start", "model_end", "agent_end",
  ]);
  assert.equal(result.value().trace_events[1].status, "running");
  assert.equal(result.value().trace_events[3].status, "completed");
});

test("pinned SDK round events have no timestamps, and reused sessions keep invocation events distinct", () => {
  const first = createSessionResult("same-session");
  const following = createSessionResult("same-session");
  for (const result of [first, following]) {
    for (const index of [1, 2]) {
      result.observe({type:"turn_start"});
      result.observe({type:"message_end", message:{role:"assistant", timestamp:1000,
        stopReason:"stop", usage:{input:4, output:index, totalTokens:4+index},
        content:[{type:"thinking", thinking:"PRIVATE SDK CONTENT"}, {type:"text", text:"公开答复"}]}});
      result.observe({type:"turn_end"});
    }
  }
  assert.deepEqual(first.value().trace_events.map(event => event.type),
    ["turn_start", "turn_end", "turn_start", "turn_end"]);
  assert.deepEqual(first.value().provider_usage, {input:8, output:3, totalTokens:11});
  assert.equal(first.value().answer, "公开答复");
  const events = [...first.value().trace_events, ...following.value().trace_events];
  assert.equal(new Set(events.map(event => event.event_id)).size, events.length);
  assert.ok(!JSON.stringify(first.value()).includes("PRIVATE SDK CONTENT"));
});

test("Pi lifecycle and tool progress stay ordered without serializing partial payloads", () => {
  const session = createSessionResult("activity");
  for (const event of [
    {type:"agent_start", timestamp:1000},
    {type:"tool_execution_start", timestamp:1010, toolCallId:"a", toolName:"read"},
    {type:"tool_execution_start", timestamp:1012, toolCallId:"b", toolName:"write"},
    {type:"tool_execution_update", timestamp:1020, toolCallId:"b", toolName:"write",
      partialResult:{content:[{type:"text", text:"PRIVATE_PARTIAL_RESULT"}]}},
    {type:"tool_execution_end", timestamp:1030, durationMs:17.4, toolCallId:"b", toolName:"write", isError:true,
      result:{details:{failure:{submission_effect:"unknown", request_id:"original-request"}}}},
    {type:"tool_execution_end", timestamp:1040, toolCallId:"a", toolName:"read", isError:false},
    {type:"agent_end", timestamp:1050, willRetry:false},
  ]) session.observe(event);
  const events = session.value().trace_events;
  assert.deepEqual(events.map(event => event.type), [
    "agent_start", "tool_start", "tool_start", "tool_progress", "tool_end", "tool_end", "agent_end",
  ]);
  assert.equal(events[3].parent_event_id, events[2].event_id);
  assert.equal(events[4].parent_event_id, events[2].event_id);
  assert.equal(events[5].parent_event_id, events[1].event_id);
  assert.equal(events[4].status, "unknown");
  assert.equal(events[4].duration_ms, 17);
  assert.equal(events[4].references.request_id, "original-request");
  assert.doesNotMatch(JSON.stringify(events), /PRIVATE_PARTIAL_RESULT/);
});

test("automatic retries and input queue updates remain bounded trace facts", () => {
  const result = createSessionResult("session-retry");
  result.observe({type:"agent_end", timestamp:2000, willRetry:true,
    errorMessage:"PRIVATE_PROVIDER_ERROR", retryPrompt:"PRIVATE_RETRY_PROMPT"});
  result.observe({type:"queue_update", timestamp:2100, status:"queued",
    messages:[{role:"user", content:"PRIVATE_QUEUED_PROMPT"}]});
  result.observe({type:"queue_update", timestamp:2200, status:"PRIVATE_QUEUE_STATUS",
    messages:[{role:"user", content:"PRIVATE_QUEUED_PROMPT_2"}]});
  const events = result.value().trace_events;
  assert.deepEqual(events.map(event=>event.type), ["agent_end", "retry", "queue_update", "queue_update"]);
  assert.equal(events[1].status, "started");
  assert.equal(events[2].status, "queued");
  assert.equal("status" in events[3], false);
  assert.equal(JSON.stringify(events).includes("PRIVATE_"), false);
});

test("failure, cancellation and retry preserve receipts without inventing missing cost", () => {
  for (const stopReason of ["error", "aborted"]) {
    const result = createSessionResult("terminal", "minimax", "M3");
    result.observe({type:"message_start", timestamp:1000, message:{role:"assistant"}});
    const message = {role:"assistant", stopReason, content:[], usage:{input:2, output:1, cost:{total:0}}};
    result.observe({type:"message_end", timestamp:1200, message});
    result.observe({type:"message_end", timestamp:1300, message});
    assert.equal(result.value().usage_details.latency_ms, 200);
    assert.equal(result.value().usage_details.input_tokens, 2);
    assert.equal(result.value().usage_details.estimated_cost, null);
    result.observe({type:"retry", timestamp:1500});
    result.observe({type:"message_start", timestamp:2000, message:{role:"assistant"}});
    result.observe({type:"message_end", timestamp:2100, message:{role:"assistant", stopReason:"stop",
      content:[], usage:{input:3, output:2, cost:{total:0.02}}}});
    assert.equal(result.value().usage_details.latency_ms, 300);
    assert.equal(result.value().usage_details.input_tokens, 5);
    assert.equal(result.value().usage_details.estimated_cost, null);
  }
  const aborted = createSessionResult("no-receipt");
  aborted.observe({type:"message_start", timestamp:1000, message:{role:"assistant"}});
  assert.deepEqual(aborted.value().usage_details, {provider:null, model:null, input_tokens:null,
    output_tokens:null, latency_ms:null, estimated_cost:null});
});

test("provider-reported cost does not become an SDK estimate at either receipt level", async () => {
  const result = createSessionResult("provider-cost", "minimax", "MiniMax-M3");
  const model = {id:"MiniMax-M3", api:"openai-completions", baseUrl:"https://example.test/v1"};
  let finish;
  const done = new Promise(resolve => {finish = resolve;});
  const runtime = {streamSimple(_model, _context, options) {
    const receipt = options.fetch(model.baseUrl).then(() => done);
    return {result:() => receipt};
  }};
  result.instrumentRuntime(runtime);
  const stream = runtime.streamSimple(model, {}, {fetch:async () => new Response(null, {status:200})});
  result.observe({type:"message_start", message:{role:"assistant"}});
  const message = {role:"assistant", stopReason:"stop", content:[],
    usage:{input:6, output:1, cacheRead:2, totalTokens:9, cost:{total:0.02, totalFromProvider:true}}};
  result.observe({type:"message_end", message});
  finish(message);
  await stream.result();

  const settled = result.value();
  assert.equal(settled.usage_status, "known");
  assert.equal(settled.provider_usage.totalTokens, 9);
  assert.equal(settled.usage_details.estimated_cost, null);
  const [attempt] = settled.model_attempts;
  assert.equal(attempt.status, "succeeded");
  assert.equal(attempt.estimated_usd, null);
});

test("Anthropic Messages stream events use the same redacted usage receipt", () => {
  const result = createSessionResult("anthropic-stream", "anthropic", "claude-sonnet-4-5");
  result.observe({type:"message_start", timestamp:1000, message:{role:"assistant"}});
  result.observe({type:"message_end", timestamp:1325, message:{role:"assistant", stopReason:"stop", content:[],
    usage:{input:11, output:4, cacheRead:2, cacheWrite:0, totalTokens:17,
      cost:{input:0, output:0, cacheRead:0, cacheWrite:0, total:0}}}});
  const value = result.value();
  assert.equal(value.provider, "anthropic");
  assert.equal(value.model, "claude-sonnet-4-5");
  assert.deepEqual(value.provider_usage, {input:11, output:4, cacheRead:2, cacheWrite:0, totalTokens:17});
  assert.equal(value.usage_details.latency_ms, 325);
  assert.equal(value.usage_details.estimated_cost, null);
});

test("SDK transport retries, interrupted 200 streams and unknown billing remain distinct", async () => {
  const receipts = [];
  const result = createSessionResult("invocation", "deepseek", "requested", row => receipts.push(structuredClone(row)));
  const model = {id:"requested",api:"openai-completions",baseUrl:"https://example.test/v1"};
  let finish;
  const done = new Promise(resolve => {finish = resolve;});
  let request;
  const runtime = {streamSimple(_model, _context, options) { request = options; return {result:()=>done}; }};
  result.instrumentRuntime(runtime);
  let calls = 0;
  runtime.streamSimple(model, {}, {fetch: async ()=>new Response(null,{status:++calls === 1 ? 429 : 200})});
  await request.fetch("https://example.test/v1/chat/completions");
  await request.fetch("https://example.test/v1/chat/completions");
  await request.onProviderStreamEvent({model:"declared", choices:[{delta:{content:"private response"}}]},model);
  await request.onProviderStreamEvent({choices:[], usage:{
    prompt_tokens:6, prompt_cache_hit_tokens:2, completion_tokens:1, total_tokens:7,
  }}, model);
  const receipt = receipts.at(-1);
  assert.equal(receipt.http_status, 200);
  assert.equal(receipt.response_model, "declared");
  assert.deepEqual(receipt.provider_usage, {input:4,output:1,cacheRead:2,totalTokens:7});
  assert.doesNotMatch(JSON.stringify(receipts), /private response|example.test/);
  finish({stopReason:"error", usage:{input:2,output:1,totalTokens:3}});
  await done;
  const rows = result.value().model_attempts;
  assert.equal(rows.length,2);
  assert.equal(rows[0].status,"failed");
  assert.equal(rows[0].provider_usage,null);
  assert.equal(rows[1].retry_of,rows[0].id);
  assert.equal(rows[1].status,"interrupted");
  assert.equal(rows[1].response_model,"declared");
  assert.equal(rows[1].provider_usage.totalTokens,7);
  assert.deepEqual(result.value().provider_usage, rows[1].provider_usage);
  assert.deepEqual(result.value().model_attempts,rows);
  assert.doesNotMatch(JSON.stringify(rows), /private response|example.test/);
});


for (const stopReason of ["stop", "aborted"]) {
  test(`split OpenAI-compatible counters survive Pi terminal usage on ${stopReason}`, async () => {
    const receipts = [];
    const result = createSessionResult("split", "deepseek", "requested", row => receipts.push(structuredClone(row)));
    const model = {id:"requested", api:"openai-completions", baseUrl:"https://example.test"};
    let request, finish;
    const done = new Promise(resolve => {finish = resolve;});
    const runtime = {streamSimple(_model, _context, options) {request = options; return {result:() => done};}};
    result.instrumentRuntime(runtime);
    runtime.streamSimple(model, {}, {fetch:async () => new Response(null, {status:200})});
    await request.fetch(model.baseUrl);
    await request.onProviderStreamEvent({usage:{prompt_tokens:10}}, model);
    assert.deepEqual(receipts.at(-1).provider_usage, {input:10});
    const caches = {cached_tokens:3, cache_write_tokens:2};
    await request.onProviderStreamEvent({usage:{prompt_tokens_details:caches}}, model);
    const partial = {input:5, cacheRead:3, cacheWrite:2};
    assert.deepEqual(receipts.at(-1).provider_usage, partial);
    const previousCount = receipts.length;
    await request.onProviderStreamEvent({usage:{prompt_tokens:-1, prompt_tokens_details:caches}}, model);
    assert.equal(receipts.length, previousCount);

    const succeeded = stopReason === "stop";
    const expected = succeeded ? {...partial, output:4, totalTokens:14} : partial;
    if (succeeded) await request.onProviderStreamEvent({usage:{completion_tokens:4, total_tokens:14}}, model);
    const terminal = {role:"assistant", stopReason, content:[],
      usage:{input:0, output:succeeded ? 4 : 0, cacheRead:3, cacheWrite:2, totalTokens:succeeded ? 9 : 5}};
    result.observe({type:"message_end", message:terminal});
    finish(terminal);
    await done;
    const settled = result.value();
    assert.equal(settled.model_attempts.length, 1);
    assert.equal(settled.model_attempts[0].status, succeeded ? "succeeded" : "interrupted");
    assert.deepEqual(settled.model_attempts[0].provider_usage, expected);
    assert.deepEqual(settled.provider_usage, expected);
    assert.equal(settled.usage_status, succeeded ? "known" : "unknown");
    assert.equal(settled.usage_details.output_tokens, succeeded ? 4 : null);
  });
}

test("Anthropic stream keeps input and cumulative output receipts before settlement", async () => {
  const receipts = [];
  const result = createSessionResult("invocation", "anthropic", "requested", row => receipts.push(structuredClone(row)));
  const model = {id:"requested", api:"anthropic-messages", baseUrl:"https://example.test"};
  let request, finish;
  const done = new Promise(resolve => {finish = resolve;});
  const runtime = {streamSimple(_model, _context, options) { request = options; return {result:()=>done}; }};
  result.instrumentRuntime(runtime);
  runtime.streamSimple(model, {}, {fetch:async () => new Response(null,{status:200})});
  await request.fetch(model.baseUrl);
  await request.onProviderStreamEvent({type:"message_start", message:{model:"declared",
    usage:{input_tokens:9, cache_read_input_tokens:3}}}, model);
  await request.onProviderStreamEvent({type:"message_delta", usage:{output_tokens:2}}, model);
  await request.onProviderStreamEvent({type:"message_delta", usage:{output_tokens:5}}, model);
  assert.deepEqual(receipts.at(-1).provider_usage, {input:9,output:5,cacheRead:3});
  finish({stopReason:"aborted"});
  await done;
  assert.equal(receipts.at(-1).status, "interrupted");
  assert.deepEqual(receipts.at(-1).provider_usage, {input:9,output:5,cacheRead:3});
  assert.deepEqual(result.value().provider_usage, {input:9,output:5,cacheRead:3});
  assert.equal(result.value().usage_status, "unknown");
});

test("a native Anthropic stop restores totals only when every component was reported", async () => {
  for (const cacheWrite of [0, undefined]) {
    const result = createSessionResult("anthropic-stop", "anthropic", "requested");
    const model = {id:"requested", api:"anthropic-messages", baseUrl:"https://example.test"};
    const runtime = {
      streamSimple(_model, _context, options) {
        const done = (async () => {
          await options.fetch(model.baseUrl);
          await options.onProviderStreamEvent({type:"message_start", message:{usage:{
            input_tokens:9, output_tokens:0, cache_read_input_tokens:3, cache_creation_input_tokens:cacheWrite,
          }}}, model);
          await options.onProviderStreamEvent({type:"message_delta", usage:{output_tokens:5}}, model);
          await options.onProviderStreamEvent({type:"message_stop"}, model);
          return {stopReason:"stop", usage:{input:9, output:5, cacheRead:3, cacheWrite:0, totalTokens:17}};
        })();
        return {result:() => done};
      },
    };
    result.instrumentRuntime(runtime);
    await runtime.streamSimple(model, {}, {fetch:async () => new Response(null, {status:200})}).result();
    const expected = {input:9, output:5, cacheRead:3,
      ...(cacheWrite === undefined ? {} : {cacheWrite, totalTokens:17})};
    const settled = result.value();
    assert.deepEqual(settled.model_attempts[0].provider_usage, expected);
    assert.deepEqual(settled.provider_usage, expected);
    assert.equal(settled.usage_status, cacheWrite === undefined ? "unknown" : "known");
  }
});

test("mixed receipts in one turn only sum fields known for every accepted attempt", async () => {
  const result = createSessionResult("mixed-usage", "deepseek", "requested");
  const model = {id:"requested", api:"openai-completions", baseUrl:"https://example.test"};
  const runtime = {
    streamSimple(_model, _context, options) {
      const done = (async () => {
        await options.fetch(model.baseUrl);
        await options.onProviderStreamEvent({usage:options.receipt}, model);
        return {stopReason:"stop", usage:options.sdkUsage};
      })();
      return {result:() => done};
    },
  };
  result.instrumentRuntime(runtime);
  const fetch = async () => new Response(null, {status:200});
  const full = {prompt_tokens:10, completion_tokens:4, total_tokens:14, prompt_cache_hit_tokens:3};
  await runtime.streamSimple(model, {}, {fetch, receipt:full,
    sdkUsage:{input:7, output:4, cacheRead:3, totalTokens:14, cost:{total:0.02}}}).result();
  await runtime.streamSimple(model, {}, {fetch, receipt:{prompt_tokens:6, prompt_cache_hit_tokens:2},
    sdkUsage:{input:4, output:0, cacheRead:2, totalTokens:6, cost:{total:0.006}}}).result();
  await runtime.streamSimple(model, {}, {fetch, receipt:full,
    sdkUsage:{input:10, output:4, cacheRead:0, totalTokens:14, cost:{total:0.03}}}).result();
  const settled = result.value();
  assert.deepEqual(settled.model_attempts.map(row => row.provider_usage), [
    {input:7, output:4, cacheRead:3, totalTokens:14}, {input:4, cacheRead:2},
    {input:7, output:4, cacheRead:3, totalTokens:14},
  ]);
  assert.deepEqual(settled.provider_usage, {input:18, cacheRead:8});
  assert.equal(settled.usage_status, "unknown");
  assert.equal(settled.usage_details.output_tokens, null);
  assert.deepEqual(settled.model_attempts.map(row => row.estimated_usd), [0.02, null, null]);
  assert.equal(settled.usage_details.estimated_cost, null);
});


test("a retryable 500 without usage leaves the turn total unknown after a measured success", async () => {
  const result = createSessionResult("retry-unknown", "deepseek", "requested");
  const model = {id:"requested", api:"openai-completions", baseUrl:"https://example.test"};
  const runtime = {
    streamSimple(_model, _context, options) {
      const done = (async () => {
        await options.fetch(model.baseUrl);
        await options.fetch(model.baseUrl);
        await options.onProviderStreamEvent({usage:{prompt_tokens:10, completion_tokens:4, total_tokens:14}}, model);
        const success = {role:"assistant", stopReason:"stop", content:[],
          usage:{input:10, output:4, totalTokens:14, cost:{total:0.02}}};
        result.observe({type:"message_end", message:success});
        return success;
      })();
      return {result:() => done};
    },
  };
  result.instrumentRuntime(runtime);
  let requests = 0;
  await runtime.streamSimple(model, {}, {fetch:async () => ++requests === 1
    ? new Response(null, {status:500, headers:{"x-should-retry":"true"}})
    : new Response(null, {status:200})}).result();
  const settled = result.value();
  const [failed, success] = settled.model_attempts;
  assert.equal(requests, 2);
  assert.equal(failed.http_status, 500);
  assert.equal(failed.provider_usage, null);
  assert.equal(failed.estimated_usd, null);
  assert.equal(success.retry_of, failed.id);
  assert.equal(success.status, "succeeded");
  assert.equal(success.provider_usage.totalTokens, 14);
  assert.equal(success.estimated_usd, 0.02);
  assert.equal(settled.usage_status, "unknown");
  assert.equal(settled.provider_usage, null);
  assert.equal(settled.usage_details.estimated_cost, null);
});

test("turn cost sums each model attempt when all SDK estimates are known", async () => {
  const result = createSessionResult("all-costs-known", "deepseek", "deepseek-flash");
  const model = {id:"deepseek-flash", api:"openai-completions", baseUrl:"https://example.test"};
  const runtime = {streamSimple(_model, context, options) {
    const done = (async () => {
      await options.fetch(model.baseUrl);
      const message = {role:"assistant", stopReason:context.stopReason, content:[],
        usage:{input:3, output:1, totalTokens:4, cost:{total:context.estimate}}};
      result.observe({type:"message_end", message});
      return message;
    })();
    return {result:() => done};
  }};
  result.instrumentRuntime(runtime);
  const fetch = async () => new Response(null, {status:200});
  await runtime.streamSimple(model, {stopReason:"toolUse", estimate:0.01}, {fetch}).result();
  await runtime.streamSimple(model, {stopReason:"stop", estimate:0.02}, {fetch}).result();

  const settled = result.value();
  assert.deepEqual(settled.model_attempts.map(row => row.estimated_usd), [0.01, 0.02]);
  assert.deepEqual(settled.usage_details.estimated_cost,
    {amount:0.03, currency:"USD", source:"sdk_catalog", status:"estimated"});
});

test("an unacknowledged model request cannot send a second paid request", async () => {
  const result = createSessionResult("unknown", "deepseek", "requested");
  let request, calls = 0;
  const runtime = {streamSimple(_model, _context, options) {
    request = options;
    return {result: () => new Promise(() => {})};
  }};
  result.instrumentRuntime(runtime);
  const model = {id:"requested",api:"openai-completions",baseUrl:"https://example.test"};
  runtime.streamSimple(model, {}, {fetch:async () => { calls++; throw new Error("connection lost"); }});
  await assert.rejects(request.fetch(model.baseUrl), /connection lost/);
  await assert.rejects(request.fetch(model.baseUrl), /未自动重发/);
  assert.equal(calls, 1);
  assert.equal(result.value().model_attempts.length, 1);
});

test("parallel streams wait for different reservations and SDK-only usage is unmarked", async () => {
  const reservations = [];
  const receipts = [];
  const result = createSessionResult("parallel-reservations", "deepseek", "requested",
    (row, source) => receipts.push({row:structuredClone(row), source}), "extra",
    reservation => new Promise(resolve => reservations.push({reservation, resolve})));
  const model = {id:"requested", api:"openai-completions", baseUrl:"https://example.test/v1"};
  const calls = [];
  const runtime = {streamSimple(_model, _context, options) {
    return {result: () => options.fetch(model.baseUrl, {body:'{"max_tokens":10}'}).then(() => ({
      stopReason:"stop", usage:{input:3, output:2, totalTokens:5},
    }))};
  }};
  result.instrumentRuntime(runtime, () => 2048);
  const send = label => runtime.streamSimple(model, {}, {fetch:async () => {
    calls.push(label);
    return new Response(null);
  }});
  send("first");
  send("second");
  assert.deepEqual(calls, []);
  const [{reservation:first, resolve:deny}, {reservation:second, resolve:allow}] = reservations;
  assert.notEqual(first.attempt.id, second.attempt.id);
  assert.equal(first.max_output, 10);
  deny(false);
  allow(true);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls, ["second"]);
  assert.ok(receipts.every(({row, source}) => row.id === second.attempt.id && source === undefined));
  assert.equal(result.value().model_attempts[0].provider_usage.totalTokens, 5);
});
