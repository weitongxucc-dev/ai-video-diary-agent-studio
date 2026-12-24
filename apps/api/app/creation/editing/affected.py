"""Source authority scope of an actual before/after picture change."""
from dataclasses import asdict, replace

from app.media.video_track_picture import picture_composition_plan
from app.montage import omit_default_composition


def affected_source_clip_ids(before, after):
    """Freeze changed shots and changed cuts/dissolves, retaining original source IDs.

    New split/insert IDs have no original row; their original shot or explicit
    replacement reference supplies the source facts. Unchanged distant shots
    are not included merely because they belong to the same task.
    """
    old = {clip.id:clip for clip in before.clips}
    new = {clip.id:clip for clip in after.clips}
    changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    # Keep the edited shot bound, but linking sound alone cannot expose other pictures.
    picture_changes = {key for key in changed if key not in old or key not in new or
        replace(old[key], linked_audio_clip_ids=new[key].linked_audio_clip_ids) != new[key]}
    def edges(plan):
        return {(left.id, right.id, right.transition_in_seconds) for left,right in zip(plan.clips,plan.clips[1:])}
    previous, current = edges(before), edges(after)
    affected = set(changed)
    # Compare active stacks over the same clock intervals. A layout or lane
    # change can expose an otherwise unchanged source beneath the edited shot.
    if before.video_tracks != after.video_tracks or any(
        clip.compositing == "overlay" or clip.video_track_id != "v1"
        for plan in (before, after) for clip in plan.clips
    ):
        left_spans, right_spans = map(picture_composition_plan, (before, after))
        i = j = 0
        while i < len(left_spans) and j < len(right_spans):
            left, right = left_spans[i], right_spans[j]
            if left["clip_ids"] != right["clip_ids"] or picture_changes.intersection(right["clip_ids"]):
                affected.update(left["clip_ids"])
                affected.update(right["clip_ids"])
            i += left["end_frame"] <= right["end_frame"]
            j += right["end_frame"] <= left["end_frame"]
    for left,right,_transition in previous ^ current:
        affected.update((left,right))
    for left,right,transition in previous | current:
        if transition and ({left,right} & picture_changes):
            affected.update((left,right))
    return tuple(clip.id for clip in before.clips if clip.id in affected)


def affected_clip_facts(plan, clip_ids):
    return [{'position':index, 'clip':omit_default_composition(asdict(clip))} for index,clip in enumerate(plan.clips) if clip.id in clip_ids]
