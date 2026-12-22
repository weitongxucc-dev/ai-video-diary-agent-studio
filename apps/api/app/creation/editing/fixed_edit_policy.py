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


def _bound(operation, *, optional=(), fields=None, direct=True):
    """Derive local request shapes from the same catalog exposed to the assistant."""
    required = frozenset(EXACT_EDIT_FIELDS[operation]).difference(optional)
    base = required if fields is None else frozenset(fields)
    variants = (base, base.union(optional)) if optional and fields is None else (base,)
    return ExactEditPolicy(required, tuple(_rule(*keys, journal='bound') for keys in variants), direct)


def _shot(operation, *forms):
    return ExactEditPolicy(frozenset({'clip_id'} | EXACT_MONTAGE_REQUIRED_FIELDS[operation]), forms)


# A complete exact action is programmatic. Missing input is not an approval
# requirement or a reason to ask a model. Only the listed natural-language
# forms also have a local parser and a matching durable-result verifier.
EXACT_EDIT_POLICY = {
    'EditVideoTrack': _bound('EditVideoTrack'),
    'RemoveTimelineRanges': _bound('RemoveTimelineRanges'),
    'EditAudioTimeline': ExactEditPolicy(frozenset({'audio_edit'}), (_rule('audio_edit', journal='audio'),)),
    'AdjustVisualEffects': _bound('AdjustVisualEffects'),
    'ReplaceClip': _bound('ReplaceClip', optional=('source_start_seconds',)),
    'TrimClip': _shot('TrimClip', _rule('clip_id', 'source_start_seconds')),
    'ChangeClipSpeed': _shot('ChangeClipSpeed', _rule('clip_id', 'playback_rate')),
    'ChangeCrop': _shot('ChangeCrop', _rule('clip_id', 'fit_mode', 'crop_x', 'crop_y')),
    'SplitClip': _bound('SplitClip'),
    'ReorderClip': _shot('ReorderClip', _rule('clip_id', 'position')),
    'SetClipLock': _shot('SetClipLock', _rule('clip_id', 'locked')),
    'ConfirmClip': _shot('ConfirmClip', _rule('clip_id')),
    'DeleteClip': _bound('DeleteClip'),
    'DuplicateClip': _bound('DuplicateClip'),
    'InsertClip': _bound('InsertClip', optional=('source_start_seconds',)),
    'InsertClipAtPlayhead': _bound('InsertClipAtPlayhead'),
    'OverwriteClipAtPlayhead': _bound('OverwriteClipAtPlayhead'),
    'ChangeLinkedSpeed': _bound('ChangeLinkedSpeed'),
    'ChangeCanvas': ExactEditPolicy(frozenset({'aspect_ratio'}), (
        _rule('aspect_ratio', clears_cover=True), _rule('aspect_ratio', 'fit_mode', clears_cover=True))),
    'SetClipTransition': ExactEditPolicy(frozenset(EXACT_EDIT_FIELDS['SetClipTransition']),
                                         (_rule('clip_id', 'transition_seconds'),)),
    # Add, update and delete have different target requirements.
    'EditGraphicOverlay': _bound('EditGraphicOverlay', optional=('graphic_overlay', 'overlay_id'),
                                 fields=('overlay_action', 'graphic_overlay')),
    'AddFirstSubtitleCue': _bound('AddFirstSubtitleCue'),
    'UpdateSubtitleCue': ExactEditPolicy(frozenset({'cue_id'}), (
        _rule('track_id', 'cue_id', 'text', journal='subtitle'),
        _rule('cue_id', 'text', journal='subtitle', readback_only=True))),
    'ReplaceSubtitleText': _bound('ReplaceSubtitleText'),
    'SplitSubtitleCue': _bound('SplitSubtitleCue'),
    'MergeSubtitleCue': _bound('MergeSubtitleCue'),
    'DeleteSubtitleCue': _bound('DeleteSubtitleCue'),
    'ConfigureSubtitleTrack': ExactEditPolicy(frozenset(), (
        _rule('subtitle_display'), _rule('style', journal='subtitle'))),
    # Needs a rendered output and a separate media request, not model inference.
    'GenerateCoverFromFrame': _bound('GenerateCoverFromFrame', optional=('title_position',), direct=False),
}


def fixed_edit_rule(action, *, admission=False):
    policy = EXACT_EDIT_POLICY.get(action.get('operation_type'))
    if policy is None:
        return None
    fields = action.keys() - {'operation_type'}
    return next((rule for rule in policy.forms if rule.fields == fields and not (admission and rule.readback_only)), None)
