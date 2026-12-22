"""Admission and readback policy for the operations in the exact editor."""
from dataclasses import dataclass
from enum import Enum


class RequiredContext(Enum):
    TRACK_SELECTION = 'track_selection'
    LINKED_TIMELINE = 'linked_timeline'
    SOURCE_SELECTION = 'source_selection'
    VISUAL_PREVIEW = 'visual_preview'
    OVERLAY_SELECTION = 'overlay_selection'
    SUBTITLE_SELECTION = 'subtitle_selection'
    MEDIA_GENERATION = 'media_generation'


@dataclass(frozen=True)
class FixedEditRule:
    fields: frozenset[str]
    journal: str = 'montage'
    clears_cover: bool = False
    readback_only: bool = False


def _rule(*fields, journal='montage', clears_cover=False, readback_only=False):
    return FixedEditRule(frozenset(fields), journal, clears_cover, readback_only)


# A fixed form covers only these fields, not every operation accepted by the
# exact editor under the same name. Other forms retain their existing entry.
EXACT_EDIT_POLICY = {
    'EditVideoTrack': RequiredContext.TRACK_SELECTION,
    'RemoveTimelineRanges': RequiredContext.LINKED_TIMELINE,
    'EditAudioTimeline': (_rule('audio_edit', journal='audio'),),
    'AdjustVisualEffects': RequiredContext.VISUAL_PREVIEW,
    'ReplaceClip': RequiredContext.SOURCE_SELECTION,
    'TrimClip': RequiredContext.SOURCE_SELECTION,
    'ChangeClipSpeed': RequiredContext.SOURCE_SELECTION,
    'ChangeCrop': (_rule('clip_id', 'fit_mode', 'crop_x', 'crop_y'),),
    'SplitClip': RequiredContext.LINKED_TIMELINE,
    'ReorderClip': (_rule('clip_id', 'position'),),
    'SetClipLock': (_rule('clip_id', 'locked'),),
    'ConfirmClip': (_rule('clip_id'),),
    'DeleteClip': RequiredContext.LINKED_TIMELINE,
    'DuplicateClip': RequiredContext.LINKED_TIMELINE,
    'InsertClip': RequiredContext.SOURCE_SELECTION,
    'InsertClipAtPlayhead': RequiredContext.SOURCE_SELECTION,
    'OverwriteClipAtPlayhead': RequiredContext.SOURCE_SELECTION,
    'ChangeLinkedSpeed': RequiredContext.LINKED_TIMELINE,
    'ChangeCanvas': (_rule('aspect_ratio', clears_cover=True), _rule('aspect_ratio', 'fit_mode', clears_cover=True)),
    'SetClipTransition': (_rule('clip_id', 'transition_seconds'),),
    'EditGraphicOverlay': RequiredContext.OVERLAY_SELECTION,
    'AddFirstSubtitleCue': RequiredContext.SUBTITLE_SELECTION,
    'UpdateSubtitleCue': (_rule('track_id', 'cue_id', 'text', journal='subtitle'),
                          _rule('cue_id', 'text', journal='subtitle', readback_only=True)),
    'ReplaceSubtitleText': RequiredContext.SUBTITLE_SELECTION,
    'SplitSubtitleCue': RequiredContext.SUBTITLE_SELECTION,
    'MergeSubtitleCue': RequiredContext.SUBTITLE_SELECTION,
    'DeleteSubtitleCue': RequiredContext.SUBTITLE_SELECTION,
    'ConfigureSubtitleTrack': (_rule('subtitle_display'), _rule('style', journal='subtitle')),
    'GenerateCoverFromFrame': RequiredContext.MEDIA_GENERATION,
}


def fixed_edit_rule(action, *, admission=False):
    rules = EXACT_EDIT_POLICY.get(action.get('operation_type'))
    if not isinstance(rules, tuple):
        return None
    fields = action.keys() - {'operation_type'}
    return next((rule for rule in rules if rule.fields == fields and not (admission and rule.readback_only)), None)
