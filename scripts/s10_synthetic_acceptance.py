"""Run the S10 CLI workflow with synthetic evidence and no quality claim."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

from agent_music.domain import JsonObject, JsonValue, ProjectId, UserId
from agent_music.evaluation_telemetry import SqliteEvaluationTelemetrySink
from agent_music.project_repository import SqliteProjectRepository


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    return parser


def _write_json(path: Path, payload: object) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True),
        encoding="utf-8",
    )


def _run_cli(environment: dict[str, str], *arguments: str) -> JsonObject:
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "from agent_music.cli import main; main()",
            "evaluation",
            *arguments,
        ],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="strict",
        timeout=60,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"Evaluation CLI failed with exit {completed.returncode}: {completed.stderr.strip()}"
        )
    output = json.loads(completed.stdout)
    if not isinstance(output, dict):
        raise RuntimeError("Evaluation CLI output must be a JSON object")
    return cast(JsonObject, output)


def _scores(value: int) -> dict[str, int]:
    return {
        "intelligibility": value,
        "tone": value,
        "phrasing": value,
        "singability": value,
        "structure": value,
    }


def _atomic_output(path: Path, payload: JsonObject) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def run() -> JsonObject:
    with tempfile.TemporaryDirectory(prefix="melqivra-s10-synthetic-") as temporary:
        root = Path(temporary)
        database_path = root / "evaluation.db"
        environment = dict(os.environ)
        environment.update(
            {
                "HARNESS_DATABASE_PATH": str(database_path),
                "ARTIFACT_ROOT": str(root / "artifacts"),
                "TRANSFER_ROOT": str(root / "transfers"),
                "COLAB_CLI_CONFIG": str(root / "colab.json"),
                "GPU_RUNNER": "fake",
                "EVALUATION_TELEMETRY_ENABLED": "true",
            }
        )
        owner = UserId("usr_s10_synthetic")
        project_id = ProjectId("prj_s10_synthetic")
        projects = SqliteProjectRepository(database_path)
        try:
            projects.create_project(
                owner_id=owner,
                title="S10 synthetic acceptance",
                project_id=project_id,
                created_at=1.0,
            )
        finally:
            projects.close()

        benchmark_path = root / "benchmark.json"
        benchmark_summary = _run_cli(
            environment,
            "benchmark",
            "--output",
            str(benchmark_path),
        )
        benchmark = json.loads(benchmark_path.read_text(encoding="utf-8"))
        experiment_path = root / "experiment.json"
        _write_json(
            experiment_path,
            {
                "experiment_id": "exp_s10_synthetic",
                "dataset_id": benchmark["dataset_id"],
                "dataset_checksum": benchmark["checksum"],
                "subset": "evaluation",
                "arms": ["no_repair", "focused_repair", "regenerate_all"],
                "hypothesis": "Focused repair improves quality while preserving source context.",
                "primary_outcome": "overall_preference",
                "population": "consenting adult native Vietnamese speakers",
                "confidence_level": 0.95,
                "minimum_native_ratings_per_pair": 3,
                "random_seed": 10,
                "created_at": 2.0,
            },
        )
        experiment = _run_cli(
            environment,
            "preregister",
            "--owner",
            str(owner),
            "--input",
            str(experiment_path),
        )

        candidate_specs = (
            ("candidate_s10_no_repair", "no_repair", "a", "d", 62.0, 0.0, 1.0),
            ("candidate_s10_focused", "focused_repair", "b", "e", 84.0, 2.0, 0.99),
            ("candidate_s10_regenerate", "regenerate_all", "c", "f", 76.0, 8.0, 0.0),
        )
        for index, (
            candidate_id,
            arm,
            audio_hash,
            manifest_hash,
            quality,
            processing_seconds,
            source_preservation,
        ) in enumerate(candidate_specs):
            candidate_path = root / f"{candidate_id}.json"
            _write_json(
                candidate_path,
                {
                    "candidate_id": candidate_id,
                    "experiment_id": "exp_s10_synthetic",
                    "experiment_checksum": experiment["checksum"],
                    "case_id": "s10_vi_097",
                    "arm": arm,
                    "project_id": str(project_id),
                    "take_id": f"take_s10_{arm}",
                    "audio_artifact_id": f"artifact_s10_{arm}",
                    "audio_sha256": audio_hash * 64,
                    "manifest_sha256": manifest_hash * 64,
                    "created_at": 3.0,
                },
            )
            _run_cli(
                environment,
                "register-candidate",
                "--owner",
                str(owner),
                "--input",
                str(candidate_path),
            )
            for metric_type, metric_payload in (
                (
                    "technical_audio",
                    {
                        "technical_quality_score": quality,
                        "alignment_eligible": arm != "no_repair",
                        "clipping_ratio": 0.0,
                    },
                ),
                (
                    "repair_observation",
                    {
                        "quality_score": quality,
                        "processing_seconds": processing_seconds,
                        "source_preservation": source_preservation,
                    },
                ),
            ):
                metric_path = root / f"metric-{index}-{metric_type}.json"
                _write_json(
                    metric_path,
                    {
                        "metric_id": f"metric_s10_{index}_{metric_type}",
                        "experiment_id": "exp_s10_synthetic",
                        "candidate_id": candidate_id,
                        "metric_type": metric_type,
                        "payload": metric_payload,
                        "created_at": 4.0 + index,
                    },
                )
                _run_cli(
                    environment,
                    "record-metric",
                    "--owner",
                    str(owner),
                    "--input",
                    str(metric_path),
                )

        assignment = _run_cli(
            environment,
            "create-assignment",
            "--owner",
            str(owner),
            "--assignment-id",
            "assignment_s10_synthetic",
            "--experiment-id",
            "exp_s10_synthetic",
            "--pair-id",
            "pair_s10_focus_regenerate",
            "--case-id",
            "s10_vi_097",
            "--reviewer-id",
            "reviewer_s10_synthetic",
            "--first-candidate-id",
            "candidate_s10_focused",
            "--second-candidate-id",
            "candidate_s10_regenerate",
            "--created-at",
            "10",
        )
        if "candidate" in json.dumps(assignment):
            raise RuntimeError("Blind assignment output leaked candidate identity")

        rating_path = root / "rating.json"
        _write_json(
            rating_path,
            {
                "rating_id": "rating_s10_synthetic",
                "assignment_id": "assignment_s10_synthetic",
                "reviewer_id": "reviewer_s10_synthetic",
                "source": "synthetic",
                "reviewer_region": None,
                "consented": True,
                "preference": "sample_a",
                "sample_a_scores": _scores(4),
                "sample_b_scores": _scores(3),
                "note": None,
                "submitted_at": 11.0,
            },
        )
        _run_cli(
            environment,
            "rate",
            "--owner",
            str(owner),
            "--input",
            str(rating_path),
        )

        report_path = root / "report.json"
        markdown_path = root / "report.md"
        report_summary = _run_cli(
            environment,
            "report",
            "--owner",
            str(owner),
            "--experiment-id",
            "exp_s10_synthetic",
            "--report-id",
            "report_s10_synthetic",
            "--created-at",
            "12",
            "--json-output",
            str(report_path),
            "--markdown-output",
            str(markdown_path),
        )
        report = json.loads(report_path.read_text(encoding="utf-8"))
        markdown = markdown_path.read_text(encoding="utf-8")
        payload = cast(dict[str, Any], report["payload"])
        if payload["claim_eligible"] is not False:
            raise RuntimeError("Synthetic acceptance became claim eligible")
        if payload["eligible_native_rating_count"] != 0:
            raise RuntimeError("Synthetic acceptance counted as native evidence")
        if payload["excluded_rating_count"] != 1:
            raise RuntimeError("Synthetic rating exclusion count is incorrect")
        if payload["repair_comparison"] is None:
            raise RuntimeError("Repair comparison was not reproduced")
        if "no Vietnamese quality claim" not in markdown:
            raise RuntimeError("Report omitted the explicit quality-claim boundary")

        sink = SqliteEvaluationTelemetrySink(database_path)
        try:
            telemetry = sink.list_events()
        finally:
            sink.close()
        serialized_telemetry = repr(telemetry)
        if str(owner) in serialized_telemetry or "exp_s10_synthetic" in serialized_telemetry:
            raise RuntimeError("Evaluation telemetry leaked identifiers")

        result: JsonObject = {
            "status": "passed",
            "evidence_source": "synthetic_acceptance_only",
            "benchmark": benchmark_summary,
            "experiment_checksum": cast(str, experiment["checksum"]),
            "candidate_count": 3,
            "metric_count": 6,
            "blind_assignment_samples": assignment["samples"],
            "synthetic_rating_count": 1,
            "eligible_native_rating_count": 0,
            "excluded_rating_count": 1,
            "claim_eligible": False,
            "native_speaker_quality_claim": False,
            "repair_comparison_present": True,
            "report_checksum": cast(str, report_summary["checksum"]),
            "telemetry_events": cast(JsonValue, [item.event_name for item in telemetry]),
            "telemetry_contains_identifiers": False,
            "gpu_or_provider_activity": False,
        }
        return result


def main() -> None:
    args = _parser().parse_args()
    result = run()
    if args.output is not None:
        _atomic_output(args.output, result)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
