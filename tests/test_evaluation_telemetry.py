"""Privacy-controlled fixed-cardinality evaluation telemetry tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_music.evaluation_telemetry import (
    EvaluationTelemetryPolicyError,
    PrivacyControlledEvaluationTelemetry,
    SqliteEvaluationTelemetrySink,
)


class EvaluationTelemetryTests(unittest.TestCase):
    def test_disabled_policy_records_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            sink = SqliteEvaluationTelemetrySink(Path(temporary) / "telemetry.db")
            telemetry = PrivacyControlledEvaluationTelemetry(
                sink,
                enabled=False,
                wall_clock=lambda: 10.0,
            )
            try:
                self.assertFalse(
                    telemetry.record(
                        "rating_submitted",
                        {"native_declared": True, "note_supplied": False},
                    )
                )
                self.assertEqual(sink.list_events(), ())
            finally:
                telemetry.close()

    def test_enabled_policy_accepts_only_content_free_allowlisted_measurements(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            sink = SqliteEvaluationTelemetrySink(Path(temporary) / "telemetry.db")
            telemetry = PrivacyControlledEvaluationTelemetry(
                sink,
                enabled=True,
                wall_clock=lambda: 11.0,
            )
            try:
                self.assertTrue(
                    telemetry.record(
                        "report_generated",
                        {
                            "eligible_native_ratings": 0,
                            "excluded_ratings": 12,
                            "claim_eligible": False,
                        },
                    )
                )
                events = sink.list_events()
                self.assertEqual(len(events), 1)
                self.assertNotIn("user", repr(events))
                self.assertNotIn("prompt", repr(events))

                with self.assertRaises(EvaluationTelemetryPolicyError):
                    telemetry.record(
                        "report_generated",
                        {"user_id": 123},
                    )
                with self.assertRaises(EvaluationTelemetryPolicyError):
                    telemetry.record(
                        "rating_submitted",
                        {"note_supplied": "private lyric"},  # type: ignore[dict-item]
                    )
                with self.assertRaises(EvaluationTelemetryPolicyError):
                    telemetry.record("unknown_event", {"claim_eligible": False})
            finally:
                telemetry.close()


if __name__ == "__main__":
    unittest.main()
