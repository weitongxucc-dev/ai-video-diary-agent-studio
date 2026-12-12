"""The measured workload binding shared by silent preview preparation and execution."""

import hashlib
import json


CLIP_PREVIEW_PREPARATION_UNIT = "clip-preview-prepare:v1"
CLIP_PREVIEW_MEASUREMENT = "registered-silent-clip-pair/v2"


def clip_preview_scope_digest(facts):
    # Allow the same ordered pair to be read through another entry point, while
    # keeping decode input, window, aspect and the two filter inputs fixed.
    scope = {key: facts[key] for key in (
        "source", "source_inode", "source_device", "aspect_ratio", "clip", "candidates",
    )}
    return hashlib.sha256(json.dumps(scope, sort_keys=True, separators=(",", ":"),
        allow_nan=False).encode()).hexdigest()
