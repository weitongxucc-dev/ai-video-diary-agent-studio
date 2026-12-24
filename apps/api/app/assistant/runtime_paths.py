"""Paths shared by the Pi host and the API projection of its packaged resources."""
from __future__ import annotations

import os
from pathlib import Path


def extension_path() -> Path:
    configured = os.getenv("AI_VIDEO_DIARY_PI_EXTENSION")
    return Path(configured) if configured else Path(__file__).parents[2] / "agent_tools" / "diary_tools.ts"


def runtime_bundle(extension: Path) -> Path:
    return extension.parent.parent / "agent_runtime"
