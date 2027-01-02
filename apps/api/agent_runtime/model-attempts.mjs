import { createHash } from "node:crypto";

const tokenComponents = ["input", "output", "cacheRead", "cacheWrite"];
const tokenFields = [...tokenComponents, "totalTokens"];
const isTokenCount = value => Number.isSafeInteger(value) && value >= 0;

export function measuredTokens(usage) {
  const pairs = tokenFields.filter(key => isTokenCount(usage?.[key]))
    .map(key => [key, usage[key]]);
  return pairs.some(([, value]) => value > 0) ? Object.fromEntries(pairs) : null;
}

export function catalogEstimate(sdkUsage, reportedUsage) {
  const cost = sdkUsage?.cost;
  if (!Number.isFinite(cost?.total) || cost.total <= 0 || cost.totalFromProvider === true) return null;
  const reported = measuredTokens(reportedUsage);
  const priced = measuredTokens(sdkUsage);
  if (!reported || !priced || reported.input === undefined || reported.output === undefined) return null;
  // The SDK can fill missing counters with zero or price a different cache split.
  // Omitted cache counters only balance when all tokens are already accounted for.
  const count = tokenComponents.reduce((sum, key) => sum + (reported[key] ?? 0), 0);
  if (count !== reported.totalTokens || count !== priced.totalTokens) return null;
  return tokenComponents.every(key => (reported[key] ?? 0) === (priced[key] ?? 0)) ? cost.total : null;
}

// Provider usage chunks update cumulative counters. Keep the inclusive prompt
// count until the cache split arrives, so later chunks can revise the input.
function providerCounters(api, chunk) {
  if (api === "anthropic-messages") {
    const usage = chunk.message?.usage ?? chunk.usage;
    if (usage) return {
      input: usage.input_tokens,
      output: usage.output_tokens,
      cacheRead: usage.cache_read_input_tokens,
      cacheWrite: usage.cache_creation_input_tokens,
    };
  }
  if (api === "openai-completions") {
    const usage = chunk.usage ?? chunk.choices?.[0]?.usage;
    if (usage) return {
      prompt: usage.prompt_tokens,
      output: usage.completion_tokens,
      cacheRead: usage.prompt_tokens_details?.cached_tokens ?? usage.prompt_cache_hit_tokens ?? usage.cached_tokens,
      cacheWrite: usage.prompt_tokens_details?.cache_write_tokens,
      totalTokens: usage.total_tokens,
    };
  }
  return null;
}

function normalizeProviderCounters(counters, completedAnthropic = false) {
  const {prompt, ...usage} = counters;
  if (prompt !== undefined) usage.input = prompt - (usage.cacheRead ?? 0) - (usage.cacheWrite ?? 0);
  // Native Anthropic has no total field. Derive it only when the complete
  // stream reported every component, including explicit zeroes.
  if (completedAnthropic && tokenComponents.every(key => isTokenCount(usage[key])))
    usage.totalTokens = tokenComponents.reduce((sum, key) => sum + usage[key], 0);
  return measuredTokens(usage);
}

function positiveInteger(value) {
  return Number.isSafeInteger(value) && value > 0 ? value : null;
}

function outputLimit(init) {
  // Pi's pinned OpenAI-compatible transport serializes the final request here.
  // A generic SDK model default is not evidence of a limit sent to the provider.
  if (typeof init?.body !== "string") return null;
  let payload;
  try {
    payload = JSON.parse(init.body);
  } catch (error) {
    if (!(error instanceof SyntaxError)) throw error;
    return null;
  }
  const limits = [payload?.max_tokens, payload?.max_completion_tokens].filter(value => value !== undefined);
  return limits.length && limits.every(value => positiveInteger(value) !== null) ? Math.max(...limits) : null;
}

function promptSections(body) {
  if (typeof body !== "string") return null;
  let payload;
  try { payload = JSON.parse(body); }
  catch (error) {
    if (!(error instanceof SyntaxError)) throw error;
    return null;
  }
  const messages = payload?.messages ?? payload?.input ?? payload?.contents;
  if (!Array.isArray(messages)) return null;
  const size = value => Buffer.byteLength(JSON.stringify(value), "utf8");
  const sections = {system:0, tools:0, history:0, tool_results:0, current_input:0};
  for (const system of [payload.system, payload.instructions, payload.systemInstruction]) {
    if (system != null) sections.system += size(system);
  }
  if (payload.tools != null) sections.tools = size(payload.tools);
  const toolResult = message => ["tool", "function"].includes(message?.role)
    || ["tool_result", "function_call_output"].includes(message?.type) || message?.functionResponse != null;
  const current = messages.findLastIndex(message => message?.role === "user" && !toolResult(message)
    && !(Array.isArray(message.content ?? message.parts) && (message.content ?? message.parts).every(toolResult)));
  for (const [index, message] of messages.entries()) {
    if (["system", "developer"].includes(message?.role)) sections.system += size(message);
    else if (toolResult(message)) sections.tool_results += size(message);
    else {
      const section = index === current ? "current_input" : "history";
      sections[section] += size(message);
      const blocks = message?.content ?? message?.parts;
      for (const block of Array.isArray(blocks) ? blocks : []) {
        if (!toolResult(block)) continue;
        const bytes = size(block);
        sections[section] -= bytes;
        sections.tool_results += bytes;
      }
    }
  }
  return sections;
}

// Instrument only this invocation's ModelRuntime. Each logical stream owns its
// transport retries and final receipt, including parallel SDK summary calls.
export function modelAttempts(invocationId, provider, publish = () => {}, connectionOrigin, reserve) {
  const hasConnectionOrigin = provider && (connectionOrigin === "default" || connectionOrigin === "extra");
  const rows = [];
  let sequence = 0;
  function instrument(runtime, contextWindowFor) {
    const track = streamModel => (model, context, options = {}) => {
      const target = new URL(model.baseUrl);
      const addressDigest = createHash("sha256").update(target.origin + target.pathname.replace(/\/+$/, "")).digest("hex").slice(0, 20);
      const connection = hasConnectionOrigin ? `${connectionOrigin}:${provider}:${addressDigest}` : addressDigest;
      const transport = options.fetch ?? globalThis.fetch;
      let current;
      let counters;
      let anthropicStopped = false;
      let retryAllowed = false;
      let requested = false;
      let denied = false;
      const stream = streamModel(model, context, {...options,
        fetch: async (request, init) => {
          // Without an explicit retryable rejection the provider may already
          // have accepted a paid request. Preserve its sole attempt for lookup.
          if (requested && !retryAllowed) throw new Error("上次模型请求缺少可重试的拒绝回执，未自动重发。");
          requested = true;
          retryAllowed = false;
          const identity = {id: `${invocationId}:${++sequence}`, provider, model: model.id,
            connection, retry_of: current?.id ?? null};
          const sections = promptSections(init?.body);
          if (reserve) {
            const signals = [options.signal, init?.signal, request?.signal].filter(Boolean);
            const signal = signals.length > 1 ? AbortSignal.any(signals) : signals[0];
            const allowed = !signal?.aborted && await reserve({attempt: identity,
              // UTF-8 bytes conservatively cover short tokens, tool schemas,
              // non-Latin content and history. Include chat framing overhead.
              estimated_input: sections ? Object.values(sections).reduce((sum, bytes) => sum + bytes, 256) : null,
              context_window: positiveInteger(contextWindowFor?.(model)), max_output: outputLimit(init)}, signal);
            if (allowed !== true || signal?.aborted) {
              denied = true;
              throw new Error("模型请求未提交。");
            }
          }
          const now = Date.now();
          counters = null;
          anthropicStopped = false;
          current = {...identity, started_at_ms: now, status: "unknown",
            response_model: null, latency_ms: null, first_text_ms: null, provider_usage: null,
            estimated_usd: null, http_status: null, prompt_sections_bytes: sections};
          rows.push(current);
          publish(current);
          const attempt = current;
          try {
            // Fetch can otherwise follow a 307/308 and resend the paid POST
            // inside one transport call without another reservation.
            const response = await transport(request, reserve ? {...init, redirect: "error"} : init);
            attempt.http_status = response.status;
            attempt.provider_request_id = response.headers.get("x-request-id") ?? response.headers.get("request-id");
            if (!response.ok) {
              retryAllowed = response.status === 429 || response.headers.get("x-should-retry") === "true";
              attempt.status = "failed";
              attempt.latency_ms = Date.now() - now;
            }
            publish(attempt);
            return response;
          } catch (error) {
            attempt.status = options.signal?.aborted ? "interrupted" : "failed";
            attempt.latency_ms = Date.now() - now;
            publish(attempt);
            throw error;
          }
        },
        onProviderStreamEvent: async (chunk, actualModel) => {
          if (current && chunk && typeof chunk === "object") {
            if (model.api === "anthropic-messages" && chunk.type === "message_stop") anthropicStopped = true;
            const declared = model.api === "openai-completions" ? chunk.model : chunk.message?.model;
            const firstModel = current.response_model === null && typeof declared === "string";
            if (firstModel) current.response_model = declared;
            const delta = model.api === "openai-completions" ? chunk.choices?.[0]?.delta?.content : chunk.delta?.text;
            const firstText = current.first_text_ms === null && typeof delta === "string" && delta.length > 0;
            if (firstText) current.first_text_ms = Date.now() - current.started_at_ms;
            const reported = providerCounters(model.api, chunk);
            if (reported) for (const [key, value] of Object.entries(reported)) {
              if (isTokenCount(value)) (counters ??= {})[key] = value;
            }
            const tokens = counters ? normalizeProviderCounters(counters) : null;
            const usageChanged = tokenFields.some(key => tokens?.[key] !== current.provider_usage?.[key]);
            if (usageChanged) current.provider_usage = tokens;
            if (firstModel || firstText || usageChanged) publish(current, tokens ? "provider" : undefined);
          }
          await options.onProviderStreamEvent?.(chunk, actualModel);
        },
      });
      void stream.result().then(message => {
        if (!current || denied) return;
        const reason = message.stopReason;
        const succeeded = ["stop","toolUse","length"].includes(reason);
        current.latency_ms ??= Date.now() - current.started_at_ms;
        current.response_model ??= message.responseModel ?? null;
        // Pi's terminal usage may describe only the last chunk and contain
        // defaults for missing counters. It is a fallback when no raw usage arrived.
        if (!counters) current.provider_usage = measuredTokens(message.usage);
        else if (succeeded && anthropicStopped) current.provider_usage = normalizeProviderCounters(counters, true);
        current.estimated_usd = catalogEstimate(message.usage, current.provider_usage);
        if (reason === "aborted") current.status = "interrupted";
        else if (reason === "error") current.status = current.http_status >= 200 && current.http_status < 300 ? "interrupted" : "failed";
        else if (succeeded) current.status = "succeeded";
        publish(current, counters && current.provider_usage ? "provider" : undefined);
      }, () => {
        if (current && current.status === "unknown") {
          current.status = "interrupted";
          publish(current, counters && current.provider_usage ? "provider" : undefined);
        }
      });
      return stream;
    };
    runtime.streamSimple = track(runtime.streamSimple.bind(runtime));
    if (reserve && typeof runtime.stream === "function") runtime.stream = track(runtime.stream.bind(runtime));
  }
  return {instrument, rows};
}
