"""Saved canvas and device-profile facts for the production preview."""
from bisect import bisect_left, bisect_right
from pathlib import Path
from stat import S_ISREG
from typing import NamedTuple

from app.canvas import canvas_size
from app.creation.picture_fragment_layers import picture_captions, picture_layer_ranges
from app.device_resource_configuration import backend_identity, current_device_identity
from app.device_resource_profile import DeviceProfileUnavailable, load_device_resource_profile
from app.montage import creation_task_montage_plan_from_payload
from app.media.video_track_picture import picture_input_count, render_picture_spans, video_overlay_count


def render_target(repository, task, plan, *, connection):
    """Use the same saved montage as the renderer when one has been adopted."""
    planned_size = canvas_size(plan.aspect_ratio)
    if not task.montage_plan_id:
        return planned_size, None, None
    try:
        payload = repository.get_creation_task_montage_plan(
            task.workspace_id, task.id, connection=connection)
        montage = creation_task_montage_plan_from_payload(payload)
    except (KeyError, ValueError):
        return planned_size, None, None
    if (montage.id != task.montage_plan_id or montage.workspace_id != task.workspace_id
            or montage.task_id != task.id or montage.script_id != task.confirmed_script_id):
        return planned_size, None, None
    size = canvas_size(montage.aspect_ratio)
    presenter = bool(montage.presenter_share_target or any(clip.person_render_id for clip in montage.clips))
    if (montage.status not in {"ready", "rendering", "rendered", "failed"}
            or not montage.clips or any(clip.needs_confirmation for clip in montage.clips)
            or presenter != bool(plan.presenter_share_target) or (presenter and plan.source_media is not None)):
        return size, None, montage
    return size, "presenter_cpu_render" if presenter else "cpu_render", montage


def timeline_preparation_input(repository, metadata, task, montage, *, connection):
    """Read the adopted picture and subtitle schedule in the preview's snapshot."""
    version = repository.timeline_records.get_timeline_version(
        task.workspace_id, task.current_timeline_version_id, connection=connection)
    if version.task_id != task.id:
        raise ValueError("无法核对当前作品的剪辑版本，请重新打开作品。")
    spans = render_picture_spans(montage)
    _, captions = picture_captions(metadata, task, version, montage, connection=connection)
    # Preparation covers each complete shot. Count every intersecting layer
    # once per shot, including sequential captions but excluding edge touches.
    starts, ends = [], []
    for _, _, first, last in picture_layer_ranges(captions, montage.graphic_overlays):
        if first < last:
            starts.append(first)
            ends.append(last)
    starts.sort()
    ends.sort()
    layers = max(bisect_left(starts, span.end) - bisect_right(ends, span.start) for span in spans)
    layers += video_overlay_count(spans)
    return {"timeline_version_id": version.id, "duration_seconds": montage.duration_seconds,
            "clip_count": picture_input_count(spans), "overlay_count": layers}


class OriginalAudioInput(NamedTuple):
    size_bytes: int
    duration_seconds: float


def source_audio_facts(repository, task, source, *, plan, timeline, audio, actor, connection):
    """Stat the registered original through the same source reader used at sealing."""
    if actor is None or actor.workspace_id != task.workspace_id or task.owner_user_id != (actor.user_id or actor.member_id):
        return None
    try:
        asset = repository.get_asset(task.workspace_id, source["asset_id"], connection=connection)
        if asset.updated_at.isoformat() != source["asset_updated_at"]:
            return None
        from app.creation.source_task_use_case import resolve_adopted_manual_source
        manual = resolve_adopted_manual_source(repository, task, plan, actor, connection=connection)
        if manual is not None and source["source_ref"] == manual.reference:
            path = manual.audio(clip for track in timeline.tracks for clip in track.clips)
            if path is None:
                return None
        else:
            path = audio.source(task.workspace_id, task.id, source["source_ref"], actor=actor, connection=connection)
        observed = path.stat()
        if (S_ISREG(observed.st_mode) and observed.st_size > 0
                and repository.material_source_files.material_copy_revision(observed) == source["file_signature"]):
            return OriginalAudioInput(observed.st_size, asset.duration_seconds)
    except (KeyError, ValueError, OSError):
        return None
    return None


def original_audio_load(inputs: list[OriginalAudioInput], capacity):
    """Original media only. Later reduction units seal their own intermediate files."""
    from app.creation.assembly_manifest import audio_input_batches
    sizes = [item.size_bytes for item in inputs]
    # Decoding is bounded per complete original, even when only a short excerpt is used.
    load = {"source_bytes": sum(sizes), "input_count": len(sizes),
            "source_duration_seconds": max(item.duration_seconds for item in inputs)}
    if capacity["status"] == "verified" and 2 <= capacity["max_input_count"] < len(sizes):
        load["peak_batch_bytes"] = max(map(sum, audio_input_batches(sizes, capacity["max_input_count"])))
    return load


def audio_input_capacity(budget):
    if budget is None:
        return {"status": "missing"}
    return {"status": "verified", "max_input_bytes": budget.max_input_bytes, "max_input_count": budget.max_input_count,
            "max_source_duration_seconds": budget.max_source_duration_seconds}


def saved_render_capacity(settings, environment, operation, *, for_admission=False):
    """Verify the applicable saved limit without resolving other adapters or live capacity."""
    if settings.device_resource_mode != "normal":
        return {"status": "unknown"}
    location = settings.device_resource_profile_path
    if not location:
        return {"status": "missing"}
    path = Path(location)
    try:
        path.stat()
        device = current_device_identity(environment)
        profile = load_device_resource_profile(path, device=device, backend_identities=lambda name, budget:
            backend_identity(name, budget, settings=settings) if name == operation else None)
    except FileNotFoundError:
        return {"status": "missing"}
    except DeviceProfileUnavailable as exc:
        cause = exc.__cause__
        if isinstance(cause, FileNotFoundError) and cause.filename == str(path):
            return {"status": "missing"}
        if isinstance(cause, ValueError) and str(cause) == "Resource profile belongs to a different device configuration":
            return {"status": "stale"}
        return {"status": "unknown"}
    except OSError:
        return {"status": "unknown"}
    if profile.unavailable.get(operation) == "backend_identity_changed_or_unavailable":
        return {"status": "stale"}
    # A cold driver will enforce the loaded audio limits even for a declared
    # profile. The UI can only call them measured with a recorded receipt.
    if for_admission and operation == "cpu_audio":
        return audio_input_capacity(profile.budget.cpu_audio)
    if profile.evidence.get(operation, {}).get("status") != "recorded":
        return {"status": "unknown"}
    budget = getattr(profile.budget, operation)
    if operation == "cpu_audio":
        return audio_input_capacity(budget)
    return {"status": "verified", "max_width_px": budget.max_width_px, "max_height_px": budget.max_height_px}
