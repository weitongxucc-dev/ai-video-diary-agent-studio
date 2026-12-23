"""Compute ripple deletions and hard-cut audio metadata on the base timeline."""
from dataclasses import dataclass
from typing import Iterable

from .compact_speech_document import CompactSpeechDocument

MIN_CUT_MS = 500
CROSSFADE_MS = 20


@dataclass(frozen=True)
class GuardedCut:
    start_ms: int
    end_ms: int
    section_ids: tuple[int, ...]


@dataclass(frozen=True)
class RetainedSpan:
    start_ms: int
    end_ms: int
    timeline_start_ms: int
    crossfade_ms: int


@dataclass(frozen=True)
class GuardedTrim:
    cuts: tuple[GuardedCut, ...]
    retained: tuple[RetainedSpan, ...]
    retained_duration_ms: int


def guard_cuts(document: CompactSpeechDocument, delete_ids: Iterable[int], *, target_ms: int,
               fragment_windows: tuple[tuple[int, int], ...] = (), locked_until_ms: int = 0) -> GuardedTrim:
    selected = set(delete_ids)
    unknown = selected.difference(s.id for s in document.sections)
    if unknown:
        raise ValueError('精剪建议引用了未找到的句段，请重新准备建议。')
    duration = document.duration_ms
    cuts: list[GuardedCut] = []
    pending: GuardedCut | None = None
    for section in document.sections:
        if section.id not in selected:
            if pending:
                cuts.append(pending)
                pending = None
            continue
        # Center within a proven speech gap while preserving longer pauses.
        start = section.start_ms - min(150, section.pause_before_ms // 2)
        end = section.end_ms + min(150, section.pause_after_ms // 2)
        if pending and start - pending.end_ms < MIN_CUT_MS:
            pending = GuardedCut(pending.start_ms, end, (*pending.section_ids, section.id))
        else:
            if pending:
                cuts.append(pending)
            pending = GuardedCut(start, end, (section.id,))
    if pending:
        cuts.append(pending)

    protected: list[GuardedCut] = []
    for cut in cuts:
        start, end = cut.start_ms, cut.end_ms
        if start < MIN_CUT_MS:
            start = 0 if cut.section_ids[0] == document.sections[0].id else start
        if duration - end < MIN_CUT_MS:
            end = duration if cut.section_ids[-1] == document.sections[-1].id else end
        if (start < locked_until_ms or end - start < MIN_CUT_MS
                or 0 < start < MIN_CUT_MS or 0 < duration - end < MIN_CUT_MS):
            continue
        if any(left < start < right and start - left < MIN_CUT_MS
               or left < end < right and right - end < MIN_CUT_MS for left, right in fragment_windows):
            continue
        while protected and start - protected[-1].end_ms < MIN_CUT_MS:
            # Preserve any intervening unselected speech.
            prev = protected[-1]
            if abs(duration - (end - start) - target_ms) < abs(duration - (prev.end_ms - prev.start_ms) - target_ms):
                protected.pop()
            else:
                break
        else:
            protected.append(GuardedCut(start, end, cut.section_ids))

    kept_ms = duration - sum(cut.end_ms - cut.start_ms for cut in protected)
    if protected and sum(len(cut.section_ids) for cut in protected) == len(document.sections):
        restored = min(protected, key=lambda cut: abs(kept_ms + cut.end_ms - cut.start_ms - target_ms))
        protected.remove(restored)
        kept_ms += restored.end_ms - restored.start_ms
    tolerance_ms = min(5_000, max(500, target_ms // 10))
    if kept_ms < max(MIN_CUT_MS, target_ms - tolerance_ms):
        # Restore whole selections if removing everything would overshoot.
        for cut in sorted(protected, key=lambda cut: (cut.end_ms - cut.start_ms, cut.start_ms)):
            restored_ms = kept_ms + cut.end_ms - cut.start_ms
            if restored_ms >= MIN_CUT_MS and kept_ms >= MIN_CUT_MS and abs(restored_ms - target_ms) >= abs(kept_ms - target_ms):
                continue
            protected.remove(cut)
            kept_ms = restored_ms
            if kept_ms >= target_ms - tolerance_ms and kept_ms >= MIN_CUT_MS:
                break

    retained = []
    cursor = position = 0
    for start, end in [(c.start_ms, c.end_ms) for c in protected] + [(duration, duration)]:
        if cursor < start:
            retained.append(RetainedSpan(cursor, start, position, CROSSFADE_MS if position else 0))
            position += start - cursor
        cursor = end
    return GuardedTrim(tuple(protected), tuple(retained), position)
