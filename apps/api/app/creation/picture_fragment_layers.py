"""Project approved burn-in layers onto a picture window's integer frame clock."""
from dataclasses import asdict, dataclass

import hashlib
import json

from app.montage import _subtitle_frame_boundary
from app.subtitle_schedule import narration_schedule, subtitle_schedule

PICTURE_LAYER_CONTRACT = 'picture-burnin-global-frames/v1'


@dataclass(frozen=True)
class PictureFrameLayer:
    kind: str
    value: object
    first_frame: int
    last_frame: int


def picture_captions(metadata, task, version, montage, *, connection):
    tracks = metadata.current_subtitle_tracks(task.workspace_id, task, current_version=version,
        montage=montage, connection=connection)
    if tracks or (version is not None and 'subtitle_track_ids' in version.snapshot):
        return tracks, subtitle_schedule(tracks, montage.duration_seconds)
    return None, narration_schedule(montage.cues, montage.duration_seconds)


def picture_layer_ranges(captions, graphic_overlays):
    for overlay in graphic_overlays:
        yield ('graphic', overlay, _subtitle_frame_boundary(overlay['start_seconds']),
               _subtitle_frame_boundary(overlay['end_seconds']))
    for caption in captions:
        yield ('subtitle', caption, _subtitle_frame_boundary(caption.start_seconds),
               _subtitle_frame_boundary(caption.end_seconds))


def picture_window_layers(window, *, captions, graphic_overlays):
    window.validate()
    layers = []
    for kind, value, start, end in picture_layer_ranges(captions, graphic_overlays):
        first = max(window.timeline_start_frame, start)
        last = min(window.timeline_end_frame, end)
        if first < last:
            layers.append(PictureFrameLayer(kind, value,
                first - window.timeline_start_frame, last - window.timeline_start_frame))
    return tuple(layers)


def picture_fragment_recipe(window, frame_layers):
    window.validate()
    payload = {'picture_layer_contract': PICTURE_LAYER_CONTRACT, 'window_id': window.id,
        'layers': [asdict(layer) for layer in frame_layers]}
    if window.layered:
        payload['video_refs'] = [clip.source_path for clip in window.clips if clip is not None]
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    return {**payload, 'digest': hashlib.sha256(encoded).hexdigest()}
