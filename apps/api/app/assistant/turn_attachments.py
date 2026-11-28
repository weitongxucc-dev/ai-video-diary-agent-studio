"""Kinds of conversation attachments consumed with the original first request."""
from __future__ import annotations

PDF_KIND = "turn_pdf"
VIDEO_KIND = "turn_video"
ATTACHMENT_KINDS = frozenset({PDF_KIND, VIDEO_KIND})


def reference_items(reference: dict | None) -> list[dict]:
    if reference is None:
        return []
    return reference["items"] if reference["kind"] == "selection" else [reference]


def attachment_items(reference: dict | None) -> list[dict]:
    return [item for item in reference_items(reference) if item["kind"] in ATTACHMENT_KINDS]


def without_attachments(reference: dict | None, kinds=ATTACHMENT_KINDS) -> dict | None:
    if not any(item["kind"] in kinds for item in reference_items(reference)):
        return reference
    items = [item for item in reference_items(reference) if item["kind"] not in kinds]
    return {"kind": "selection", "items": items} if items else None
