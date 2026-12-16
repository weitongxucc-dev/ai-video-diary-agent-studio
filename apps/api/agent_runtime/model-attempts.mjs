import { createHash } from "node:crypto";

const tokenFields = ["input", "output", "cacheRead", "cacheWrite", "totalTokens"];
export function measuredTokens(usage) {
  const pairs = tokenFields.filter(key => Number.isSafeInteger(usage?.[key]) && usage[key] >= 0)
    .map(key => [key, usage[key]]);
  return pairs.some(([, value]) => value > 0) ? Object.fromEntries(pairs) : null;
}

// Provider chunks can arrive before Pi settles the stream. Keep only the
// reported counters so a host interruption cannot erase the last receipt.
function streamingTokens(api, chunk, previous) {
  if (api === "anthropic-messages") {
    const usage = chunk.message?.usage ?? chunk.usage;
    if (!usage) return null;
    return measuredTokens({...previous,
      input: usage.input_tokens ?? previous?.input,
      output: usage.output_tokens ?? previous?.output,
      cacheRead: usage.cache_read_input_tokens ?? previous?.cacheRead,
      cacheWrite: usage.cache_creation_input_tokens ?? previous?.cacheWrite,
    });
  }
  if (api !== "openai-completions") return null;
  const usage = chunk.usage ?? chunk.choices?.[0]?.usage;
  if (!usage) return null;
  const cacheRead = usage.prompt_tokens_details?.cached_tokens ?? usage.prompt_cache_hit_tokens ?? usage.cached_tokens;
  const cacheWrite = usage.prompt_tokens_details?.cache_write_tokens;
  // OpenAI-compatible prompt totals include cache hits and cache writes.
  const read = cacheRead ?? previous?.cacheRead;
  const write = cacheWrite ?? previous?.cacheWrite;
  return measuredTokens({
    input: Number.isSafeInteger(usage.prompt_tokens)
      ? usage.prompt_tokens - (read ?? 0) - (write ?? 0) : previous?.input,
    output: usage.completion_tokens ?? previous?.output,
    cacheRead: read, cacheWrite: write,
    totalTokens: usage.total_tokens ?? previous?.totalTokens,
  });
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
      let retryAllowed = false;
      const stream = streamSimple(model, context, {...options,
        fetch: async (request, init) => {
          // Without an explicit retryable rejection the provider may already
          // have accepted a paid request. Preserve its sole attempt for lookup.
          if (current && !retryAllowed) throw new Error("上次模型请求缺少可重试的拒绝回执，未自动重发。");
          retryAllowed = false;
          const now = Date.now();
          const previous = current;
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
            const declared = model.api === "openai-completions" ? chunk.model : chunk.message?.model;
            const firstModel = current.response_model === null && typeof declared === "string";
            if (firstModel) current.response_model = declared;
            const delta = model.api === "openai-completions" ? chunk.choices?.[0]?.delta?.content : chunk.delta?.text;
            const firstText = current.first_text_ms === null && typeof delta === "string" && delta.length > 0;
            if (firstText) current.first_text_ms = Date.now() - current.started_at_ms;
            const tokens = streamingTokens(model.api, chunk, current.provider_usage);
            const usageChanged = tokens && tokenFields.some(key => tokens[key] !== current.provider_usage?.[key]);
            if (usageChanged) current.provider_usage = tokens;
            if (firstModel || firstText || usageChanged) publish(current);
          }
          await options.onProviderStreamEvent?.(chunk, actualModel);
        },
      });
      void stream.result().then(message => {
        if (!current) return;
        const reason = message.stopReason;
        current.latency_ms ??= Date.now() - current.started_at_ms;
        current.response_model ??= message.responseModel ?? null;
        // A stream callback may interrupt after the provider sent its latest
        // usage, before Pi applied that chunk to the terminal message.
        const finalUsage = measuredTokens(message.usage);
        if (reason !== "aborted" && reason !== "error") current.provider_usage = finalUsage ?? current.provider_usage;
        else current.provider_usage ??= finalUsage;
        const cost = message.usage?.cost;
        if (Number.isFinite(cost?.total) && cost.total > 0 && cost.totalFromProvider !== true)
          current.estimated_usd = cost.total;
        if (reason === "aborted") current.status = "interrupted";
        else if (reason === "error") current.status = current.http_status >= 200 && current.http_status < 300 ? "interrupted" : "failed";
        else if (["stop","toolUse","length"].includes(reason)) current.status = "succeeded";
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
