"""Waveform, alignment eligibility, and bounded export tests."""

from __future__ import annotations

import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from typing import cast

from agent_music.audio_workspace import (
    AudioExportError,
    build_audio_timeline,
    export_checksum,
    render_alignment_export,
    transcode_audio,
    waveform_peaks,
)
from agent_music.domain import (
    Blueprint,
    DocumentId,
    JsonObject,
    LyricLine,
    LyricLineId,
    Lyrics,
    Section,
    SectionId,
)


def wav_bytes(duration_seconds: float = 1.0) -> bytes:
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "tone.wav"
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(8_000)
            wav.writeframes(
                b"".join(
                    struct.pack("<h", round(5_000 * math.sin(2 * math.pi * 220 * i / 8_000)))
                    for i in range(round(8_000 * duration_seconds))
                )
            )
        return path.read_bytes()


class AudioWorkspaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.blueprint = Blueprint(
            DocumentId("doc_blueprint"),
            (
                Section(SectionId("sec_verse"), "Verse", 0.5, 0.5, "setup", (), "soft", "cut"),
                Section(SectionId("sec_chorus"), "Chorus", 0.5, 0.9, "hook", (), "bright", "end"),
            ),
        )
        self.lyrics = Lyrics(
            DocumentId("doc_lyrics"),
            "en",
            (
                LyricLine(LyricLineId("line_one"), SectionId("sec_verse"), "First line"),
                LyricLine(LyricLineId("line_two"), SectionId("sec_chorus"), "Second line"),
            ),
        )

    def test_waveform_and_alignment_exports_are_deterministic(self) -> None:
        content = wav_bytes()
        peaks = waveform_peaks(content, buckets=32)
        self.assertEqual(32, len(peaks))
        self.assertTrue(all(0 <= peak < 1 for peak in peaks))
        timeline = build_audio_timeline(self.blueprint, self.lyrics, duration_seconds=1.0)
        alignment = cast(JsonObject, timeline["alignment"])
        self.assertTrue(alignment["eligible"])
        self.assertIn(b"[00:00.00]First line", render_alignment_export(timeline, format_name="lrc"))
        self.assertTrue(render_alignment_export(timeline, format_name="vtt").startswith(b"WEBVTT"))

    def test_alignment_below_threshold_is_rejected(self) -> None:
        timeline = build_audio_timeline(self.blueprint, self.lyrics, duration_seconds=4.0)
        with self.assertRaises(AudioExportError):
            render_alignment_export(timeline, format_name="lrc")

    def test_wav_export_is_bit_identical_and_checksummed(self) -> None:
        content = wav_bytes()
        exported, media_type = transcode_audio(
            content,
            format_name="wav",
            provenance={"take_id": "take_root"},
        )
        self.assertEqual(content, exported)
        self.assertEqual("audio/wav", media_type)
        self.assertEqual(64, len(export_checksum(exported)))


if __name__ == "__main__":
    unittest.main()
