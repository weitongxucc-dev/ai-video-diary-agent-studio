"""Offline model metadata from the installed, pinned Pi release (not connection discovery)."""

from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
from threading import Lock

from app.assistant.provider_catalog import provider_spec
from app.assistant.runtime_checks import _pi_executable, runtime_node_path, sdk_module
from app.assistant.runtime_paths import extension_path, runtime_bundle

_catalog_lock = Lock()
_log = logging.getLogger(__name__)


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
    return {(entry["provider"], entry["api"], endpoint, entry["id"]): entry
            for entry in entries for endpoint in (entry["base_url"], entry.get("base_url_alias")) if endpoint is not None}


def model_catalog() -> dict:
    pi = _pi_executable()
    module = sdk_module(pi) if pi else None
    node = shutil.which("node", path=runtime_node_path(pi, os.environ.get("PATH", ""))) if module else None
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
    spec = provider_spec(provider)
    api = "anthropic-messages" if spec.protocol == "anthropic_messages" else "openai-completions"
    if snapshot is None:
        snapshot = model_catalog()
    entry = snapshot.get((provider, api, base_url.rstrip("/"), model))
    return {"id": model, "name": entry["name"] if entry else None,
            "thinking_levels": list(entry["thinking_levels"]) if entry else []}
