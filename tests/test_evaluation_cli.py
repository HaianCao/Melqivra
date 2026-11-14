"""CLI-only S10 preregistration, blind review, and report acceptance test."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from agent_music.cli import _build_parser
from agent_music.config import HarnessSettings
from agent_music.domain import ProjectId, UserId
from agent_music.evaluation_benchmark import load_vietnamese_benchmark
from agent_music.evaluation_cli import run_evaluation_command
from agent_music.evaluation_telemetry import SqliteEvaluationTelemetrySink
from agent_music.project_repository import SqliteProjectRepository


class EvaluationCliTests(unittest.TestCase):
    def test_cli_runs_synthetic_blind_study_without_native_quality_claim(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database_path = root / "evaluation.db"
            settings = HarnessSettings(
                database_path=database_path,
                artifact_root=root / "artifacts",
                transfer_root=root / "transfers",
                colab_cli_config=root / "colab.json",
                runner="fake",
                evaluation_telemetry_enabled=True,
            )
            projects = SqliteProjectRepository(database_path)
            projects.create_project(
                owner_id=UserId("cli_owner"),
                title="CLI evaluation",
                project_id=ProjectId("prj_cli_eval"),
                created_at=1.0,
            )
            projects.close()
            dataset = load_vietnamese_benchmark()
            preregistration = root / "experiment.json"
            _write_json(
                preregistration,
                {
                    "experiment_id": "exp_cli_eval",
                    "dataset_id": dataset.dataset_id,
                    "dataset_checksum": dataset.checksum,
                    "subset": "evaluation",
                    "arms": ["focused_repair", "regenerate_all"],
                    "hypothesis": "Focused repair preserves context.",
                    "primary_outcome": "overall_preference",
                    "population": "consenting adult native Vietnamese speakers",
                    "confidence_level": 0.95,
                    "minimum_native_ratings_per_pair": 3,
                    "random_seed": 10,
                    "created_at": 2.0,
                },
            )
            output = self._run(
                settings,
                "preregister",
                "--owner",
                "cli_owner",
                "--input",
                str(preregistration),
            )
            experiment_checksum = json.loads(output)["checksum"]

            candidates = (
                ("candidate_cli_focus", "focused_repair", "a", "b"),
                ("candidate_cli_regenerate", "regenerate_all", "c", "d"),
            )
            for candidate_id, arm, audio_hash, manifest_hash in candidates:
                candidate_path = root / f"{candidate_id}.json"
                _write_json(
                    candidate_path,
                    {
                        "candidate_id": candidate_id,
                        "experiment_id": "exp_cli_eval",
                        "experiment_checksum": experiment_checksum,
                        "case_id": "s10_vi_097",
                        "arm": arm,
                        "project_id": "prj_cli_eval",
                        "take_id": f"take_{arm}",
                        "audio_artifact_id": f"artifact_{arm}",
                        "audio_sha256": audio_hash * 64,
                        "manifest_sha256": manifest_hash * 64,
                        "created_at": 3.0,
                    },
                )
                self._run(
                    settings,
                    "register-candidate",
                    "--owner",
                    "cli_owner",
                    "--input",
                    str(candidate_path),
                )

            assignment_output = self._run(
                settings,
                "create-assignment",
                "--owner",
                "cli_owner",
                "--assignment-id",
                "assignment_cli",
                "--experiment-id",
                "exp_cli_eval",
                "--pair-id",
                "pair_cli",
                "--case-id",
                "s10_vi_097",
                "--reviewer-id",
                "reviewer_cli",
                "--first-candidate-id",
                "candidate_cli_focus",
                "--second-candidate-id",
                "candidate_cli_regenerate",
                "--created-at",
                "4",
            )
            self.assertNotIn("candidate_cli", assignment_output)
            self.assertEqual(json.loads(assignment_output)["samples"], ["sample_a", "sample_b"])

            rating_path = root / "rating.json"
            _write_json(
                rating_path,
                {
                    "rating_id": "rating_cli",
                    "assignment_id": "assignment_cli",
                    "reviewer_id": "reviewer_cli",
                    "source": "synthetic",
                    "reviewer_region": None,
                    "consented": True,
                    "preference": "sample_a",
                    "sample_a_scores": _scores(4),
                    "sample_b_scores": _scores(3),
                    "note": None,
                    "submitted_at": 5.0,
                },
            )
            self._run(
                settings,
                "rate",
                "--owner",
                "cli_owner",
                "--input",
                str(rating_path),
            )

            report_json = root / "report.json"
            report_markdown = root / "report.md"
            report_output = self._run(
                settings,
                "report",
                "--owner",
                "cli_owner",
                "--experiment-id",
                "exp_cli_eval",
                "--report-id",
                "report_cli",
                "--created-at",
                "6",
                "--json-output",
                str(report_json),
                "--markdown-output",
                str(report_markdown),
            )
            self.assertFalse(json.loads(report_output)["claim_eligible"])
            self.assertIn(
                "no Vietnamese quality claim", report_markdown.read_text(encoding="utf-8")
            )
            report_payload = json.loads(report_json.read_text(encoding="utf-8"))
            self.assertEqual(report_payload["payload"]["eligible_native_rating_count"], 0)
            self.assertEqual(report_payload["payload"]["excluded_rating_count"], 1)

            sink = SqliteEvaluationTelemetrySink(database_path)
            try:
                events = sink.list_events()
            finally:
                sink.close()
            self.assertEqual(
                [event.event_name for event in events], ["rating_submitted", "report_generated"]
            )
            self.assertNotIn("cli_owner", repr(events))
            self.assertNotIn("exp_cli_eval", repr(events))

    @staticmethod
    def _run(settings: HarnessSettings, command: str, *arguments: str) -> str:
        args = _build_parser().parse_args(["evaluation", command, *arguments])
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = run_evaluation_command(settings, args)
        if result != 0:
            raise AssertionError(stderr.getvalue())
        return stdout.getvalue().strip()


def _scores(value: int) -> dict[str, int]:
    return {
        "intelligibility": value,
        "tone": value,
        "phrasing": value,
        "singability": value,
        "structure": value,
    }


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
