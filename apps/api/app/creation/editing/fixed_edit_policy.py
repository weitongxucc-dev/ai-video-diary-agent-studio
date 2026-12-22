"""Admission and readback policy for the operations in the exact editor."""
from dataclasses import dataclass

from app.schemas import EXACT_EDIT_FIELDS, EXACT_MONTAGE_REQUIRED_FIELDS


@dataclass(frozen=True)
class FixedEditRule:
    fields: frozenset[str]
    journal: str = 'montage'
    clears_cover: bool = False
    readback_only: bool = False


def _rule(*fields, journal='montage', clears_cover=False, readback_only=False):
    return FixedEditRule(frozenset(fields), journal, clears_cover, readback_only)


@dataclass(frozen=True)
class ExactEditPolicy:
    """Inputs needed for an assistant edit, independent of free-text recognition."""
    required: frozenset[str]
    forms: tuple[FixedEditRule, ...] = ()
    direct: bool = True


def _all(operation):
    return ExactEditPolicy(frozenset(EXACT_EDIT_FIELDS[operation]))


def _shot(operation, *forms):
    return ExactEditPolicy(frozenset({'clip_id'} | EXACT_MONTAGE_REQUIRED_FIELDS[operation]), forms)


# A complete exact action is programmatic. Missing input is not an approval
# requirement or a reason to ask a model. Only the listed natural-language
# forms also have a local parser and a matching durable-result verifier.
EXACT_EDIT_POLICY = {
    'EditVideoTrack': _all('EditVideoTrack'),
    'RemoveTimelineRanges': _all('RemoveTimelineRanges'),
    'EditAudioTimeline': ExactEditPolicy(frozenset({'audio_edit'}), (_rule('audio_edit', journal='audio'),)),
    'AdjustVisualEffects': _all('AdjustVisualEffects'),
    'ReplaceClip': ExactEditPolicy(frozenset({'clip_id', 'asset_id', 'segment_id', 'expected_replacement_asset_updated_at'})),
    'TrimClip': _shot('TrimClip', _rule('clip_id', 'source_start_seconds')),
    'ChangeClipSpeed': _shot('ChangeClipSpeed', _rule('clip_id', 'playback_rate')),
    'ChangeCrop': _shot('ChangeCrop', _rule('clip_id', 'fit_mode', 'crop_x', 'crop_y')),
    'SplitClip': _shot('SplitClip'),
    'ReorderClip': _shot('ReorderClip', _rule('clip_id', 'position')),
    'SetClipLock': _shot('SetClipLock', _rule('clip_id', 'locked')),
    'ConfirmClip': _shot('ConfirmClip', _rule('clip_id')),
    'DeleteClip': _all('DeleteClip'),
    'DuplicateClip': _all('DuplicateClip'),
    'InsertClip': ExactEditPolicy(frozenset({'clip_id', 'asset_id', 'segment_id'})),
    'InsertClipAtPlayhead': _all('InsertClipAtPlayhead'),
    'OverwriteClipAtPlayhead': _all('OverwriteClipAtPlayhead'),
    'ChangeLinkedSpeed': _all('ChangeLinkedSpeed'),
    'ChangeCanvas': ExactEditPolicy(frozenset({'aspect_ratio'}), (
        _rule('aspect_ratio', clears_cover=True), _rule('aspect_ratio', 'fit_mode', clears_cover=True))),
    'SetClipTransition': ExactEditPolicy(frozenset(EXACT_EDIT_FIELDS['SetClipTransition']),
                                         (_rule('clip_id', 'transition_seconds'),)),
    # Add, update and delete have different target requirements.
    'EditGraphicOverlay': ExactEditPolicy(frozenset({'overlay_action'})),
    'AddFirstSubtitleCue': _all('AddFirstSubtitleCue'),
    'UpdateSubtitleCue': ExactEditPolicy(frozenset({'cue_id'}), (
        _rule('track_id', 'cue_id', 'text', journal='subtitle'),
        _rule('cue_id', 'text', journal='subtitle', readback_only=True))),
    'ReplaceSubtitleText': _all('ReplaceSubtitleText'),
    'SplitSubtitleCue': _all('SplitSubtitleCue'),
    'MergeSubtitleCue': _all('MergeSubtitleCue'),
    'DeleteSubtitleCue': _all('DeleteSubtitleCue'),
    'ConfigureSubtitleTrack': ExactEditPolicy(frozenset(), (
        _rule('subtitle_display'), _rule('style', journal='subtitle'))),
    # Needs a rendered output and a separate media request, not model inference.
    'GenerateCoverFromFrame': ExactEditPolicy(frozenset({'frame_time_seconds', 'title'}), direct=False),
}


def fixed_edit_rule(action, *, admission=False):
    policy = EXACT_EDIT_POLICY.get(action.get('operation_type'))
    if policy is None:
        return None
    fields = action.keys() - {'operation_type'}
    return next((rule for rule in policy.forms if rule.fields == fields and not (admission and rule.readback_only)), None)
