import { createHash } from "node:crypto";

const tokenFields = ["input", "output", "cacheRead", "cacheWrite", "totalTokens"];
export function measuredTokens(usage) {
  const pairs = tokenFields.filter(key => Number.isSafeInteger(usage?.[key]) && usage[key] >= 0)
    .map(key => [key, usage[key]]);
  return pairs.some(([, value]) => value > 0) ? Object.fromEntries(pairs) : null;
}

// Instrument only this invocation's ModelRuntime. Each logical stream owns its
// transport retries and final receipt, including parallel SDK summary calls.
export function modelAttempts(invocationId, provider, publish = () => {}) {
  const rows = [];
  function instrument(runtime) {
    const streamSimple = runtime.streamSimple.bind(runtime);
    runtime.streamSimple = (model, context, options = {}) => {
      const target = new URL(model.baseUrl);
      const connection = createHash("sha256").update(target.origin + target.pathname.replace(/\/+$/, "")).digest("hex").slice(0, 20);
      const transport = options.fetch ?? globalThis.fetch;
      let current;
      const stream = streamSimple(model, context, {...options,
        fetch: async (request, init) => {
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
              attempt.status = "failed";
              attempt.latency_ms = Date.now() - now;
              publish(attempt);
            }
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
            if (typeof declared === "string") current.response_model ??= declared;
            const delta = model.api === "openai-completions" ? chunk.choices?.[0]?.delta?.content : chunk.delta?.text;
            if (typeof delta === "string" && delta.length && current.first_text_ms === null)
              current.first_text_ms = Date.now() - current.started_at_ms;
          }
          await options.onProviderStreamEvent?.(chunk, actualModel);
        },
      });
      void stream.result().then(message => {
        if (!current) return;
        const reason = message.stopReason;
        current.latency_ms ??= Date.now() - current.started_at_ms;
        current.response_model ??= message.responseModel ?? null;
        current.provider_usage = measuredTokens(message.usage);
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
