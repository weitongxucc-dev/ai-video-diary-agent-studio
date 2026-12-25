from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from _pi_snapshot_fixture import fixed_snapshot
from app.assistant import pi_model_catalog
from app.assistant.pi_model_catalog import PiCompletionError, model_metadata, pi_complete


@pytest.mark.parametrize(
    ("provider", "base_url", "model", "levels"),
    [
        ("deepseek", "https://api.deepseek.com", "deepseek-flash", ["off", "low", "high", "max"]),
        ("openrouter", "https://openrouter.ai/api/v1", "openai/gpt-6.3-astra", ["low", "medium", "high", "xhigh", "max"]),
        ("anthropic", "https://api.anthropic.com/v1", "claude-opus-4-6", ["off", "minimal", "low", "medium", "high", "max"]),
        ("groq", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b", ["low", "medium", "high"]),
    ],
)
def test_model_metadata_mirrors_session_binding_for_bindable_builtins(provider, base_url, model, levels):
    metadata = model_metadata(provider, base_url, model, snapshot=fixed_snapshot())
    assert metadata["name"], f"{provider} {model} should resolve a Pi display name"
    assert metadata["thinking_levels"] == levels


@pytest.mark.parametrize(
    ("provider", "base_url", "model"),
    [
        ("minimax", "https://api.minimax.cn/v1", "MiniMax-M3"),
        ("gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.5-pro"),
        ("mistral", "https://api.mistral.ai/v1", "mistral-large-4"),
        ("together", "https://api.together.xyz/v1", "deepseek-ai/DeepSeek-V4.1-Flash"),
        ("openai", "https://api.openai.com/v1", "gpt-6.3-astra"),
        ("moonshot", "https://api.moonshot.cn/v1", "kimi-k3.1-pro"),
        ("fireworks", "https://api.fireworks.ai/inference/v1", "accounts/fireworks/models/qwen4-max"),
        ("xai", "https://api.x.ai/v1", "grok-4.7"),
    ],
)
def test_model_metadata_never_exposes_unbindable_thinking_levels(provider, base_url, model):
    metadata = model_metadata(provider, base_url, model, snapshot=fixed_snapshot())
    assert metadata["thinking_levels"] == [], (
        f"{provider} {model} must not advertise thinking levels the session cannot bind"
    )


def _mock_host(monkeypatch):
    monkeypatch.setattr(pi_model_catalog, "_pi_executable", lambda: "/synthetic/pi")
    monkeypatch.setattr(pi_model_catalog, "sdk_module", lambda _pi: Path("/synthetic/index.js"))
    monkeypatch.setattr(pi_model_catalog, "_node_executable", lambda _pi, _path: "/synthetic/node")


def _run_and_capture(monkeypatch, *, stdout):
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["input"] = kwargs["input"]
        captured["env"] = kwargs["env"]
        runtime_dir = Path(args[-1])
        captured["models_json"] = json.loads((runtime_dir / "models.json").read_text(encoding="utf-8"))
        captured["auth_json"] = (runtime_dir / "auth.json").read_text(encoding="utf-8")
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(pi_model_catalog.subprocess, "run", fake_run)
    return captured


def test_pi_complete_uses_openai_completions_with_max_tokens_compat(monkeypatch):
    _mock_host(monkeypatch)
    captured = _run_and_capture(monkeypatch, stdout=json.dumps({
        "id": "resp-1", "model": "test-model",
        "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }))

    envelope = pi_complete(
        provider="custom", base_url="https://proxy.example/v1", model="test-model",
        api_key="secret", system_prompt="sys", messages=({"role": "user", "content": "hi"},),
        temperature=0.2, max_tokens=128, sampling_params={"seed": 1},
    )

    models_json = captured["models_json"]
    provider_entry = models_json["providers"]["ai-video-diary"]
    assert provider_entry["api"] == "openai-completions"
    assert provider_entry["baseUrl"] == "https://proxy.example/v1"
    assert provider_entry["models"][0]["compat"] == {"maxTokensField": "max_tokens"}
    request = json.loads(captured["input"])
    assert request["runtimeProvider"] == "ai-video-diary"
    assert request["model"] == "test-model"
    assert request["toolChoice"] is None
    assert request["maxTokens"] == 128
    assert envelope["choices"][0]["message"]["content"] == "ok"


def test_pi_complete_maps_anthropic_transport_and_required_tool_choice(monkeypatch):
    _mock_host(monkeypatch)
    captured = _run_and_capture(monkeypatch, stdout=json.dumps({
        "id": "resp-1", "model": "claude-opus-4-6",
        "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }))

    pi_complete(
        provider="anthropic", base_url="https://api.anthropic.com/v1", model="claude-opus-4-6",
        api_key="secret", system_prompt="sys", messages=({"role": "user", "content": "hi"},),
        tools=({"name": "submit", "description": "", "parameters": {"type": "object"}},),
        tool_choice="required",
    )

    provider_entry = captured["models_json"]["providers"]["anthropic"]
    assert provider_entry["api"] == "anthropic-messages"
    assert provider_entry["baseUrl"] == "https://api.anthropic.com/v1"
    request = json.loads(captured["input"])
    assert request["runtimeProvider"] == "anthropic"
    assert request["toolChoice"] == "any"
    assert request["tools"][0]["name"] == "submit"


def test_pi_complete_maps_sdk_errors_to_pi_completion_error(monkeypatch):
    _mock_host(monkeypatch)
    _run_and_capture(monkeypatch, stdout=json.dumps({
        "error": {"message": "文字服务返回错误。", "httpStatus": 429},
    }))

    with pytest.raises(PiCompletionError) as exc_info:
        pi_complete(provider="custom", base_url="https://proxy.example/v1", model="m",
                    api_key="secret", messages=({"role": "user", "content": "hi"},))
    assert exc_info.value.http_status == 429
    assert "文字服务返回错误。" in str(exc_info.value)


def test_pi_complete_script_normalizes_usage_with_cache_tokens(tmp_path):
    node = subprocess.run(["node", "--version"], capture_output=True, text=True)
    if node.returncode != 0:
        pytest.skip("node runtime unavailable")

    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    sdk_module = tmp_path / "mock-sdk.mjs"
    sdk_module.write_text(
        """
import { writeFileSync } from "node:fs";
export const ModelRuntime = {
  create: async (config) => {
    let modelId = "";
    return {
      getModel: (provider, id) => {
        modelId = id;
        return {
          provider, id,
          api: provider === "anthropic" ? "anthropic-messages" : "openai-completions",
          baseUrl: provider === "anthropic" ? "https://api.anthropic.com/v1" : "https://example.com/v1",
        };
      },
      complete: async (target, context, options) => {
        writeFileSync(process.env.RECORDED_PATH, JSON.stringify({
          targetBaseUrl: target.baseUrl, toolChoice: options.toolChoice,
          maxTokens: options.maxTokens, context,
        }));
        return {
          stopReason: "stop",
          content: [{ type: "text", text: "你好" }],
          usage: { input: 60, output: 20, totalTokens: 120, cacheRead: 40, cacheWrite: 0 },
          responseId: "resp-1",
          responseModel: modelId,
        };
      },
      stream: async () => {},
    };
  },
};
""".strip(),
        encoding="utf-8",
    )
    catalog_script = Path(__file__).resolve().parents[1] / "agent_runtime" / "pi-model-catalog.mjs"
    request = {
        "runtimeProvider": "anthropic", "model": "claude-opus-4-6",
        "anonymousLocal": False, "systemPrompt": "sys",
        "messages": [{"role": "user", "content": "hi"}], "tools": [],
        "toolChoice": "any", "temperature": None, "maxTokens": 100, "samplingParams": None,
    }
    result = subprocess.run(
        ["node", "--input-type=module", "-e", pi_model_catalog._PI_COMPLETE_SCRIPT,
         str(sdk_module), str(catalog_script), str(runtime_dir)],
        input=json.dumps(request, ensure_ascii=False), capture_output=True, text=True, timeout=30,
        env={**os.environ, "RECORDED_PATH": str(tmp_path / "recorded.json")},
    )
    assert result.returncode == 0, result.stderr
    recorded = json.loads((tmp_path / "recorded.json").read_text(encoding="utf-8"))
    assert recorded["targetBaseUrl"] == "https://api.anthropic.com"
    assert recorded["toolChoice"] == "any"
    assert recorded["maxTokens"] == 100
    envelope = json.loads(result.stdout)
    usage = envelope["usage"]
    assert usage["prompt_tokens"] == 100
    assert usage["completion_tokens"] == 20
    assert usage["total_tokens"] == 120
    assert usage["prompt_tokens"] + usage["completion_tokens"] == usage["total_tokens"]
    assert usage["prompt_tokens_details"]["cached_tokens"] == 40
    assert envelope["choices"][0]["message"]["content"] == "你好"


def _session_binds_thinking_level(catalog_script, module, node, provider, configured, level):
    from app.assistant.runtime_checks import _node_executable, runtime_node_path  # noqa: F401

    code = """
import { pathToFileURL } from "node:url";
const { exactThinkingModel } = await import(pathToFileURL(process.argv[1]));
try {
  await exactThinkingModel(process.argv[2], process.argv[3], JSON.parse(process.argv[4]), process.argv[5]);
  process.stdout.write("ok");
} catch (error) {
  process.stdout.write("fail");
}
"""
    result = subprocess.run(
        [node, "--input-type=module", "-e", code.strip(), str(catalog_script), str(module),
         provider, json.dumps(configured), level],
        capture_output=True, text=True, timeout=30, cwd=catalog_script.parent,
        env={**os.environ, "PI_OFFLINE": "1"},
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip() == "ok"


def test_every_builtin_default_thinking_level_binds_in_the_session(tmp_path):
    """Hard cross-layer guarantee: a level the settings page advertises must be
    bindable by the session's exactThinkingModel, and an unadvertised level must
    be rejected there too."""
    node = subprocess.run(["node", "--version"], capture_output=True, text=True)
    if node.returncode != 0:
        pytest.skip("node runtime unavailable")
    from app.assistant.provider_catalog import provider_spec
    from app.assistant.runtime_checks import _pi_executable, sdk_module, _node_executable, runtime_node_path
    from app.assistant.runtime_paths import extension_path, runtime_bundle

    pi = _pi_executable()
    module = sdk_module(pi) if pi else None
    node_bin = _node_executable(pi, runtime_node_path(pi, os.environ.get("PATH", ""))) if module else None
    if not pi or not module or not node_bin:
        pytest.skip("Pi SDK unavailable")
    catalog_script = runtime_bundle(extension_path()) / "pi-model-catalog.mjs"
    snapshot = pi_model_catalog.model_catalog()
    if not snapshot:
        pytest.skip("Pi catalog unavailable")

    all_levels = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
    checked = 0
    for app_provider in pi_model_catalog._APP_PROVIDER_TO_PI:
        spec = provider_spec(app_provider)
        model = spec.default_model
        if not model:
            continue
        advertised = model_metadata(app_provider, spec.base_url, model, snapshot=snapshot)["thinking_levels"]
        api = "anthropic-messages" if app_provider == "anthropic" else "openai-completions"
        runtime_provider = "anthropic" if app_provider == "anthropic" else "ai-video-diary"
        configured = {"id": model, "api": api, "baseUrl": spec.base_url, "provider": runtime_provider}
        for level in advertised:
            assert _session_binds_thinking_level(catalog_script, module, node_bin, app_provider, configured, level), (
                f"{app_provider} {model} advertises {level!r} but the session cannot bind it"
            )
        unadvertised = next((level for level in all_levels if level not in advertised), None)
        if unadvertised is not None:
            assert not _session_binds_thinking_level(catalog_script, module, node_bin, app_provider, configured, unadvertised), (
                f"{app_provider} {model} does not advertise {unadvertised!r} but the session binds it"
            )
        checked += 1
    assert checked == len(pi_model_catalog._APP_PROVIDER_TO_PI)


def test_packaged_snapshot_resolution_and_lazy_budget(tmp_path, monkeypatch):
    """PyInstaller frozen builds resolve the bundled snapshot from _MEIPASS,
    never the workspace checkout, and an explicit LLM_GOAL_BUDGET is read
    without eagerly touching the snapshot file."""
    import sys
    import app.config as config_module
    from app.config import Settings, _build_default_llm_goal_budget, default_llm_goal_budget

    try:
        bundled = tmp_path / "scripts" / "fixtures"
        bundled.mkdir(parents=True)
        minimal = [{"provider": "deepseek", "api": "openai-completions",
                    "base_url": "https://api.deepseek.com", "id": "deepseek-flash",
                    "name": "DeepSeek Flash", "thinking_levels": [],
                    "cost": {"input": 0.3, "output": 1.2},
                    "context_window": 1000000}]
        (bundled / "pi-model-snapshot-1.10.0.json").write_text(json.dumps(minimal), encoding="utf-8")

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)

        assert pi_model_catalog.snapshot_path() == bundled / "pi-model-snapshot-1.10.0.json"
        budget = json.loads(_build_default_llm_goal_budget())
        assert budget["limit_micros"] == 5_000_000 and budget["limit_tokens"] == 1_500_000
        models = {rate["model"] for rate in budget["rates"]}
        assert "deepseek-flash" in models
        assert all(model.startswith("deepseek") for model in models)
        assert "gpt-6.3-astra" not in models
        assert next(rate for rate in budget["rates"] if rate["model"] == "deepseek-flash")[
            "input_micros_per_million"] == 300_000

        # An explicit LLM_GOAL_BUDGET must not read the (now missing) snapshot.
        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "missing"), raising=False)
        default_llm_goal_budget.cache_clear()
        build_calls = []

        def fake_build() -> str:
            build_calls.append(1)
            raise AssertionError("default budget generator must not run for an explicit LLM_GOAL_BUDGET")

        monkeypatch.setattr(config_module, "_build_default_llm_goal_budget", fake_build, raising=False)
        explicit = json.dumps({"currency": "USD", "limit_micros": 100, "rates": []})
        assert Settings.from_env({"LLM_GOAL_BUDGET": explicit}).llm_goal_budget == explicit
        assert build_calls == []

        # Without an explicit policy, the missing bundled snapshot fails closed.
        monkeypatch.setattr(config_module, "_build_default_llm_goal_budget",
                            _build_default_llm_goal_budget, raising=False)
        default_llm_goal_budget.cache_clear()
        with pytest.raises(FileNotFoundError):
            Settings.from_env({})
    finally:
        default_llm_goal_budget.cache_clear()


def test_pyinstaller_spec_bundles_pi_snapshot():
    spec = Path(__file__).resolve().parents[1] / "pyinstaller.spec"
    text = spec.read_text(encoding="utf-8")
    assert "pi-model-snapshot-1.10.0.json" in text
    assert "scripts/fixtures" in text
