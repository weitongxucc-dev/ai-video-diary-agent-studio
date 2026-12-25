import pytest

from _pi_snapshot_fixture import fixed_snapshot
from app.assistant import pi_model_catalog, provider_catalog
from app.assistant.provider_catalog import (
    PROVIDER_CATALOG,
    provider_catalog_for_settings,
    provider_contract,
    provider_spec,
)
from app.assistant.runtime_configuration import _configured_model
from app.assistant.failures import AssistantUnavailable, FAILURE_KEY_REJECTED, _classify_output
from app.config import Settings


@pytest.fixture(autouse=True)
def offline_pi_snapshot(monkeypatch):
    monkeypatch.setattr(pi_model_catalog, "model_catalog", lambda: fixed_snapshot())
    provider_catalog._pi_directory.cache_clear()
    yield
    provider_catalog._pi_directory.cache_clear()


def test_catalog_covers_openai_compatible_provider_presets_without_prices():
    expected = {"minimax", "deepseek", "openai", "openrouter", "gemini", "anthropic", "moonshot", "qwen", "zhipu", "baichuan", "hunyuan", "siliconflow", "mistral", "groq", "together", "fireworks", "xai", "cohere", "perplexity", "ollama", "lmstudio", "custom"}
    assert set(PROVIDER_CATALOG) == expected
    rows = provider_catalog_for_settings()
    assert all(row["usage"] == "provider_or_unknown" for row in rows)
    assert {row["protocol"] for row in rows} == {"openai_compatible", "anthropic_messages"}
    assert all("price" not in row and "amount" not in row for row in provider_catalog_for_settings())
    assert provider_spec("unknown-provider").id == "custom"


def test_settings_defaults_follow_the_same_catalog_shape():
    assert Settings(llm_provider="openai").effective_llm_base_url == "https://api.openai.com/v1"
    assert Settings(llm_provider="openai").effective_llm_model == "gpt-6.3-astra"
    assert Settings(llm_provider="gemini").effective_llm_base_url.endswith("/v1beta/openai")
    assert Settings(llm_provider="ollama").effective_llm_model == ""
    for provider in ("qwen", "zhipu", "baichuan", "hunyuan", "siliconflow", "cohere", "perplexity"):
        assert Settings(llm_provider=provider).effective_llm_model == "", (
            f"{provider} has no Pi directory and must not expose a hidden default model"
        )


def test_every_builtin_cloud_default_is_priced_by_the_default_budget_policy():
    from app.assistant.model_budget import ModelAdmission

    priced_providers = (
        "minimax", "deepseek", "openai", "openrouter", "gemini", "anthropic",
        "moonshot", "mistral", "groq", "together", "fireworks", "xai",
    )
    for provider in priced_providers:
        admission = ModelAdmission.from_settings(Settings(llm_provider=provider))
        assert admission.rate is not None, (
            f"{provider} default {admission.model!r} is not priced by the default budget policy"
        )


def test_providers_without_a_pi_directory_have_no_hidden_default_or_rate():
    from app.assistant.model_budget import ModelAdmission

    for provider in ("qwen", "zhipu", "baichuan", "hunyuan", "siliconflow", "cohere", "perplexity"):
        settings = Settings(llm_provider=provider)
        assert settings.effective_llm_model == ""
        admission = ModelAdmission.from_settings(settings)
        assert admission.model == "" and admission.rate is None


def test_default_budget_rates_are_generated_from_pinned_pi_cost():
    import json

    from app.config import default_llm_goal_budget

    rates = json.loads(default_llm_goal_budget())["rates"]
    by_key = {(row["provider"], row["model"], row["base_url"]): row for row in rates}
    chat_latest = by_key[("openai", "chat-latest", "https://api.openai.com/v1")]
    assert chat_latest["input_micros_per_million"] == 5_000_000
    assert chat_latest["output_micros_per_million"] == 30_000_000
    deepseek_flash = by_key[("deepseek", "deepseek-flash", "https://api.deepseek.com")]
    assert deepseek_flash["input_micros_per_million"] == 300_000
    assert deepseek_flash["output_micros_per_million"] == 1_200_000


def test_configured_model_requires_keys_only_for_keyed_providers():
    try:
        _configured_model(Settings(llm_provider="openai", llm_model="gpt-6.3-astra", llm_base_url="https://api.openai.com/v1"))
    except Exception as exc:
        assert "API Key" in str(exc)
    else:
        raise AssertionError("OpenAI without a key must remain recoverably unavailable")
    assert _configured_model(Settings(llm_provider="ollama", llm_model="qwen3:8b", llm_base_url="http://127.0.0.1:11434/v1"))[1] == "qwen3:8b"
    assert _configured_model(Settings(llm_provider="lmstudio", llm_model="loaded-model", llm_base_url="http://127.0.0.1:1234/v1"))[1] == "loaded-model"
    assert _configured_model(Settings(llm_provider="custom", llm_model="fixture", llm_base_url="https://provider.example/v1"))[1] == "fixture"


def test_native_protocol_is_catalogued_but_not_sent_through_openai_bridge():
    assert provider_spec("anthropic").protocol == "anthropic_messages"
    assert _configured_model(Settings(llm_provider="anthropic", llm_model="claude-sonnet-4-5",
                                     llm_base_url="https://api.anthropic.com/v1", llm_api_key="fixture"))[1] == "claude-sonnet-4-5"


def test_remote_lmstudio_does_not_use_the_loopback_auth_exception():
    settings = Settings(llm_provider="lmstudio", llm_model="loaded-model", llm_base_url="https://example.test/v1")
    assert not settings.llm_configured
    with pytest.raises(AssistantUnavailable, match="API Key"):
        _configured_model(settings)


def test_every_provider_has_adapter_contract_for_errors_usage_and_redaction():
    fields = {"provider", "model", "input", "output", "cacheRead", "cacheWrite", "totalTokens", "latency_ms", "estimated_cost"}
    for provider in PROVIDER_CATALOG:
        contract = provider_contract(provider)
        assert contract["protocol"] in {"openai_compatible", "anthropic_messages"}
        assert contract["auth"] in {"api_key", "optional"}
        assert fields.issubset(set(contract["usage_fields"]))
        assert contract["secret_redaction"] is True
        assert isinstance(contract["recoverable_error"], str) and contract["recoverable_error"]
    assert provider_contract("anthropic")["recoverable_error"] == "missing_key_or_endpoint"
    assert provider_contract("ollama")["recoverable_error"] == "local_endpoint_unavailable"


def test_anthropic_auth_failure_uses_existing_recoverable_error_class():
    assert _classify_output('{"type":"message_end","message":{"role":"assistant","stopReason":"error","errorMessage":"401 authentication_error"}}') == FAILURE_KEY_REJECTED
