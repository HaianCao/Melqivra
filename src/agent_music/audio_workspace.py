"""Waveform, timeline, alignment, and bounded audio export helpers."""

from __future__ import annotations

import array
import hashlib
import json
import math
import shutil
import subprocess
import tempfile
import wave
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from agent_music.domain import Blueprint, JsonObject, JsonValue, Lyrics

ALIGNMENT_EXPORT_THRESHOLD = 0.92


class AudioExportError(RuntimeError):
    """A safe bounded export could not be produced."""


def waveform_peaks(content: bytes, *, buckets: int = 120) -> tuple[float, ...]:
    """Return normalized deterministic PCM peaks without exposing source bytes."""

    if not 16 <= buckets <= 512:
        raise ValueError("Waveform bucket count must be between 16 and 512")
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "audio.wav"
        path.write_bytes(content)
        with wave.open(str(path), "rb") as wav:
            if wav.getsampwidth() != 2 or wav.getcomptype() != "NONE":
                raise ValueError("Waveform preview requires PCM16 WAV")
            raw = wav.readframes(wav.getnframes())
    samples = array.array("h")
    samples.frombytes(raw)
    if not samples:
        raise ValueError("Waveform source is empty")
    width = max(1, math.ceil(len(samples) / buckets))
    peaks = [
        max(abs(sample) for sample in samples[start : start + width]) / 32_768
        for start in range(0, len(samples), width)
    ]
    while len(peaks) < buckets:
        peaks.append(0.0)
    return tuple(peaks[:buckets])


def build_audio_timeline(
    blueprint: Blueprint,
    lyrics: Lyrics | None,
    *,
    duration_seconds: float,
) -> JsonObject:
    """Connect stable sections, time ranges, lyric lines, and alignment cues."""

    if duration_seconds <= 0:
        raise ValueError("Timeline duration must be positive")
    planned_duration = sum(section.duration_seconds for section in blueprint.sections)
    if planned_duration <= 0:
        raise ValueError("Blueprint duration must be positive")
    scale = duration_seconds / planned_duration
    lyrics_by_section: dict[str, list[str]] = {}
    if lyrics is not None:
        for line in lyrics.lines:
            lyrics_by_section.setdefault(str(line.section_id), []).append(line.text)
    sections: list[JsonValue] = []
    cues: list[JsonValue] = []
    cursor = 0.0
    for index, section in enumerate(blueprint.sections):
        section_duration = section.duration_seconds * scale
        end = (
            duration_seconds if index == len(blueprint.sections) - 1 else cursor + section_duration
        )
        lines = lyrics_by_section.get(str(section.id), [])
        sections.append(
            {
                "section_id": str(section.id),
                "name": section.name,
                "start_seconds": cursor,
                "end_seconds": end,
                "lyrics": cast(list[JsonValue], list(lines)),
            }
        )
        if lines:
            cue_duration = (end - cursor) / len(lines)
            for line_index, text in enumerate(lines):
                cue_start = cursor + cue_duration * line_index
                cues.append(
                    {
                        "start_seconds": cue_start,
                        "end_seconds": cue_start + cue_duration,
                        "text": text,
                        "section_id": str(section.id),
                    }
                )
        cursor = end
    relative_error = abs(planned_duration - duration_seconds) / duration_seconds
    confidence = max(0.0, min(1.0, 1.0 - relative_error)) if cues else 0.0
    return {
        "duration_seconds": duration_seconds,
        "planned_duration_seconds": planned_duration,
        "sections": sections,
        "alignment": {
            "method": "blueprint_duration_projection",
            "confidence": confidence,
            "threshold": ALIGNMENT_EXPORT_THRESHOLD,
            "eligible": bool(cues) and confidence >= ALIGNMENT_EXPORT_THRESHOLD,
            "cues": cues,
        },
    }


def render_alignment_export(timeline: JsonObject, *, format_name: str) -> bytes:
    """Render LRC or WebVTT only from an alignment above the product threshold."""

    alignment = timeline.get("alignment")
    if not isinstance(alignment, dict) or alignment.get("eligible") is not True:
        raise AudioExportError("Alignment quality is below the export threshold")
    raw_cues = alignment.get("cues")
    if not isinstance(raw_cues, list):
        raise AudioExportError("Alignment cues are unavailable")
    cues = [cue for cue in raw_cues if isinstance(cue, dict)]
    if format_name == "lrc":
        lines = [f"[{_lrc_time(_number(cue, 'start_seconds'))}]{_text(cue)}" for cue in cues]
        return ("\n".join(lines) + "\n").encode("utf-8")
    if format_name == "vtt":
        blocks = ["WEBVTT", ""]
        for index, cue in enumerate(cues, start=1):
            blocks.extend(
                [
                    str(index),
                    f"{_vtt_time(_number(cue, 'start_seconds'))} --> "
                    f"{_vtt_time(_number(cue, 'end_seconds'))}",
                    _text(cue),
                    "",
                ]
            )
        return "\n".join(blocks).encode("utf-8")
    raise ValueError("Alignment export format must be lrc or vtt")


def transcode_audio(
    content: bytes,
    *,
    format_name: str,
    provenance: JsonObject,
    timeout_seconds: float = 30.0,
) -> tuple[bytes, str]:
    """Produce a bounded WAV/FLAC/MP3 export with sanitized provenance metadata."""

    if format_name == "wav":
        return content, "audio/wav"
    if format_name not in {"flac", "mp3"}:
        raise ValueError("Audio export format must be wav, flac, or mp3")
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise AudioExportError("FFmpeg is unavailable for this export format")
    if timeout_seconds <= 0 or timeout_seconds > 120:
        raise ValueError("Audio export timeout is invalid")
    comment = json.dumps(provenance, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    if len(comment) > 4_096:
        raise AudioExportError("Export provenance metadata is too large")
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        source = root / "source.wav"
        output = root / f"export.{format_name}"
        source.write_bytes(content)
        codec = "flac" if format_name == "flac" else "libmp3lame"
        command = [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-map_metadata",
            "-1",
            "-metadata",
            f"comment={comment}",
            "-codec:a",
            codec,
        ]
        if format_name == "mp3":
            command.extend(["-q:a", "2"])
        command.append(str(output))
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired as error:
            raise AudioExportError("Audio export timed out") from error
        if completed.returncode != 0 or not output.is_file():
            raise AudioExportError("FFmpeg could not produce the requested export")
        exported = output.read_bytes()
    if not exported:
        raise AudioExportError("Audio export was empty")
    media_type = "audio/flac" if format_name == "flac" else "audio/mpeg"
    return exported, media_type


def export_checksum(content: bytes) -> str:
    """Return the checksum exposed for every downloadable export."""

    return hashlib.sha256(content).hexdigest()


def _lrc_time(seconds: float) -> str:
    minutes = int(seconds // 60)
    remainder = seconds - minutes * 60
    return f"{minutes:02d}:{remainder:05.2f}"


def _vtt_time(seconds: float) -> str:
    hours = int(seconds // 3_600)
    minutes = int((seconds % 3_600) // 60)
    remainder = seconds % 60
    return f"{hours:02d}:{minutes:02d}:{remainder:06.3f}"


def _number(payload: Mapping[str, object], name: str) -> float:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise AudioExportError(f"Alignment cue {name} is invalid")
    return float(value)


def _text(payload: Mapping[str, object]) -> str:
    value = payload.get("text")
    if not isinstance(value, str) or not value.strip():
        raise AudioExportError("Alignment cue text is invalid")
    return value.replace("\r", " ").replace("\n", " ").strip()
