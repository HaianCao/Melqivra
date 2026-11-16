"""Shared generated and derived take library decoding tests."""

from __future__ import annotations

import unittest
from dataclasses import replace

from agent_music.domain import ProjectId, TakeId
from agent_music.models import GpuJob, JobState
from agent_music.take_library import find_take, takes_from_job


def generation_job() -> GpuJob:
    manifest = {
        "project_id": "prj_music",
        "source_revision_ids": ["rev_brief", "rev_plan"],
        "settings": {"operation": "text2music"},
        "audio": {"duration_seconds": 12.0, "rms_dbfs": -16.0},
    }
    artifact = {
        "id": "art_root_wav",
        "media_type": "audio/wav",
        "size_bytes": 100,
        "sha256": "a" * 64,
    }
    return GpuJob(
        id="job_root",
        user_id="usr_alice",
        kind="music.generate",
        payload={"generation_request": {"project_id": "prj_music"}},
        state=JobState.SUCCEEDED,
        created_at=1.0,
        updated_at=2.0,
        result={
            "generation": {
                "batch_id": "batch_root",
                "takes": [
                    {
                        "take": {
                            "id": "take_root",
                            "plan_revision_id": "rev_plan",
                            "seed": 7,
                            "parent_take_id": None,
                        },
                        "audio_artifact": artifact,
                        "manifest_artifact": {
                            **artifact,
                            "id": "art_root_manifest",
                            "media_type": "application/json",
                        },
                        "manifest": manifest,
                    }
                ],
            }
        },
    )


class TakeLibraryTests(unittest.TestCase):
    def test_root_take_normalizes_lineage_and_source_snapshot(self) -> None:
        entries = takes_from_job(generation_job(), project_id=ProjectId("prj_music"))
        self.assertEqual(1, len(entries))
        entry = entries[0]
        self.assertEqual(entry.id, entry.root_take_id)
        self.assertEqual(0, entry.lineage_depth)
        self.assertIsNone(entry.parent_take_id)
        self.assertEqual("a" * 64, entry.source_snapshot().audio_sha256)

    def test_find_take_collapses_missing_or_other_project(self) -> None:
        self.assertEqual(
            TakeId("take_root"),
            find_take(
                [generation_job()],
                project_id=ProjectId("prj_music"),
                take_id=TakeId("take_root"),
            ).id,
        )
        with self.assertRaises(KeyError):
            find_take(
                [generation_job()],
                project_id=ProjectId("prj_other"),
                take_id=TakeId("take_root"),
            )

    def test_experimental_publication_is_visible_without_normal_generation_route(self) -> None:
        job = generation_job()
        for kind in (
            "music.experiment.publish",
            "music.experiment.full_song_publish",
        ):
            with self.subTest(kind=kind):
                experimental = replace(
                    job,
                    id="job_experimental",
                    kind=kind,
                )
                entries = takes_from_job(experimental, project_id=ProjectId("prj_music"))
                self.assertEqual((TakeId("take_root"),), tuple(item.id for item in entries))


if __name__ == "__main__":
    unittest.main()
