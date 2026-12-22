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

// Instrument only this invocation's ModelRuntime. Each logical stream owns its
// transport retries and final receipt, including parallel SDK summary calls.
export function modelAttempts(invocationId, provider, publish = () => {}, connectionOrigin) {
  const hasConnectionOrigin = provider && (connectionOrigin === "default" || connectionOrigin === "extra");
  const rows = [];
  function instrument(runtime) {
    const streamSimple = runtime.streamSimple.bind(runtime);
    runtime.streamSimple = (model, context, options = {}) => {
      const target = new URL(model.baseUrl);
      const addressDigest = createHash("sha256").update(target.origin + target.pathname.replace(/\/+$/, "")).digest("hex").slice(0, 20);
      const connection = hasConnectionOrigin ? `${connectionOrigin}:${provider}:${addressDigest}` : addressDigest;
      const transport = options.fetch ?? globalThis.fetch;
      let current;
      let counters;
      let anthropicStopped = false;
      let retryAllowed = false;
      const stream = streamSimple(model, context, {...options,
        fetch: async (request, init) => {
          // Without an explicit retryable rejection the provider may already
          // have accepted a paid request. Preserve its sole attempt for lookup.
          if (current && !retryAllowed) throw new Error("上次模型请求缺少可重试的拒绝回执，未自动重发。");
          retryAllowed = false;
          const now = Date.now();
          const previous = current;
          counters = null;
          anthropicStopped = false;
          current = {id: `${invocationId}:${rows.length + 1}`, provider, model: model.id,
            connection, started_at_ms: now, retry_of: previous?.id ?? null, status: "unknown",
            response_model: null, latency_ms: null, first_text_ms: null, provider_usage: null,
            estimated_usd: null, http_status: null};
          rows.push(current);
          publish(current);
          const attempt = current;
          try {
            const response = await transport(request, init);
            attempt.http_status = response.status;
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
            if (firstModel || firstText || usageChanged) publish(current);
          }
          await options.onProviderStreamEvent?.(chunk, actualModel);
        },
      });
      void stream.result().then(message => {
        if (!current) return;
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
        publish(current);
      }, () => {
        if (current && current.status === "unknown") {
          current.status = "interrupted";
          publish(current);
        }
      });
      return stream;
    };
  }
  return {instrument, rows};
}
