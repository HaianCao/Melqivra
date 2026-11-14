"""Focused repair planning and immutable audio-iteration contract tests."""

from __future__ import annotations

import unittest

from agent_music.audio_iteration import (
    AudioEditOperation,
    AudioEditRequest,
    AudioIterationError,
    AudioSelection,
    EditExecutionMode,
    SourceTakeSnapshot,
    audio_edit_approval_action,
    audio_edit_request_checksum,
    edit_request_from_json,
    edit_request_to_json,
    plan_audio_edit,
)
from agent_music.domain import ArtifactId, ProjectId, RevisionId, TakeId


class AudioIterationContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source = SourceTakeSnapshot(
            take_id=TakeId("take_source"),
            root_take_id=TakeId("take_source"),
            project_id=ProjectId("prj_audio"),
            plan_revision_id=RevisionId("rev_plan"),
            audio_artifact_id=ArtifactId("art_source_wav"),
            audio_sha256="a" * 64,
            duration_seconds=20.0,
            source_revision_ids=(RevisionId("rev_brief"), RevisionId("rev_plan")),
            lineage_depth=0,
        )

    def request(self, **changes: object) -> AudioEditRequest:
        values: dict[str, object] = {
            "schema_version": 1,
            "request_id": "edit_request",
            "project_id": ProjectId("prj_audio"),
            "source": self.source,
            "requested_operation": AudioEditOperation.REGENERATE_SECTION,
            "executed_operation": AudioEditOperation.REPAINT,
            "selection": AudioSelection(5.0, 10.0, "sec_chorus"),
            "instruction": "Make the chorus brighter without changing the verses.",
            "backend_id": "fake_studio",
            "backend_revision": "melqivra-fake-studio-v1",
            "seed": 19,
            "reference": None,
        }
        values.update(changes)
        return AudioEditRequest(**values)  # type: ignore[arg-type]

    def test_regenerate_section_prefers_smaller_repaint(self) -> None:
        plan = plan_audio_edit(
            AudioEditOperation.REGENERATE_SECTION,
            supported_operations=frozenset({"repaint", "regenerate_section"}),
        )
        self.assertEqual(AudioEditOperation.REPAINT, plan.executed_operation)
        self.assertEqual(EditExecutionMode.LOCAL_EDIT, plan.execution_mode)

    def test_unsupported_operation_requires_explicit_whole_song_route(self) -> None:
        plan = plan_audio_edit(
            AudioEditOperation.EXTEND,
            supported_operations=frozenset({"text2music"}),
        )
        self.assertIsNone(plan.executed_operation)
        self.assertEqual(EditExecutionMode.FULL_GENERATION_REQUIRED, plan.execution_mode)
        self.assertIn("separately reviewed whole-song", plan.explanation)

    def test_round_trip_and_checksum_bind_every_edit_field(self) -> None:
        request = self.request()
        decoded = edit_request_from_json(edit_request_to_json(request))
        self.assertEqual(request, decoded)
        checksum = audio_edit_request_checksum(request)
        self.assertEqual(64, len(checksum))
        self.assertEqual(f"music.iterate:{checksum}", audio_edit_approval_action(checksum))
        self.assertNotEqual(
            checksum,
            audio_edit_request_checksum(self.request(instruction="A different exact edit.")),
        )

    def test_ranges_and_reference_binding_are_strict(self) -> None:
        with self.assertRaises(AudioIterationError):
            self.request(selection=AudioSelection(10.0, 20.1)).validate()
        with self.assertRaises(AudioIterationError):
            self.request(
                requested_operation=AudioEditOperation.REFERENCE,
                executed_operation=AudioEditOperation.REFERENCE,
            ).validate()
        extension = self.request(
            requested_operation=AudioEditOperation.EXTEND,
            executed_operation=AudioEditOperation.EXTEND,
            selection=AudioSelection(20.0, 24.0),
        )
        extension.validate()


if __name__ == "__main__":
    unittest.main()
