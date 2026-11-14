"""CPU-only focused edit execution, publication, and recovery tests."""

from __future__ import annotations

import asyncio
import hashlib
import tempfile
import time
import unittest
import wave
from collections.abc import Callable
from pathlib import Path

from agent_music.approval_repository import InMemoryApprovalRepository
from agent_music.audio_iteration import AudioEditOperation, AudioSelection
from agent_music.audio_iteration_service import (
    AudioIterationSubmissionService,
    build_audio_iteration_candidate,
)
from agent_music.backends.fake_studio import FAKE_STUDIO_DESCRIPTOR
from agent_music.config import HarnessSettings
from agent_music.domain import ProjectId, RevisionId, UserId
from agent_music.generation import (
    MusicGenerationRequest,
    TakeSpec,
    VocalMode,
    request_to_json,
)
from agent_music.models import JobState
from agent_music.scheduler import GpuHarness
from agent_music.take_library import takes_from_job


async def wait_until(predicate: Callable[[], bool], deadline_seconds: float = 5.0) -> None:
    deadline = time.monotonic() + deadline_seconds
    while not predicate():
        if time.monotonic() >= deadline:
            raise TimeoutError("Condition was not reached")
        await asyncio.sleep(0.005)


class AudioIterationExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_focused_edit_preserves_source_and_publishes_lineage(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = HarnessSettings(
                database_path=root / "jobs.db",
                artifact_root=root / "artifacts",
                transfer_root=root / "transfers",
                runner="fake",
                fake_job_seconds=0.001,
                scheduler_poll_seconds=0.005,
                idle_timeout_seconds=1.0,
            )
            harness = GpuHarness(settings)
            await harness.start()
            owner = UserId("usr_audio")
            project_id = ProjectId("prj_audio")
            request = MusicGenerationRequest(
                1,
                "request_audio_root",
                project_id,
                "f" * 64,
                (RevisionId("rev_brief"), RevisionId("rev_plan")),
                FAKE_STUDIO_DESCRIPTOR.backend_id,
                FAKE_STUDIO_DESCRIPTOR.source_revision,
                "text2music",
                "und",
                VocalMode.INSTRUMENTAL,
                "Synthetic source",
                None,
                1.0,
                (
                    TakeSpec("take_one", "one", 11, {}),
                    TakeSpec("take_two", "two", 22, {}),
                ),
            )
            root_job = harness.enqueue(
                user_id=str(owner),
                kind="music.generate",
                payload={
                    "generation_request": request_to_json(request),
                    "plan_revision_id": "rev_plan",
                },
            )
            await wait_until(lambda: harness.store.get(root_job.id).state is JobState.SUCCEEDED)
            completed_root = harness.store.get(root_job.id)
            source = takes_from_job(completed_root, project_id=project_id)[0]
            reader = harness.artifact_reader
            assert reader is not None
            source_before = reader.read_for_owner(
                owner_id=owner,
                artifact_id=source.audio_artifact.id,
            )
            candidate = build_audio_iteration_candidate(
                source=source.source_snapshot(),
                requested_operation=AudioEditOperation.REGENERATE_SECTION,
                selection=AudioSelection(0.25, 0.75, "sec_chorus"),
                instruction="Make only this chorus region brighter.",
                descriptor=FAKE_STUDIO_DESCRIPTOR,
                seed=33,
            )
            approvals = InMemoryApprovalRepository()
            service = AudioIterationSubmissionService(
                approvals,
                harness,
                reader,
                settings.transfer_root,
            )
            approval = service.propose_approval(user_id=owner, candidate=candidate)
            approvals.decide(
                approval_id=approval.approval_id,
                user_id=owner,
                approved=True,
            )
            iteration_job = service.submit(
                user_id=owner,
                candidate=candidate,
                approval_id=approval.approval_id,
                idempotency_key="iteration-contract",
            )
            await wait_until(
                lambda: harness.store.get(iteration_job.id).state is JobState.SUCCEEDED
            )
            completed_iteration = harness.store.get(iteration_job.id)
            derived = takes_from_job(completed_iteration, project_id=project_id)[0]
            source_after = reader.read_for_owner(
                owner_id=owner,
                artifact_id=source.audio_artifact.id,
            )
            derived_audio = reader.read_for_owner(
                owner_id=owner,
                artifact_id=derived.audio_artifact.id,
            )
            self.assertEqual(source_before.content, source_after.content)
            self.assertEqual(source_before.sha256, hashlib.sha256(source_after.content).hexdigest())
            self.assertEqual(source.id, derived.parent_take_id)
            self.assertEqual(source.id, derived.root_take_id)
            self.assertEqual(1, derived.lineage_depth)
            self.assertEqual("regenerate_section", derived.requested_operation)
            self.assertEqual("repaint", derived.executed_operation)
            self._assert_only_range_changed(
                source_before.content,
                derived_audio.content,
                start_seconds=0.25,
                end_seconds=0.75,
            )
            await harness.close()

    @staticmethod
    def _assert_only_range_changed(
        source: bytes,
        derived: bytes,
        *,
        start_seconds: float,
        end_seconds: float,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source_path = Path(temporary) / "source.wav"
            derived_path = Path(temporary) / "derived.wav"
            source_path.write_bytes(source)
            derived_path.write_bytes(derived)
            with wave.open(str(source_path), "rb") as wav:
                rate = wav.getframerate()
                width = wav.getsampwidth() * wav.getnchannels()
                source_frames = wav.readframes(wav.getnframes())
            with wave.open(str(derived_path), "rb") as wav:
                derived_frames = wav.readframes(wav.getnframes())
            start = round(start_seconds * rate) * width
            end = round(end_seconds * rate) * width
            assert source_frames[:start] == derived_frames[:start]
            assert source_frames[end:] == derived_frames[end:]
            assert source_frames[start:end] != derived_frames[start:end]


if __name__ == "__main__":
    unittest.main()
