"""Bounded 180-second Vietnamese dual-backend pilot contract tests."""

from __future__ import annotations

import unittest

from agent_music.backends.heartmula import HEARTMULA_SOURCE_REVISION
from agent_music.domain import ProjectId, RevisionId
from agent_music.s05_ace_probe import ACE_FLOAT32_REVISION, MODAL_PRICING_SOURCE
from agent_music.s10_vi_experiment import (
    ACE_EXPERIMENT_BACKEND_ID,
    HEARTMULA_EXPERIMENT_BACKEND_ID,
)
from agent_music.s10_vi_full_song_pilot import (
    APPROVED_PHASE1_CEILING_USD,
    EXPERIMENT_ID,
    FullSongPilotContract,
    estimated_aggregate_max_usd,
    pilot_request_checksum,
    song_contract_from_json,
    validate_pilot_authorization,
    validate_pilot_contracts,
)


def _song() -> FullSongPilotContract:
    revisions = tuple(RevisionId(f"rev_full_{name}") for name in ("b", "bp", "l", "p"))
    return FullSongPilotContract(
        project_id=ProjectId("prj_full_song"),
        contract_checksum="1" * 64,
        source_revision_ids=revisions,
        plan_revision_id=revisions[-1],
        duration_seconds=180.0,
        tempo_bpm=122,
        prompt="private full-song prompt",
        lyrics="private full-song lyrics",
        heartmula_seed=51_001,
        ace_seed=52_001,
    )


class S10VietnameseFullSongPilotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.songs = (_song(),)
        self.checksum = pilot_request_checksum(self.songs)
        self.authorization = {
            "experiment_id": EXPERIMENT_ID,
            "request_checksum": self.checksum,
            "gpu_execution_approved": True,
            "experimental_vietnamese_approved": True,
            "provider_price_prechecked": True,
            "direct_ace_vocal_approved": True,
            "full_song_pilot_approved": True,
            "automatic_retry": False,
            "provider_fallback": False,
            "gpu_fallback": False,
            "model_fallback": False,
            "precision_fallback": False,
            "language_fallback": False,
            "reference_media_used": False,
            "lm_used": False,
            "provider": "modal",
            "provider_cli_version": "1.6.3",
            "provider_price_source": MODAL_PRICING_SOURCE,
            "estimated_aggregate_max_usd": estimated_aggregate_max_usd(),
            "approved_max_metered_usd": APPROVED_PHASE1_CEILING_USD,
            "backend_revisions": {
                HEARTMULA_EXPERIMENT_BACKEND_ID: HEARTMULA_SOURCE_REVISION,
                ACE_EXPERIMENT_BACKEND_ID: ACE_FLOAT32_REVISION,
            },
            "project_count": 1,
            "duration_seconds": 180.0,
        }

    def test_exact_two_call_pilot_is_below_approved_ceiling(self) -> None:
        self.assertEqual(0.645212, estimated_aggregate_max_usd())
        self.assertLess(estimated_aggregate_max_usd(), APPROVED_PHASE1_CEILING_USD)
        validate_pilot_contracts(self.songs)
        validate_pilot_authorization(self.authorization, request_checksum=self.checksum)

    def test_private_contract_round_trips_and_rejects_duration_change(self) -> None:
        self.assertEqual(self.songs[0], song_contract_from_json(self.songs[0].to_json()))
        changed = {**self.songs[0].to_json(), "duration_seconds": 179.0}
        with self.assertRaises(ValueError):
            song_contract_from_json(changed)

    def test_authorization_rejects_retry_lm_and_ceiling_changes(self) -> None:
        for field, value in (
            ("automatic_retry", True),
            ("lm_used", True),
            ("approved_max_metered_usd", 0.99),
            ("request_checksum", "0" * 64),
        ):
            with self.subTest(field=field):
                changed = {**self.authorization, field: value}
                with self.assertRaises(ValueError):
                    validate_pilot_authorization(changed, request_checksum=self.checksum)

    def test_pilot_rejects_second_project(self) -> None:
        with self.assertRaises(ValueError):
            validate_pilot_contracts((self.songs[0], self.songs[0]))


if __name__ == "__main__":
    unittest.main()
