"""CPU-only technical audio, alignment, and source-preservation metrics."""

from __future__ import annotations

import array
import io
import math
import wave
from dataclasses import dataclass

from agent_music.evaluation import EvaluationPolicyError


@dataclass(frozen=True, slots=True)
class TechnicalAudioMetrics:
    """Reproducible PCM metrics with no subjective quality claim."""

    duration_seconds: float
    sample_rate_hz: int
    channels: int
    frame_count: int
    peak_dbfs: float
    rms_dbfs: float
    crest_factor_db: float
    clipping_ratio: float
    silence_ratio: float
    dc_offset: float
    zero_crossing_rate: float
    alignment_confidence: float | None
    alignment_eligible: bool | None
    outside_selection_match_ratio: float | None
    inside_selection_change_ratio: float | None
    technical_quality_score: float


def analyze_pcm16_wav(
    content: bytes,
    *,
    alignment_confidence: float | None = None,
    alignment_threshold: float = 0.92,
    source_content: bytes | None = None,
    selection_seconds: tuple[float, float] | None = None,
) -> TechnicalAudioMetrics:
    """Measure bounded PCM16 WAV properties and optional edit preservation."""

    channels, sample_rate, frames, samples = _decode_pcm16(content)
    if alignment_confidence is not None and not 0 <= alignment_confidence <= 1:
        raise EvaluationPolicyError("Alignment confidence must be between 0 and 1")
    if not 0 < alignment_threshold <= 1:
        raise EvaluationPolicyError("Alignment threshold must be between 0 and 1")
    normalized = [sample / 32_768 for sample in samples]
    peak = max(abs(value) for value in normalized)
    rms = math.sqrt(sum(value * value for value in normalized) / len(normalized))
    peak_dbfs = _dbfs(peak)
    rms_dbfs = _dbfs(rms)
    clipping_ratio = sum(abs(sample) >= 32_760 for sample in samples) / len(samples)
    silence_threshold = 10 ** (-50 / 20)
    silence_ratio = sum(abs(value) <= silence_threshold for value in normalized) / len(normalized)
    dc_offset = abs(sum(normalized) / len(normalized))
    zero_crossings = sum(
        1
        for first, second in zip(normalized, normalized[channels:], strict=False)
        if (first < 0 <= second) or (first >= 0 > second)
    )
    zero_crossing_rate = zero_crossings / max(1, len(normalized) - channels)
    outside_match = None
    inside_change = None
    if source_content is not None or selection_seconds is not None:
        if source_content is None or selection_seconds is None:
            raise EvaluationPolicyError("Source preservation requires source audio and selection")
        outside_match, inside_change = _preservation(
            source_content,
            content,
            selection_seconds=selection_seconds,
        )
    score = _technical_quality_score(
        clipping_ratio=clipping_ratio,
        silence_ratio=silence_ratio,
        dc_offset=dc_offset,
        peak_dbfs=peak_dbfs,
        alignment_confidence=alignment_confidence,
    )
    return TechnicalAudioMetrics(
        duration_seconds=frames / sample_rate,
        sample_rate_hz=sample_rate,
        channels=channels,
        frame_count=frames,
        peak_dbfs=peak_dbfs,
        rms_dbfs=rms_dbfs,
        crest_factor_db=peak_dbfs - rms_dbfs,
        clipping_ratio=clipping_ratio,
        silence_ratio=silence_ratio,
        dc_offset=dc_offset,
        zero_crossing_rate=zero_crossing_rate,
        alignment_confidence=alignment_confidence,
        alignment_eligible=(
            alignment_confidence >= alignment_threshold
            if alignment_confidence is not None
            else None
        ),
        outside_selection_match_ratio=outside_match,
        inside_selection_change_ratio=inside_change,
        technical_quality_score=score,
    )


def _decode_pcm16(content: bytes) -> tuple[int, int, int, array.array[int]]:
    if not content or len(content) > 512 * 1024 * 1024:
        raise EvaluationPolicyError("Audio metric input is empty or too large")
    try:
        with wave.open(io.BytesIO(content), "rb") as wav:
            if wav.getsampwidth() != 2 or wav.getcomptype() != "NONE":
                raise EvaluationPolicyError("Technical metrics require uncompressed PCM16 WAV")
            channels = wav.getnchannels()
            sample_rate = wav.getframerate()
            frames = wav.getnframes()
            raw = wav.readframes(frames)
    except (EOFError, wave.Error) as error:
        raise EvaluationPolicyError("Technical metric input is not a valid WAV") from error
    if channels not in {1, 2} or not 8_000 <= sample_rate <= 192_000 or frames < 1:
        raise EvaluationPolicyError("WAV channel, sample-rate, or frame count is invalid")
    samples = array.array("h")
    samples.frombytes(raw)
    if len(samples) != frames * channels:
        raise EvaluationPolicyError("WAV sample payload is truncated")
    return channels, sample_rate, frames, samples


def _preservation(
    source_content: bytes,
    derived_content: bytes,
    *,
    selection_seconds: tuple[float, float],
) -> tuple[float, float]:
    source_channels, source_rate, source_frames, source = _decode_pcm16(source_content)
    channels, sample_rate, frames, derived = _decode_pcm16(derived_content)
    if (channels, sample_rate, frames) != (source_channels, source_rate, source_frames):
        raise EvaluationPolicyError("Source and derived WAV formats must match for preservation")
    start_seconds, end_seconds = selection_seconds
    if (
        not math.isfinite(start_seconds)
        or not math.isfinite(end_seconds)
        or start_seconds < 0
        or end_seconds <= start_seconds
        or end_seconds > frames / sample_rate
    ):
        raise EvaluationPolicyError("Source-preservation selection is invalid")
    start = int(start_seconds * sample_rate) * channels
    end = int(end_seconds * sample_rate) * channels
    inside_total = max(1, end - start)
    outside_total = max(1, len(source) - inside_total)
    inside_changed = sum(source[index] != derived[index] for index in range(start, end))
    outside_matches = sum(
        source[index] == derived[index] for index in range(len(source)) if not start <= index < end
    )
    return outside_matches / outside_total, inside_changed / inside_total


def _technical_quality_score(
    *,
    clipping_ratio: float,
    silence_ratio: float,
    dc_offset: float,
    peak_dbfs: float,
    alignment_confidence: float | None,
) -> float:
    score = 100.0
    score -= min(35.0, clipping_ratio * 5_000)
    if silence_ratio > 0.8:
        score -= min(35.0, (silence_ratio - 0.8) * 175)
    score -= min(15.0, dc_offset * 300)
    if peak_dbfs < -30:
        score -= min(15.0, (-30 - peak_dbfs) / 2)
    if alignment_confidence is not None:
        score -= (1 - alignment_confidence) * 10
    return max(0.0, min(100.0, score))


def _dbfs(value: float) -> float:
    return -120.0 if value <= 0 else 20 * math.log10(value)
