"""Build a numbered transcript from speech evidence on the current timeline."""
from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class SpeechSpan:
    text: str
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class SpeechSection:
    id: int
    text: str
    start_ms: int
    end_ms: int
    duration_ms: int
    pause_before_ms: int
    pause_after_ms: int


@dataclass(frozen=True)
class CompactSpeechDocument:
    duration_ms: int
    sections: tuple[SpeechSection, ...]

    def model_text(self) -> str:
        return '\n'.join(
            f'{s.id} [{s.start_ms}–{s.end_ms}] {s.text}' for s in self.sections
        )


def _join(words: list[SpeechSpan]) -> str:
    text = words[0].text.strip()
    for word in words[1:]:
        token = word.text.strip()
        if text and token and text[-1].isascii() and text[-1].isalnum() and token[0].isascii() and token[0].isalnum():
            text += ' '
        text += token
    return text


def build_compact_speech_document(
    words: Iterable[SpeechSpan], *, duration_ms: int,
    sentences: Iterable[SpeechSpan] = (),
) -> CompactSpeechDocument:
    """Use real word gaps or whole sentence boundaries, in timeline milliseconds.

    Sentence evidence covers unaligned regions. Words are joined only within
    overlapping sentence evidence or a short pause, with no inferred word timing.
    """
    if duration_ms <= 0:
        raise ValueError('当前作品还没有可精剪的片段。')
    words = sorted((w for w in words if w.text.strip() and 0 <= w.start_ms < w.end_ms <= duration_ms),
                   key=lambda w: (w.start_ms, w.end_ms))
    sentences = sorted((s for s in sentences if s.text.strip() and 0 <= s.start_ms < s.end_ms <= duration_ms),
                       key=lambda s: (s.start_ms, s.end_ms))
    # Whole sentences remain indivisible when they have no word alignment.
    # Overlap is possible after rounding or when stored cues share a boundary.
    fallback = []
    index = 0
    for sentence in sentences:
        while index < len(words) and words[index].end_ms <= sentence.start_ms:
            index += 1
        if index == len(words) or words[index].start_ms >= sentence.end_ms:
            fallback.append(sentence)
    sentence_ends = iter(sorted(s.end_ms for s in sentences))
    sentence_end = next(sentence_ends, None)
    spans: list[SpeechSpan] = []
    group: list[SpeechSpan] = []
    end = 0
    for word in words:
        crossed_sentence = False
        while sentence_end is not None and sentence_end <= word.start_ms:
            crossed_sentence = True
            sentence_end = next(sentence_ends, None)
        if group and word.start_ms >= end and (
            crossed_sentence or word.start_ms - end >= 300
            or group[-1].text.rstrip().endswith(('。', '！', '？', '!', '?', '；', ';'))
            or word.end_ms - group[0].start_ms > 7_000
        ):
            spans.append(SpeechSpan(_join(group), group[0].start_ms, end))
            group = []
        end = max(end, word.end_ms)
        group.append(word)
    if group:
        spans.append(SpeechSpan(_join(group), group[0].start_ms, end))
    ordered = sorted([*spans, *fallback], key=lambda s: (s.start_ms, s.end_ms))
    disjoint: list[SpeechSpan] = []
    for span in ordered:
        if disjoint and span.start_ms < disjoint[-1].end_ms:
            prev = disjoint.pop()
            text = prev.text if span.text == prev.text else f'{prev.text} / {span.text}'
            span = SpeechSpan(text, prev.start_ms, max(prev.end_ms, span.end_ms))
        disjoint.append(span)
    sections = tuple(SpeechSection(
        index + 1, span.text, span.start_ms, span.end_ms, span.end_ms - span.start_ms,
        span.start_ms - (disjoint[index - 1].end_ms if index else 0),
        (disjoint[index + 1].start_ms if index + 1 < len(disjoint) else duration_ms) - span.end_ms,
    ) for index, span in enumerate(disjoint))
    return CompactSpeechDocument(duration_ms, sections)
