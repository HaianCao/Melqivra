"""Deterministic proposal-only Vietnamese lyric prosody critic."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum


class ProsodySeverity(StrEnum):
    """Review priority of one heuristic issue."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class ProsodyIssue:
    """One traceable heuristic finding and non-mutating repair suggestion."""

    code: str
    severity: ProsodySeverity
    dimension: str
    line_indexes: tuple[int, ...]
    message: str
    suggested_action: str


@dataclass(frozen=True, slots=True)
class ProsodyReport:
    """Bounded heuristic report that never substitutes for native review."""

    critic_version: str
    language: str
    line_count: int
    syllable_counts: tuple[int, ...]
    tone_sequences: tuple[tuple[str, ...], ...]
    score: float
    issues: tuple[ProsodyIssue, ...]
    claim_scope: str


_TOKENS = re.compile(r"[\wÀ-ỹĐđ]+(?:['\u2019-][\wÀ-ỹĐđ]+)?", re.UNICODE)
_ENGLISH_MARKERS = {
    "baby",
    "love",
    "yeah",
    "tonight",
    "forever",
    "hello",
    "goodbye",
    "sorry",
    "dream",
    "heart",
}
_TONE_CHARACTERS = (
    ("sắc", frozenset("áấắéếíóốớúứýÁẤẮÉẾÍÓỐỚÚỨÝ")),
    ("huyền", frozenset("àầằèềìòồờùừỳÀẦẰÈỀÌÒỒỜÙỪỲ")),
    ("hỏi", frozenset("ảẩẳẻểỉỏổởủửỷẢẨẲẺỂỈỎỔỞỦỬỶ")),
    ("ngã", frozenset("ãẫẵẽễĩõỗỡũữỹÃẪẴẼỄĨÕỖỠŨỮỸ")),
    ("nặng", frozenset("ạậặẹệịọộợụựỵẠẬẶẸỆỊỌỘỢỤỰỴ")),
)


def critique_vietnamese_prosody(lines: tuple[str, ...] | list[str]) -> ProsodyReport:
    """Return explainable heuristic issues without rewriting any lyric content."""

    if not lines or len(lines) > 500:
        raise ValueError("Prosody critic requires 1 to 500 lyric lines")
    issues: list[ProsodyIssue] = []
    syllable_counts: list[int] = []
    tone_sequences: list[tuple[str, ...]] = []
    rhyme_keys: list[str] = []
    for index, raw_line in enumerate(lines):
        if not isinstance(raw_line, str) or not raw_line.strip() or len(raw_line) > 500:
            raise ValueError("Prosody lyric lines must contain 1 to 500 characters")
        normalized = unicodedata.normalize("NFC", raw_line.strip())
        if normalized != raw_line.strip():
            issues.append(
                ProsodyIssue(
                    "unicode_not_nfc",
                    ProsodySeverity.ERROR,
                    "intelligibility",
                    (index,),
                    "The line is not NFC-normalized.",
                    "Normalize Unicode before generation or comparison.",
                )
            )
        tokens = _TOKENS.findall(normalized)
        syllable_counts.append(len(tokens))
        tones = tuple(_tone(token) for token in tokens)
        tone_sequences.append(tones)
        rhyme_keys.append(_rhyme_key(tokens[-1]) if tokens else "")
        if len(tokens) < 4:
            issues.append(
                ProsodyIssue(
                    "short_phrase",
                    ProsodySeverity.WARNING,
                    "phrasing",
                    (index,),
                    "The line has fewer than four whitespace-delimited syllables.",
                    "Review whether the phrase needs a held note or another syllable.",
                )
            )
        if len(tokens) > 12:
            issues.append(
                ProsodyIssue(
                    "dense_phrase",
                    ProsodySeverity.WARNING,
                    "singability",
                    (index,),
                    "The line has more than twelve syllables.",
                    "Consider splitting the phrase at a natural breath boundary.",
                )
            )
        for start in range(max(0, len(tones) - 3)):
            if len(set(tones[start : start + 4])) == 1:
                issues.append(
                    ProsodyIssue(
                        "tone_run",
                        ProsodySeverity.WARNING,
                        "tone",
                        (index,),
                        "Four adjacent syllables share the same lexical tone class.",
                        "Ask a native reviewer whether the melodic contour obscures the words.",
                    )
                )
                break
        english = sum(token.casefold() in _ENGLISH_MARKERS for token in tokens)
        if english and english / max(1, len(tokens)) > 0.2:
            issues.append(
                ProsodyIssue(
                    "dense_code_switch",
                    ProsodySeverity.INFO,
                    "intelligibility",
                    (index,),
                    "More than twenty percent of detected tokens use the small English marker set.",
                    "Review code-switch pronunciation and whether the benchmark label is correct.",
                )
            )
        if normalized.count("!") + normalized.count("?") > 3:
            issues.append(
                ProsodyIssue(
                    "punctuation_density",
                    ProsodySeverity.INFO,
                    "phrasing",
                    (index,),
                    "The line uses unusually dense emphatic punctuation.",
                    "Treat punctuation as prose guidance rather than a timing contract.",
                )
            )
    if len(syllable_counts) >= 2:
        spread = max(syllable_counts) - min(syllable_counts)
        if spread > 6:
            issues.append(
                ProsodyIssue(
                    "section_length_imbalance",
                    ProsodySeverity.WARNING,
                    "structure",
                    tuple(range(len(lines))),
                    "Line syllable counts vary by more than six within the reviewed section.",
                    "Review phrase lengths against the section rhythm before generating audio.",
                )
            )
    for first in range(0, len(rhyme_keys) - 1, 2):
        second = first + 1
        if rhyme_keys[first] and rhyme_keys[second] and rhyme_keys[first] != rhyme_keys[second]:
            issues.append(
                ProsodyIssue(
                    "pair_rhyme_divergence",
                    ProsodySeverity.INFO,
                    "structure",
                    (first, second),
                    "The paired line endings do not share a simple normalized rhyme suffix.",
                    "Keep the divergence if intentional; otherwise review the final syllables.",
                )
            )
    penalty = sum(
        {
            ProsodySeverity.INFO: 2.0,
            ProsodySeverity.WARNING: 7.0,
            ProsodySeverity.ERROR: 15.0,
        }[issue.severity]
        for issue in issues
    )
    return ProsodyReport(
        critic_version="vi_prosody_heuristic_v1",
        language="vi",
        line_count=len(lines),
        syllable_counts=tuple(syllable_counts),
        tone_sequences=tuple(tone_sequences),
        score=max(0.0, 100.0 - penalty),
        issues=tuple(issues),
        claim_scope=(
            "Deterministic review aid only; native-speaker listening evidence remains required."
        ),
    )


def _tone(token: str) -> str:
    normalized = unicodedata.normalize("NFC", token)
    for name, characters in _TONE_CHARACTERS:
        if any(character in characters for character in normalized):
            return name
    return "ngang"


def _rhyme_key(token: str) -> str:
    normalized = unicodedata.normalize("NFD", token.casefold())
    base = "".join(character for character in normalized if not unicodedata.combining(character))
    letters = re.sub(r"[^a-z]", "", base)
    return letters[-3:]
