"""Offline model metadata from the installed, pinned Pi release (not connection discovery)."""

from functools import lru_cache
import json
import logging
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock

from app.assistant.runtime_checks import _node_executable, _pi_executable, runtime_node_path, sdk_module
from app.assistant.runtime_paths import extension_path, runtime_bundle

_catalog_lock = Lock()
_log = logging.getLogger(__name__)

_SNAPSHOT_FILENAME = "pi-model-snapshot-1.10.0.json"


def snapshot_path() -> Path:
    """Resolve the pinned Pi catalog snapshot for this deployment mode."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "scripts" / "fixtures" / _SNAPSHOT_FILENAME
    return Path(__file__).resolve().parents[4] / "scripts" / "fixtures" / _SNAPSHOT_FILENAME


# Application provider ids that have a direct Pi catalog counterpart. The
# remaining app providers (aggregators, local runtimes and the manual custom
# slot) are connection starters without a Pi model directory: their model list
# stays user-entered instead of fabricating a stale, contradictory preset.
_APP_PROVIDER_TO_PI = {
    "minimax": "minimax",
    "deepseek": "deepseek",
    "openai": "openai",
    "openrouter": "openrouter",
    "gemini": "google",
    "anthropic": "anthropic",
    "moonshot": "moonshotai-cn",
    "mistral": "mistral",
    "groq": "groq",
    "together": "together",
    "fireworks": "fireworks",
    "xai": "xai",
}

# Legacy request model ids that a previously saved connection may still hold.
# Pi 1.10.0 does not expose these historical names, so each maps to its current
# catalog model for pricing; the price itself comes from that model's Pi cost.
_LEGACY_REQUEST_MODEL_ALIASES: dict[tuple[str, str], str] = {
    ("deepseek", "deepseek-chat"): "deepseek-flash",
    ("deepseek", "deepseek-reasoner"): "deepseek-v4-pro",
    ("deepseek", "deepseek-v4-flash"): "deepseek-flash",
    ("deepseek", "deepseek-v4.1-flash"): "deepseek-flash",
    ("minimax", "MiniMax-M2.5"): "MiniMax-M3",
    ("minimax", "MiniMax-Text-01"): "MiniMax-M3",
    ("gemini", "gemini-carbon"): "gemini-4-carbon",
    ("gemini", "gemini-neon"): "gemini-4-neon",
    ("gemini", "gemini-helium"): "gemini-4-hydrogen",
    ("anthropic", "claude-opus-5-6"): "claude-opus-5",
    ("anthropic", "claude-sonnet-5-6"): "claude-sonnet-5",
    ("anthropic", "claude-sonnet-4-5"): "claude-sonnet-4-6",
    ("moonshot", "kimi-k2-0905-preview"): "kimi-k2.6",
}

# Additional application base URLs that a previously saved connection may use.
# New connections use ``provider_spec(provider).base_url``; these aliases keep a
# rate for historical endpoints without inventing a second price source.
_APP_BASE_URL_ALIASES: dict[str, tuple[str, ...]] = {
    "deepseek": ("https://api.deepseek.com/v1",),
    "minimax": ("https://api.minimax.io/v1", "https://api.minimaxi.com/v1"),
}

@lru_cache(maxsize=2)
def _read_snapshot(node: str, module: Path, script: Path) -> dict:
    # This process receives only the selected installation path, not workspace
    # settings, credential environment variables or a user's agent directory.
    environment = {key: os.environ[key] for key in ("SYSTEMROOT",) if key in os.environ}
    environment["PI_OFFLINE"] = "1"
    result = subprocess.run(
        [node, "--input-type=module", "-e",
         'import {pathToFileURL} from "node:url"; '
         'const {staticChatModels} = await import(pathToFileURL(process.argv[1])); '
         'process.stdout.write(JSON.stringify(await staticChatModels(process.argv[2])));',
         str(script), str(module)], env=environment, cwd=script.parent,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=4, check=True,
    )
    entries = json.loads(result.stdout)
    if not entries:
        raise ValueError("Pi static model catalog is empty")
    return snapshot_from_entries(entries)


def snapshot_from_entries(entries: list[dict]) -> dict:
    """Build the ``(provider, api, endpoint, id)`` index shared by the live
    catalog and the pinned offline fixture."""
    return {(entry["provider"], entry["api"], endpoint, entry["id"]): entry
            for entry in entries for endpoint in (entry["base_url"], entry.get("base_url_alias")) if endpoint is not None}


def model_catalog() -> dict:
    pi = _pi_executable()
    module = sdk_module(pi) if pi else None
    node = _node_executable(pi, runtime_node_path(pi, os.environ.get("PATH", ""))) if module else None
    if not node or not module:
        return {}
    extension = extension_path().absolute()
    try:
        # Serialize cache misses. Catch load errors outside the cached function
        # so a subsequent request can recover at the same installation path.
        with _catalog_lock:
            return _read_snapshot(node, module, runtime_bundle(extension) / "pi-model-catalog.mjs")
    except (OSError, subprocess.SubprocessError, ValueError):
        _log.warning("Pi static model metadata unavailable for the selected installation")
        return {}


def model_metadata(provider: str, base_url: str, model: str, *, snapshot: dict | None = None) -> dict:
    """Expose a model's display name and thinking levels only when the session
    layer can actually bind that exact provider/id/api/baseUrl combination.

    ``runtime_context.prepare_runtime`` writes the host-selected provider and
    base URL with ``api = "anthropic-messages"`` for Anthropic and
    ``"openai-completions"`` otherwise, and ``session.mjs``/``exactThinkingModel``
    then match ``getBuiltinModels(provider)`` on
    ``id + api + piTransportModel(baseUrl)``. Anything that cannot pass that
    exact match must show an empty thinking-level list here, so the settings
    page never accepts a level the chat session would later reject.
    """
    if snapshot is None:
        snapshot = model_catalog()
    api = "anthropic-messages" if provider == "anthropic" else "openai-completions"
    endpoint = base_url.rstrip("/")
    # piTransportModel rewrites only the official Anthropic versioned base.
    if provider == "anthropic" and api == "anthropic-messages" and endpoint == "https://api.anthropic.com/v1":
        endpoint = "https://api.anthropic.com"
    entries = [
        entry for (catalog_provider, catalog_api, catalog_endpoint, model_id), entry in snapshot.items()
        if catalog_provider == provider and catalog_api == api and catalog_endpoint == endpoint and model_id == model
    ]
    entry = entries[0] if entries else None
    return {"id": model, "name": entry["name"] if entry else None,
            "thinking_levels": list(entry["thinking_levels"]) if entry else []}


def provider_directory(*, snapshot: dict | None = None) -> dict[str, dict[str, object]]:
    """The app's provider presets with model lists sourced from the Pi catalog.

    Connection endpoints and auth semantics remain business facts owned by
    ``provider_catalog``; this function only supplies the model directory that
    was previously hardcoded in two places.
    """
    if snapshot is None:
        snapshot = model_catalog()
    directory: dict[str, dict[str, object]] = {}
    for app_provider, pi_provider in _APP_PROVIDER_TO_PI.items():
        models: dict[str, dict] = {}
        for (catalog_provider, _api, _endpoint, model_id), entry in snapshot.items():
            if catalog_provider != pi_provider or model_id in models:
                continue
            models[model_id] = entry
        directory[app_provider] = {"models": list(models)}
    return directory


def provider_model_ids(provider: str, *, snapshot: dict | None = None) -> frozenset[str]:
    """The model ids Pi knows for an app provider (empty when the provider has
    no built-in directory, e.g. local runtimes, aggregators and custom slots)."""
    if snapshot is None:
        snapshot = model_catalog()
    pi_provider = _APP_PROVIDER_TO_PI.get(provider, provider)
    return frozenset(model_id for (catalog_provider, _api, _endpoint, model_id) in snapshot
                     if catalog_provider == pi_provider)


def _cost_micros(value: object) -> int | None:
    """Pi cost USD-per-1M-tokens -> micros-per-1M-tokens, rounded up and
    clamped to at least 1 so free models still pass the budget ``Price`` floor."""
    if not isinstance(value, (int, float)):
        return None
    return max(1, math.ceil(float(value) * 1_000_000))


def _rate_from_entry(provider: str, model: str, base_url: str, entry: dict) -> dict | None:
    """Derive a default budget rate from the standard Pi base prices only.

    ``cacheRead``/``cacheWrite`` premiums and long-context tier steps describe
    scenario-specific pricing, not the all-window input unit price. The pinned
    context window is likewise not a reservation floor: a small request must
    reserve its actual ``context_window``, never the model's full window.
    """
    cost = entry.get("cost")
    if not isinstance(cost, dict):
        return None
    input_micros = _cost_micros(cost.get("input"))
    output_micros = _cost_micros(cost.get("output"))
    if input_micros is None or output_micros is None:
        return None
    return {"provider": provider, "model": model, "base_url": base_url,
            "input_micros_per_million": input_micros, "output_micros_per_million": output_micros}


def default_budget_rates(*, snapshot: dict | None = None) -> list[dict]:
    """Default budget ceilings generated from the Pi catalog cost metadata.

    Prices come from Pi alone; the application provider id and base URL are
    connection facts supplied by ``provider_catalog``. Legacy request aliases
    keep a rate via their current catalog model's cost.
    """
    from app.assistant.provider_catalog import provider_spec

    if snapshot is None:
        snapshot = model_catalog()
    rates: list[dict] = []
    for app_provider, pi_provider in _APP_PROVIDER_TO_PI.items():
        base_urls = (provider_spec(app_provider).base_url, *_APP_BASE_URL_ALIASES.get(app_provider, ()))
        current: dict[str, dict] = {}
        for (catalog_provider, _api, _endpoint, model_id), entry in snapshot.items():
            if catalog_provider == pi_provider and model_id not in current:
                current[model_id] = entry
        for model_id, entry in current.items():
            for base_url in base_urls:
                rate = _rate_from_entry(app_provider, model_id, base_url, entry)
                if rate is not None:
                    rates.append(rate)
        for (alias_provider, alias_model), target in _LEGACY_REQUEST_MODEL_ALIASES.items():
            if alias_provider != app_provider or target not in current:
                continue
            for base_url in base_urls:
                rate = _rate_from_entry(app_provider, alias_model, base_url, current[target])
                if rate is not None:
                    rates.append(rate)
    return rates


class PiCompletionError(RuntimeError):
    """A completion failed at the selected installation; never a success."""

    def __init__(self, *, message: str, http_status: int | None = None, timeout: bool = False) -> None:
        self.http_status = http_status
        self.timeout = timeout
        super().__init__(message)


_PI_COMPLETE_SCRIPT = r"""
const { readFileSync } = await import("node:fs");
const { pathToFileURL } = await import("node:url");
const sdk = await import(pathToFileURL(process.argv[1]));
const catalog = await import(pathToFileURL(process.argv[2]));
const runtimeDir = process.argv[3];
const request = JSON.parse(readFileSync(0, "utf8"));
let lastStatus = 0;
function output(value) { process.stdout.write(JSON.stringify(value) + "\n"); }
try {
  const runtime = await sdk.ModelRuntime.create({
    authPath: runtimeDir + "/auth.json",
    modelsPath: runtimeDir + "/models.json",
    allowModelNetwork: false,
    refreshOnCreate: false,
  });
  const model = runtime.getModel(request.runtimeProvider, request.model);
  if (!model) throw new Error("当前视频创作模型没有加载；未选择其他服务。");
  const target = catalog.piTransportModel(model);
  const messages = (request.messages || []).map(message => ({
    role: message.role,
    content: message.content,
    timestamp: message.timestamp ?? Date.now(),
  }));
  const context = {
    ...(request.systemPrompt ? { systemPrompt: request.systemPrompt } : {}),
    messages,
    ...(request.tools && request.tools.length ? { tools: request.tools } : {}),
  };
  const options = {
    ...(request.temperature !== undefined && request.temperature !== null ? { temperature: request.temperature } : {}),
    ...(request.maxTokens ? { maxTokens: request.maxTokens } : {}),
    ...(request.toolChoice ? { toolChoice: request.toolChoice } : {}),
    ...(request.samplingParams ? { samplingParams: request.samplingParams } : {}),
    onResponse: response => { if (response && typeof response.status === "number") lastStatus = response.status; },
  };
  let resolved = target;
  if (request.anonymousLocal) {
    resolved = { ...target, headers: { ...target.headers, Authorization: null } };
    const originalStream = runtime.stream.bind(runtime);
    runtime.stream = (streamModel, streamContext, streamOptions = {}) => {
      const transport = streamOptions.fetch ?? globalThis.fetch;
      return originalStream(streamModel, streamContext, {
        ...streamOptions,
        fetch: (req, init) => transport(req, { ...init, redirect: "error" }),
      });
    };
  }
  const message = await runtime.complete(resolved, context, options);
  if (message.stopReason === "error") {
    output({ error: { message: message.errorMessage || "文字服务返回错误。", httpStatus: lastStatus || null } });
    process.exit(0);
  }
  const finish = { stop: "stop", length: "length", toolUse: "tool_calls" }[message.stopReason] ?? "stop";
  const content = message.content.filter(block => block.type === "text").map(block => block.text).join("") || null;
  const toolCalls = message.content.filter(block => block.type === "toolCall").map(block => ({
    id: block.id, type: "function",
    function: { name: block.name, arguments: JSON.stringify(block.arguments) },
  }));
  const cacheRead = message.usage?.cacheRead ?? 0;
  const cacheWrite = message.usage?.cacheWrite ?? 0;
  const promptTokens = (message.usage?.input ?? 0) + cacheRead + cacheWrite;
  const usage = {
    prompt_tokens: promptTokens,
    completion_tokens: message.usage?.output ?? 0,
    total_tokens: message.usage?.totalTokens ?? (promptTokens + (message.usage?.output ?? 0)),
    ...(cacheRead > 0 ? { prompt_tokens_details: { cached_tokens: cacheRead } } : {}),
    ...(message.usage?.reasoning !== undefined
      ? { completion_tokens_details: { reasoning_tokens: message.usage.reasoning } } : {}),
  };
  output({
    id: message.responseId || null,
    model: message.responseModel || request.model,
    choices: [{ finish_reason: finish,
      message: { role: "assistant", content, ...(toolCalls.length ? { tool_calls: toolCalls } : {}) } }],
    usage,
  });
} catch (error) {
  output({ error: { message: error instanceof Error ? error.message : String(error), httpStatus: lastStatus || null } });
  process.exit(1);
}
"""


def pi_complete(
    *,
    provider: str,
    base_url: str,
    model: str,
    api_key: str | None = None,
    anonymous_local: bool = False,
    system_prompt: str | None = None,
    messages: tuple[dict[str, object], ...] = (),
    tools: tuple[dict[str, object], ...] = (),
    tool_choice: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    sampling_params: dict[str, object] | None = None,
    timeout: float = 60.0,
) -> dict:
    """One-shot chat completion through the pinned Pi SDK, not a handwritten httpx client.

    The selected installation receives only the runtime directory and the
    request already resolved by the host: no workspace settings, no credential
    environment variables, no user agent directory. Returns a normalized
    OpenAI-compatible envelope so the existing validators keep their contracts.
    """
    pi = _pi_executable()
    module = sdk_module(pi) if pi else None
    node = _node_executable(pi, runtime_node_path(pi, os.environ.get("PATH", ""))) if module else None
    if not node or not module:
        raise PiCompletionError(message="视频创作 SDK 运行桥未安装完整；尚未调用模型。")
    runtime_provider = "anthropic" if provider == "anthropic" else "ai-video-diary"
    api = "anthropic-messages" if provider == "anthropic" else "openai-completions"
    model_definition: dict[str, object] = {"id": model}
    if api == "openai-completions":
        # The application's OpenAI-compatible providers speak the chat
        # completions wire format; keep max_tokens so providers that reject the
        # newer max_completion_tokens field stay compatible.
        model_definition["compat"] = {"maxTokensField": "max_tokens"}
    if provider == "minimax" and model == "MiniMax-M3":
        model_definition["samplingParams"] = {"reasoning_split": True}
    # Anthropic's tool_choice accepts "any"/"auto"/"none"; "required" (an
    # OpenAI-completions value) must not reach the Anthropic adapter verbatim.
    resolved_tool_choice = "any" if (provider == "anthropic" and tool_choice == "required") else tool_choice
    environment = {key: os.environ[key] for key in ("SYSTEMROOT",) if key in os.environ}
    environment["PI_OFFLINE"] = "1"
    environment["AI_VIDEO_DIARY_LLM_KEY"] = "local-no-auth" if anonymous_local else (api_key or "")
    request = {
        "runtimeProvider": runtime_provider,
        "model": model,
        "anonymousLocal": bool(anonymous_local),
        "systemPrompt": system_prompt,
        "messages": list(messages),
        "tools": list(tools),
        "toolChoice": resolved_tool_choice,
        "temperature": temperature,
        "maxTokens": max_tokens,
        "samplingParams": sampling_params,
    }
    with TemporaryDirectory(prefix="diary-pi-complete-") as runtime_dir:
        directory = Path(runtime_dir)
        (directory / "models.json").write_text(json.dumps({"providers": {runtime_provider: {
            "baseUrl": base_url.rstrip("/"), "api": api,
            "apiKey": "$AI_VIDEO_DIARY_LLM_KEY", "models": [model_definition],
        }}}), encoding="utf-8")
        (directory / "auth.json").write_text("{}", encoding="utf-8")
        try:
            catalog_script = runtime_bundle(extension_path()) / "pi-model-catalog.mjs"
            result = subprocess.run(
                [node, "--input-type=module", "-e", _PI_COMPLETE_SCRIPT,
                 str(module), str(catalog_script), str(directory)],
                input=json.dumps(request, ensure_ascii=False), env=environment, cwd=module.parent,
                capture_output=True, text=True, timeout=timeout, check=False,
            )
        except subprocess.TimeoutExpired:
            raise PiCompletionError(message="文字模型调用等待超时。", timeout=True) from None
        except OSError as exc:
            raise PiCompletionError(message="启动不了本机的对话程序。") from exc
    if not result.stdout.strip():
        raise PiCompletionError(message="文字模型调用没有返回可读结果。")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise PiCompletionError(message="文字模型调用返回了不可读内容。") from None
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        status = error.get("httpStatus")
        raise PiCompletionError(message=str(error.get("message") or "文字模型调用失败。"),
                                http_status=status if isinstance(status, int) and status > 0 else None)
    if not isinstance(payload, dict) or not isinstance(payload.get("choices"), list):
        raise PiCompletionError(message="文字模型调用返回了无效协议。")
    return payload
