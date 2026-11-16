"""Bounded Vietnamese dual-backend experiment contract tests."""

from __future__ import annotations

import unittest

from agent_music.backends.heartmula import HEARTMULA_SOURCE_REVISION
from agent_music.domain import ProjectId, RevisionId
from agent_music.s05_ace_probe import ACE_FLOAT32_REVISION, MODAL_PRICING_SOURCE
from agent_music.s10_vi_experiment import (
    ACE_EXPERIMENT_BACKEND_ID,
    APPROVED_AGGREGATE_CEILING_USD,
    EXPERIMENT_ID,
    HEARTMULA_EXPERIMENT_BACKEND_ID,
    ExperimentalSongContract,
    estimated_aggregate_max_usd,
    experiment_request_checksum,
    validate_experiment_authorization,
    validate_song_contracts,
)


def _song(index: int) -> ExperimentalSongContract:
    revisions = tuple(RevisionId(f"rev_{index}_{name}") for name in ("b", "bp", "l", "p"))
    return ExperimentalSongContract(
        project_id=ProjectId(f"prj_song_{index}"),
        contract_checksum=f"{index + 1:064x}",
        source_revision_ids=revisions,
        plan_revision_id=revisions[-1],
        duration_seconds=30.0,
        tempo_bpm=120 + index,
        prompt=f"private prompt {index}",
        lyrics=f"private lyrics {index}",
        heartmula_seed=41_000 + index,
        ace_seed=42_000 + index,
    )


class S10VietnameseExperimentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.songs = tuple(_song(index) for index in range(5))
        self.checksum = experiment_request_checksum(self.songs)
        self.authorization = {
            "experiment_id": EXPERIMENT_ID,
            "request_checksum": self.checksum,
            "gpu_execution_approved": True,
            "experimental_vietnamese_approved": True,
            "provider_price_prechecked": True,
            "direct_ace_vocal_approved": True,
            "automatic_retry": False,
            "provider_fallback": False,
            "gpu_fallback": False,
            "model_fallback": False,
            "precision_fallback": False,
            "language_fallback": False,
            "reference_media_used": False,
            "provider": "modal",
            "provider_cli_version": "1.6.3",
            "provider_price_source": MODAL_PRICING_SOURCE,
            "estimated_aggregate_max_usd": estimated_aggregate_max_usd(),
            "approved_max_metered_usd": APPROVED_AGGREGATE_CEILING_USD,
            "backend_revisions": {
                HEARTMULA_EXPERIMENT_BACKEND_ID: HEARTMULA_SOURCE_REVISION,
                ACE_EXPERIMENT_BACKEND_ID: ACE_FLOAT32_REVISION,
            },
            "project_count": 5,
        }

    def test_exact_five_song_authorization_passes_below_ceiling(self) -> None:
        self.assertLess(estimated_aggregate_max_usd(), APPROVED_AGGREGATE_CEILING_USD)
        validate_song_contracts(self.songs)
        validate_experiment_authorization(self.authorization, request_checksum=self.checksum)

    def test_authorization_rejects_retry_reference_and_contract_changes(self) -> None:
        for field, value in (
            ("automatic_retry", True),
            ("reference_media_used", True),
            ("request_checksum", "0" * 64),
            ("approved_max_metered_usd", 0.5),
        ):
            with self.subTest(field=field):
                changed = {**self.authorization, field: value}
                with self.assertRaises(ValueError):
                    validate_experiment_authorization(changed, request_checksum=self.checksum)

    def test_song_shape_rejects_duplicates_and_wrong_count(self) -> None:
        with self.assertRaises(ValueError):
            validate_song_contracts(self.songs[:-1])
        with self.assertRaises(ValueError):
            validate_song_contracts((*self.songs[:-1], self.songs[0]))


if __name__ == "__main__":
    unittest.main()
