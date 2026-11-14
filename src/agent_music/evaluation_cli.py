"""Operator CLI for immutable S10 benchmark and blinded evaluation workflows."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import cast

from agent_music.config import HarnessSettings
from agent_music.domain import JsonObject, UserId
from agent_music.evaluation import (
    EvaluationCandidate,
    ExperimentArm,
    PairwisePreference,
    PairwiseRating,
    RatingSource,
    RubricScores,
    preregister_experiment,
)
from agent_music.evaluation_benchmark import benchmark_coverage, canonical_json
from agent_music.evaluation_repository import create_metric_record
from agent_music.evaluation_repository_factory import build_evaluation_repository
from agent_music.evaluation_service import EvaluationService
from agent_music.evaluation_telemetry import build_evaluation_telemetry


def configure_evaluation_parser(parser: argparse.ArgumentParser) -> None:
    """Attach the complete evaluation command tree to the primary CLI."""

    commands = parser.add_subparsers(dest="evaluation_command", required=True)
    benchmark = commands.add_parser("benchmark", help="Inspect the frozen S10 benchmark")
    benchmark.add_argument("--output", type=Path)

    preregister = commands.add_parser("preregister", help="Register a frozen comparison")
    preregister.add_argument("--owner", required=True)
    preregister.add_argument("--input", required=True, type=Path)

    candidate = commands.add_parser(
        "register-candidate",
        help="Bind an immutable take to one preregistered arm",
    )
    candidate.add_argument("--owner", required=True)
    candidate.add_argument("--input", required=True, type=Path)

    assignment = commands.add_parser(
        "create-assignment",
        help="Create one deterministic order-balanced blind pair",
    )
    assignment.add_argument("--owner", required=True)
    assignment.add_argument("--assignment-id", required=True)
    assignment.add_argument("--experiment-id", required=True)
    assignment.add_argument("--pair-id", required=True)
    assignment.add_argument("--case-id", required=True)
    assignment.add_argument("--reviewer-id", required=True)
    assignment.add_argument("--first-candidate-id", required=True)
    assignment.add_argument("--second-candidate-id", required=True)
    assignment.add_argument("--created-at", required=True, type=float)

    rating = commands.add_parser("rate", help="Submit one final consented blind rating")
    rating.add_argument("--owner", required=True)
    rating.add_argument("--input", required=True, type=Path)

    metric = commands.add_parser("record-metric", help="Register one checksummed metric")
    metric.add_argument("--owner", required=True)
    metric.add_argument("--input", required=True, type=Path)

    report = commands.add_parser("report", help="Build and publish a reproducible report")
    report.add_argument("--owner", required=True)
    report.add_argument("--experiment-id", required=True)
    report.add_argument("--report-id", required=True)
    report.add_argument("--created-at", required=True, type=float)
    report.add_argument("--json-output", type=Path)
    report.add_argument("--markdown-output", type=Path)

    listing = commands.add_parser("list", help="List owned evaluation experiments")
    listing.add_argument("--owner", required=True)
    listing.add_argument("--limit", type=int, default=100)


def run_evaluation_command(settings: HarnessSettings, args: argparse.Namespace) -> int:
    """Execute one sanitized evaluation command against configured durable storage."""

    repository = build_evaluation_repository(settings)
    telemetry = build_evaluation_telemetry(settings)
    service = EvaluationService(repository)
    try:
        command = str(args.evaluation_command)
        if command == "benchmark":
            payload = service.benchmark.payload()
            if args.output is not None:
                _write_text_atomic(args.output, _pretty_json(payload))
            summary = {
                "dataset_id": service.benchmark.dataset_id,
                "version": service.benchmark.version,
                "checksum": service.benchmark.checksum,
                "coverage": benchmark_coverage(service.benchmark.cases),
            }
            print(_compact_json(cast(JsonObject, summary)))
            return 0
        owner_id = UserId(str(args.owner))
        if command == "preregister":
            payload = _load_object(args.input)
            _require_fields(
                payload,
                {
                    "experiment_id",
                    "dataset_id",
                    "dataset_checksum",
                    "subset",
                    "arms",
                    "hypothesis",
                    "primary_outcome",
                    "population",
                    "confidence_level",
                    "minimum_native_ratings_per_pair",
                    "random_seed",
                    "created_at",
                },
            )
            spec = preregister_experiment(
                experiment_id=_text(payload, "experiment_id"),
                dataset_id=_text(payload, "dataset_id"),
                dataset_checksum=_text(payload, "dataset_checksum"),
                subset=_text(payload, "subset"),
                arms=tuple(ExperimentArm(item) for item in _strings(payload, "arms")),
                hypothesis=_text(payload, "hypothesis"),
                primary_outcome=_text(payload, "primary_outcome"),
                population=_text(payload, "population"),
                confidence_level=_number(payload, "confidence_level"),
                minimum_native_ratings_per_pair=_integer(
                    payload, "minimum_native_ratings_per_pair"
                ),
                random_seed=_integer(payload, "random_seed"),
                created_at=_number(payload, "created_at"),
            )
            print(_compact_json(service.preregister(owner_id=owner_id, spec=spec).payload()))
            return 0
        if command == "register-candidate":
            payload = _load_object(args.input)
            _require_fields(
                payload,
                {
                    "candidate_id",
                    "experiment_id",
                    "experiment_checksum",
                    "case_id",
                    "arm",
                    "project_id",
                    "take_id",
                    "audio_artifact_id",
                    "audio_sha256",
                    "manifest_sha256",
                    "created_at",
                },
            )
            candidate = EvaluationCandidate(
                candidate_id=_text(payload, "candidate_id"),
                experiment_id=_text(payload, "experiment_id"),
                experiment_checksum=_text(payload, "experiment_checksum"),
                case_id=_text(payload, "case_id"),
                arm=ExperimentArm(_text(payload, "arm")),
                project_id=_text(payload, "project_id"),
                take_id=_text(payload, "take_id"),
                audio_artifact_id=_text(payload, "audio_artifact_id"),
                audio_sha256=_text(payload, "audio_sha256"),
                manifest_sha256=_text(payload, "manifest_sha256"),
                created_at=_number(payload, "created_at"),
            )
            registered = service.register_candidate(owner_id=owner_id, candidate=candidate)
            print(_compact_json(registered.to_json()))
            return 0
        if command == "create-assignment":
            assignment = service.create_assignment(
                owner_id=owner_id,
                assignment_id=str(args.assignment_id),
                experiment_id=str(args.experiment_id),
                pair_id=str(args.pair_id),
                case_id=str(args.case_id),
                reviewer_id=str(args.reviewer_id),
                first_candidate_id=str(args.first_candidate_id),
                second_candidate_id=str(args.second_candidate_id),
                created_at=float(args.created_at),
            )
            print(_compact_json(assignment.public_payload()))
            return 0
        if command == "rate":
            payload = _load_object(args.input)
            _require_fields(
                payload,
                {
                    "rating_id",
                    "assignment_id",
                    "reviewer_id",
                    "source",
                    "reviewer_region",
                    "consented",
                    "preference",
                    "sample_a_scores",
                    "sample_b_scores",
                    "note",
                    "submitted_at",
                },
            )
            rating = PairwiseRating(
                rating_id=_text(payload, "rating_id"),
                assignment_id=_text(payload, "assignment_id"),
                reviewer_id=_text(payload, "reviewer_id"),
                source=RatingSource(_text(payload, "source")),
                reviewer_region=_optional_text(payload, "reviewer_region"),
                consented=_boolean(payload, "consented"),
                preference=PairwisePreference(_text(payload, "preference")),
                sample_a_scores=_rubric(payload, "sample_a_scores"),
                sample_b_scores=_rubric(payload, "sample_b_scores"),
                note=_optional_text(payload, "note"),
                submitted_at=_number(payload, "submitted_at"),
            )
            submitted = service.submit_rating(owner_id=owner_id, rating=rating)
            telemetry.record(
                "rating_submitted",
                {
                    "native_declared": submitted.source is RatingSource.NATIVE_HUMAN,
                    "note_supplied": submitted.note is not None,
                },
            )
            print(_compact_json({"rating_id": submitted.rating_id, "status": "recorded"}))
            return 0
        if command == "record-metric":
            payload = _load_object(args.input)
            _require_fields(
                payload,
                {
                    "metric_id",
                    "experiment_id",
                    "candidate_id",
                    "metric_type",
                    "payload",
                    "created_at",
                },
            )
            record = create_metric_record(
                metric_id=_text(payload, "metric_id"),
                experiment_id=_text(payload, "experiment_id"),
                candidate_id=_text(payload, "candidate_id"),
                metric_type=_text(payload, "metric_type"),
                payload=_object(payload, "payload"),
                created_at=_number(payload, "created_at"),
            )
            stored = service.record_metric(owner_id=owner_id, record=record)
            print(_compact_json(stored.to_json()))
            return 0
        if command == "report":
            report = service.publish_report(
                owner_id=owner_id,
                experiment_id=str(args.experiment_id),
                report_id=str(args.report_id),
                created_at=float(args.created_at),
            )
            if args.json_output is not None:
                _write_text_atomic(args.json_output, _pretty_json(report.to_json()))
            if args.markdown_output is not None:
                _write_text_atomic(args.markdown_output, report.markdown)
            telemetry.record(
                "report_generated",
                {
                    "eligible_native_ratings": _integer(
                        report.payload, "eligible_native_rating_count"
                    ),
                    "excluded_ratings": _integer(report.payload, "excluded_rating_count"),
                    "claim_eligible": _boolean(report.payload, "claim_eligible"),
                },
            )
            print(
                _compact_json(
                    {
                        "report_id": report.report_id,
                        "checksum": report.checksum,
                        "claim_eligible": report.payload["claim_eligible"],
                    }
                )
            )
            return 0
        if command == "list":
            experiments = repository.list_experiments(owner_id=owner_id, limit=int(args.limit))
            print(
                _compact_json(
                    {
                        "experiments": [
                            {
                                "experiment_id": item.experiment_id,
                                "dataset_checksum": item.dataset_checksum,
                                "subset": item.subset,
                                "checksum": item.checksum,
                                "candidate_count": len(
                                    repository.list_candidates(
                                        owner_id=owner_id,
                                        experiment_id=item.experiment_id,
                                    )
                                ),
                                "rating_count": len(
                                    repository.list_ratings(
                                        owner_id=owner_id,
                                        experiment_id=item.experiment_id,
                                    )
                                ),
                            }
                            for item in experiments
                        ]
                    }
                )
            )
            return 0
        raise ValueError("Unknown evaluation command")
    except Exception:
        print("ERROR: Evaluation command failed", file=sys.stderr)
        return 1
    finally:
        telemetry.close()
        repository.close()


def _load_object(path: Path) -> JsonObject:
    content = path.read_bytes()
    if not content or len(content) > 1_048_576:
        raise ValueError("Evaluation input must contain 1 to 1048576 bytes")
    decoded = json.loads(content.decode("utf-8"))
    if not isinstance(decoded, dict):
        raise ValueError("Evaluation input root must be an object")
    return cast(JsonObject, decoded)


def _write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8", newline="\n")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _compact_json(payload: JsonObject) -> str:
    return canonical_json(payload)


def _pretty_json(payload: JsonObject) -> str:
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True) + "\n"


def _text(payload: JsonObject, name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value:
        raise ValueError(f"Evaluation field {name} must be non-empty text")
    return value


def _optional_text(payload: JsonObject, name: str) -> str | None:
    value = payload.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Evaluation field {name} must be text or null")
    return value


def _number(payload: JsonObject, name: str) -> float:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"Evaluation field {name} must be numeric")
    return float(value)


def _integer(payload: JsonObject, name: str) -> int:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Evaluation field {name} must be an integer")
    return value


def _boolean(payload: JsonObject, name: str) -> bool:
    value = payload.get(name)
    if not isinstance(value, bool):
        raise ValueError(f"Evaluation field {name} must be boolean")
    return value


def _strings(payload: JsonObject, name: str) -> tuple[str, ...]:
    value = payload.get(name)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"Evaluation field {name} must be a string list")
    return tuple(cast(list[str], value))


def _object(payload: JsonObject, name: str) -> JsonObject:
    value = payload.get(name)
    if not isinstance(value, dict):
        raise ValueError(f"Evaluation field {name} must be an object")
    return value


def _rubric(payload: JsonObject, name: str) -> RubricScores:
    value = _object(payload, name)
    _require_fields(
        value,
        {"intelligibility", "tone", "phrasing", "singability", "structure"},
    )
    rubric = RubricScores(
        _integer(value, "intelligibility"),
        _integer(value, "tone"),
        _integer(value, "phrasing"),
        _integer(value, "singability"),
        _integer(value, "structure"),
    )
    rubric.validate()
    return rubric


def _require_fields(payload: JsonObject, expected: set[str]) -> None:
    if set(payload) != expected:
        raise ValueError("Evaluation input fields are invalid")
