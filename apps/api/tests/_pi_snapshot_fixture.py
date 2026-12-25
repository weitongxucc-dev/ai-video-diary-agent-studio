from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path


_FIXTURE = Path(__file__).resolve().parents[3] / "scripts" / "fixtures" / "pi-model-snapshot-1.10.0.json"


@lru_cache(maxsize=1)
def fixed_snapshot() -> dict:
    """A frozen Pi 1.10.0 static model snapshot, shaped like
    ``pi_model_catalog._read_snapshot`` so offline tests stay deterministic."""
    entries = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    snapshot = {
        (entry["provider"], entry["api"], endpoint, entry["id"]): entry
        for entry in entries
        for endpoint in (entry.get("base_url"), entry.get("base_url_alias"))
        if endpoint is not None
    }
    if not snapshot:
        raise RuntimeError(f"Pi snapshot fixture is empty: {_FIXTURE}")
    return snapshot


