import assert from "node:assert/strict";
import {mkdtemp, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {pathToFileURL} from "node:url";
import test from "node:test";

import {modulePath} from "../../tests/installed-pi-sdk.mjs";
import {creationInputExtension} from "../input-delivery.mjs";

const sdk = await import(pathToFileURL(modulePath));

function reply(round) {
  const chunk = (delta, finish_reason = null) => ({
    id: `offline-${round}`, object: "chat.completion.chunk", created: 0, model: "offline-queue",
    choices: [{index: 0, delta, finish_reason}],
  });
  const chunks = [chunk({role: "assistant", content: "已核对。"}), chunk({}, "stop")];
  return new Response(chunks.map(item => `data: ${JSON.stringify(item)}\n\n`).join("") + "data: [DONE]\n\n",
    {headers: {"Content-Type": "text/event-stream"}});
}

for (const scenario of ["priority-before-pickup", "promotion-after-pickup", "withdrawal-after-pickup"]) {
  test(`Pi delivers a queued input once: ${scenario}`, async t => {
    const cwd = await mkdtemp(join(tmpdir(), "diary-queue-"));
    t.after(() => rm(cwd, {recursive: true, force: true}));
    const modelsPath = join(cwd, "models.json");
    await writeFile(modelsPath, JSON.stringify({providers: {"synthetic-queue": {
      api: "openai-completions", baseUrl: "http://127.0.0.1:9", apiKey: "synthetic",
      models: [{id: "offline-queue", contextWindow: 32000, maxTokens: 1000}],
    }}}));
    const runtime = await sdk.ModelRuntime.create({modelsPath, authPath: join(cwd, "auth.json"), allowModelNetwork: false});
    const stream = runtime.streamSimple.bind(runtime);
    const requests = [];
    runtime.streamSimple = (model, context, options) => stream(model, context, {...options, fetch: async (input, init) => {
      assert.ok(requests.length < 3, "no duplicate provider calls");
      requests.push(await new Request(input, init).json());
      return reply(requests.length);
    }});
    const first = {input_id: "first-queued-input", message: "第一条排队文本", mode: "follow_up"};
    const second = {input_id: "second-queued-input", message: "第二条排队文本", mode: "follow_up"};
    const ordered = scenario === "priority-before-pickup" ? [{...second, mode: "steer"}, first] : [first, second];
    const picked = [];
    const consumed = [];
    const completed = [];
    const rebound = [];
    let awaiting;
    let session;
    const extension = creationInputExtension({
      getSession: () => session,
      async rebind(environment) { rebound.push(environment.AI_VIDEO_DIARY_AGENT_INPUT_ID); },
      async ask(phase, inputId, mode) {
        if (phase === "next") {
          const item = ordered[0];
          if (!item || (mode !== "any" && mode !== item.mode)) return null;
          assert.equal(awaiting, undefined);
          awaiting = ordered.shift();
          picked.push([awaiting.input_id, awaiting.mode]);
          const reserved = {...awaiting};
          if (scenario === "promotion-after-pickup" && awaiting === first) awaiting.mode = "steer";
          return reserved;
        }
        if (phase === "consume") {
          assert.equal(inputId, awaiting?.input_id);
          awaiting = undefined;
          if (scenario === "withdrawal-after-pickup") return null;
          consumed.push(inputId);
          return {environment: {AI_VIDEO_DIARY_AGENT_INPUT_ID: inputId},
            frozen_context: {target_snapshot: {selected_references: [{label: `已核对引用 ${inputId}`}]}}};
        }
        assert.equal(phase, "complete");
        completed.push(inputId);
        return null;
      },
    });
    const settingsManager = sdk.SettingsManager.inMemory({
      retry: {enabled: false, provider: {maxRetries: 0}}, steeringMode: "one-at-a-time", followUpMode: "one-at-a-time",
    });
    const resourceLoader = new sdk.DefaultResourceLoader({cwd, agentDir: cwd, settingsManager,
      extensionFactories: [extension], noExtensions: true, noSkills: true, noContextFiles: true, noPromptTemplates: true,
      noThemes: true, systemPrompt: "Offline queue fixture",
    });
    await resourceLoader.reload();
    ({session} = await sdk.createAgentSession({cwd, agentDir: cwd, modelRuntime: runtime,
      model: runtime.getModel("synthetic-queue", "offline-queue"), settingsManager,
      sessionManager: sdk.SessionManager.inMemory(cwd), resourceLoader, noTools: true,
    }));
    try {
      await session.prompt("原始要求");
      if (scenario === "withdrawal-after-pickup") {
        assert.equal(requests.length, 1);
        assert.deepEqual(rebound, []);
        assert.deepEqual(picked, [[first.input_id, "follow_up"]]);
        assert.match(extension.getFailure()?.message ?? "", /未通过/);
        return;
      }
      const expected = scenario === "priority-before-pickup" ? [second, first] : [first, second];
      assert.deepEqual(picked.map(([id]) => id), expected.map(item => item.input_id));
      assert.equal(picked[0][1], scenario === "priority-before-pickup" ? "steer" : "follow_up");
      assert.deepEqual(consumed, expected.map(item => item.input_id));
      assert.deepEqual(completed, consumed);
      assert.deepEqual(rebound, consumed);
      assert.equal(extension.getFailure(), undefined);
      assert.equal(requests.length, 3);
      const finalUsers = requests[2].messages.filter(message => message.role === "user").map(message => JSON.stringify(message.content));
      for (const item of expected) {
        assert.equal(finalUsers.filter(content => content.includes(item.message) && content.includes(`已核对引用 ${item.input_id}`)).length, 1);
      }
      assert.ok(JSON.stringify(requests[1]).includes(expected[0].message));
      assert.ok(!JSON.stringify(requests[1]).includes(expected[1].message));
    } finally {
      session.dispose();
    }
  });
}
