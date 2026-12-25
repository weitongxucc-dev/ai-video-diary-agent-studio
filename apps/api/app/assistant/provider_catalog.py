"""Provider connection facts shared by settings validation and Pi runtime.

Connection endpoints, auth semantics and protocol facts stay here as business
facts. Model names and directories are no longer duplicated in this module:
they are derived from the pinned Pi catalog in ``pi_model_catalog``.
"""

from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    base_url: str
    auth: str
    protocol: str
    usage: str
    cost: str
    recoverable_error: str = "missing_key_or_endpoint"
    usage_fields: tuple[str, ...] = ("provider", "model", "input", "output", "cacheRead", "cacheWrite", "totalTokens", "latency_ms", "estimated_cost")
    secret_redaction: bool = True

    @property
    def default_model(self) -> str:
        """The first Pi catalog model for this provider, or "" when the
        provider is a local runtime, aggregator or custom slot without a
        built-in directory. No invented preset survives here."""
        return pi_default_model(self.id)


PROVIDER_CATALOG = {
    "minimax": ProviderSpec("minimax", "https://api.minimax.cn/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown", "missing_key_or_endpoint", ("provider", "model", "input", "output", "cacheRead", "cacheWrite", "totalTokens", "latency_ms", "estimated_cost"), True),
    "deepseek": ProviderSpec("deepseek", "https://api.deepseek.com", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown", "missing_key_or_endpoint", ("provider", "model", "input", "output", "cacheRead", "cacheWrite", "totalTokens", "latency_ms", "estimated_cost"), True),
    "openai": ProviderSpec("openai", "https://api.openai.com/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "openrouter": ProviderSpec("openrouter", "https://openrouter.ai/api/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "gemini": ProviderSpec("gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "anthropic": ProviderSpec("anthropic", "https://api.anthropic.com/v1", "api_key", "anthropic_messages", "provider_or_unknown", "sdk_estimate_or_unknown", "missing_key_or_endpoint"),
    "moonshot": ProviderSpec("moonshot", "https://api.moonshot.cn/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "qwen": ProviderSpec("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "zhipu": ProviderSpec("zhipu", "https://open.bigmodel.cn/api/paas/v4", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "baichuan": ProviderSpec("baichuan", "https://api.baichuan-ai.com/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "hunyuan": ProviderSpec("hunyuan", "https://api.hunyuan.cloud.tencent.com/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "siliconflow": ProviderSpec("siliconflow", "https://api.siliconflow.cn/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "mistral": ProviderSpec("mistral", "https://api.mistral.ai/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "groq": ProviderSpec("groq", "https://api.groq.com/openai/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "together": ProviderSpec("together", "https://api.together.xyz/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "fireworks": ProviderSpec("fireworks", "https://api.fireworks.ai/inference/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "xai": ProviderSpec("xai", "https://api.x.ai/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "cohere": ProviderSpec("cohere", "https://api.cohere.com/compatibility/v1", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "perplexity": ProviderSpec("perplexity", "https://api.perplexity.ai", "api_key", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
    "ollama": ProviderSpec("ollama", "http://127.0.0.1:11434/v1", "optional", "openai_compatible", "provider_or_unknown", "unknown", "local_endpoint_unavailable"),
    "lmstudio": ProviderSpec("lmstudio", "http://127.0.0.1:1234/v1", "optional", "openai_compatible", "provider_or_unknown", "unknown", "local_endpoint_unavailable"),
    "custom": ProviderSpec("custom", "", "optional", "openai_compatible", "provider_or_unknown", "sdk_estimate_or_unknown"),
}

# Provider group that gates turn behavior. This is the single source for the
# host-side gating that used to scatter literal provider names across callers.
LEGACY_CLOUD_PROVIDERS = frozenset({"deepseek", "minimax"})


def provider_spec(provider: str) -> ProviderSpec:
    return PROVIDER_CATALOG.get((provider or "").strip().lower(), PROVIDER_CATALOG["custom"])


def allows_anonymous_local(provider: str, base_url: str) -> bool:
    if provider not in {"lmstudio", "ollama"}:
        return False
    try:
        endpoint = urlsplit(base_url)
    except ValueError:
        return False
    return (endpoint.scheme in {"http", "https"} and endpoint.hostname in {"localhost", "127.0.0.1", "::1"}
            and endpoint.username is None and endpoint.password is None)


@lru_cache(maxsize=1)
def _pi_directory() -> dict[str, dict[str, object]]:
    from app.assistant.pi_model_catalog import provider_directory

    return provider_directory()


# Established settings defaults, kept as product configuration rather than
# "first Pi model wins". A flagship is allowed only for a provider whose model
# directory is Pi-sourced; providers without a Pi directory (aggregators,
# local runtimes, the manual custom slot and built-in starters whose backend
# has no Pi models) have no hidden default and must be filled in manually.
_DEFAULT_MODEL_FLAGSHIPS = {
    "minimax": "MiniMax-M3",
    "deepseek": "deepseek-flash",
    "openai": "gpt-6.3-astra",
    "openrouter": "openai/gpt-6.3-astra",
    "gemini": "gemini-2.5-pro",
    "anthropic": "claude-opus-4-6",
    "moonshot": "kimi-k3.1-pro",
    "mistral": "mistral-large-4",
    "groq": "openai/gpt-oss-120b",
    "together": "deepseek-ai/DeepSeek-V4.1-Flash",
    "fireworks": "accounts/fireworks/models/qwen4-max",
    "xai": "grok-4.7",
}


def pi_default_model(provider: str) -> str:
    models = _pi_directory().get(provider, {}).get("models", [])
    flagship = _DEFAULT_MODEL_FLAGSHIPS.get(provider)
    if flagship:
        if flagship in models:
            return flagship
        if not models:
            return flagship
    return models[0] if models else ""


def provider_contract(provider: str) -> dict[str, object]:
    spec = provider_spec(provider)
    return {"provider": spec.id, "protocol": spec.protocol, "base_url": spec.base_url,
            "default_model": spec.default_model, "auth": spec.auth,
            "recoverable_error": spec.recoverable_error, "usage_fields": list(spec.usage_fields),
            "secret_redaction": spec.secret_redaction}


def provider_catalog_for_settings() -> tuple[dict[str, object], ...]:
    directory = _pi_directory()
    return tuple({"id": spec.id, "base_url": spec.base_url, "default_model": spec.default_model,
                  "auth": spec.auth, "protocol": spec.protocol, "usage": spec.usage, "cost": spec.cost,
                  "recoverable_error": spec.recoverable_error, "usage_fields": list(spec.usage_fields),
                  "secret_redaction": spec.secret_redaction,
                  "models": directory.get(spec.id, {}).get("models", [])}
                 for spec in PROVIDER_CATALOG.values())
