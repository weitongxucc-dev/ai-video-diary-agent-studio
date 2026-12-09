"""Locate sampled text in a verified render input, independently of OCR."""
from dataclasses import asdict
from hashlib import sha256

from app.creation.contracts import SubtitleCue, SubtitleTrack
from app.font_coverage import inspect_font_coverage
from app.subtitle_schedule import subtitle_schedule

_MAX_TEXT_OBJECTS = 6
_MAX_MISSING_CHARACTERS = 12


def _subtitle_inputs(repository, version):
    snapshot = version.snapshot
    delivery = snapshot.get("audio_delivery", {}).get("render_input", {})
    visible = delivery.get("subtitles_visible", snapshot.get("render_input_subtitles_visible"))
    frozen = delivery.get("subtitle_tracks", snapshot.get("render_input_subtitle_tracks"))
    if visible is False:
        return []
    if not isinstance(frozen, list) or not frozen or visible is not True:
        return None
    tracks = [track for track in repository.subtitle_records.list_subtitle_tracks(
        version.workspace_id, version.task_id, timeline_version_id=version.id
    ) if track.status == "valid"]
    actual = [(track.language, track.style, [asdict(cue) for cue in track.cues]) for track in tracks]
    expected = [(row["language"], row["style"], row["cues"]) for row in frozen]
    if actual != expected or any(
        "source_language" in row and row["source_language"] != track.source_language
        for row, track in zip(frozen, tracks)
    ):
        return None
    return tracks


def attach_final_typography(repository, version, output_ref, montage, samples):
    if version is None or not montage or output_ref not in version.snapshot.get("output_refs", []):
        return {"timeline_text_status": "unavailable", "reason": "没有与取样输出一致的版本文字输入。"}
    saved_montage = version.snapshot.get("montage") or {}
    overlays = saved_montage.get("graphic_overlays", [])
    if saved_montage.get("output_path") != output_ref or overlays != montage.get("graphic_overlays", []):
        return {"timeline_text_status": "unavailable", "reason": "当前图层输入与登记成片版本不一致。"}
    return _attach_text(montage, overlays, _subtitle_inputs(repository, version), samples)


def attach_preview_typography(media_input, samples):
    montage = media_input["plan"]
    frozen = media_input.get("subtitle_tracks")
    tracks = [SubtitleTrack(**{**row, "cues": [SubtitleCue(**cue) for cue in row["cues"]]})
              for row in frozen] if frozen is not None else None
    return _attach_text(montage, montage.get("graphic_overlays", []), tracks, samples)


def _attach_text(montage, overlays, tracks, samples):
    caption_groups = []
    if tracks:
        subtitle_schedule(tracks, montage["duration_seconds"],
            observe_group=lambda start, end, group, style: caption_groups.append((start, end, group, style)))
    cache = {}
    for sample in samples:
        timestamp = sample["frame_timestamp_seconds"]
        if timestamp is None:
            sample["text_binding"] = "frame_timestamp_unavailable"
            continue
        objects = []

        def add_object(ref, interval, family, text, track_ref=None):
            if ref not in sample["object_refs"]:
                sample["object_refs"].append(ref)
            objects.append((ref, interval, family, text, track_ref))

        for overlay in overlays:
            start, end = overlay["start_seconds"], overlay["end_seconds"]
            if overlay.get("kind", "text") == "text" and start <= timestamp < end:
                add_object(f"overlay:{overlay['id']}", [start, end], overlay.get("font_family"), overlay["text"])

        for start, end, group, style in caption_groups:
            if start <= timestamp < end:
                for track, cue in group:
                    add_object(f"cue:{cue.id}", [start, end], style.get("font_family"), cue.text,
                               f"subtitle-track:{track.id}")
        evidence = []
        for ref, interval, family, text, track_ref in objects[:_MAX_TEXT_OBJECTS]:
            if (family, text) not in cache:
                if family:
                    coverage = inspect_font_coverage(family, text)
                    missing = coverage.get("missing")
                    if missing is not None:
                        coverage = {**coverage, "missing_count": len(missing),
                                    "missing": missing[:_MAX_MISSING_CHARACTERS],
                                    "unverified_variations": coverage["unverified_variations"][:_MAX_MISSING_CHARACTERS]}
                else:
                    coverage = {"status": "coverage_unavailable", "reason": "版本未记录指定字体。"}
                cache[family, text] = coverage
            evidence.append({"object_ref": ref, "time_range_seconds": interval,
                             "text_sha256": sha256(text.encode("utf-8")).hexdigest(),
                             **({"track_ref": track_ref} if track_ref else {}),
                             "coverage": cache[family, text]})
        sample["text_objects"] = evidence
        sample["text_objects_truncated"] = len(objects) > len(evidence)
    return {"timeline_text_status": "bound", "subtitle_binding": "unavailable" if tracks is None else "bound",
            "font_basis": "currently_installed_render_face"}
