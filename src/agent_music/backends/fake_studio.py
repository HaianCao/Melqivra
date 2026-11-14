"""Deterministic synthetic-audio backend used only by the FakeRunner."""

from __future__ import annotations

from agent_music.generation import MusicBackendDescriptor

FAKE_STUDIO_SOURCE_REVISION = "melqivra-fake-studio-v1"

FAKE_STUDIO_DESCRIPTOR = MusicBackendDescriptor(
    backend_id="fake_studio",
    source_revision=FAKE_STUDIO_SOURCE_REVISION,
    model_ids=("melqivra/fake-sine@1",),
    license_ids=("Apache-2.0",),
    operations=frozenset({"text2music", "repaint", "extend", "regenerate_section", "reference"}),
    supported_languages=frozenset({"und"}),
    supports_vocals=False,
    supports_instrumental=True,
    min_duration_seconds=1.0,
    max_duration_seconds=30.0,
)
