"""Versioned, provenance-reviewed Vietnamese benchmark contracts."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from importlib.resources import files
from typing import Any, cast

from agent_music.domain import JsonObject, JsonValue, validate_identifier

BENCHMARK_RESOURCE = "benchmarks/vietnamese_s10_v1.json"
MINIMUM_BENCHMARK_CASES = 200
_CHECKSUM = re.compile(r"^[0-9a-f]{64}$")
_SENSITIVE_TEXT = re.compile(
    r"(?:authorization\s*:|api[_-]?key|bearer\s+[a-z0-9._-]+|"
    r"(?:[a-z]:\\|/home/|/users/|/tmp/)[^\s]*)",
    re.IGNORECASE,
)


class BenchmarkValidationError(ValueError):
    """A benchmark version is mutable, incomplete, or unsafe to publish."""


@dataclass(frozen=True, slots=True)
class BenchmarkCase:
    """One frozen project-authored prompt with explicit coverage metadata."""

    case_id: str
    subset: str
    language: str
    region: str
    register: str
    genres: tuple[str, ...]
    moods: tuple[str, ...]
    tempo_bpm: int
    duration_seconds: float
    concept: str
    vocal: str
    structure: tuple[str, ...]
    code_switch: bool
    constraints: tuple[str, ...]
    direct_prompt_baseline: str
    source: str
    license_id: str
    permitted_uses: tuple[str, ...]
    privacy: str

    def validate(self) -> None:
        """Validate identifiers, bounded text, coverage labels, and provenance."""

        validate_identifier(self.case_id)
        if self.subset not in {"calibration", "development", "evaluation"}:
            raise BenchmarkValidationError("Benchmark subset is invalid")
        if self.language != "vi":
            raise BenchmarkValidationError("S10 benchmark cases must use language vi")
        if self.region not in {"north", "central", "south", "mixed"}:
            raise BenchmarkValidationError("Benchmark region is invalid")
        if not 2 <= len(self.register) <= 64:
            raise BenchmarkValidationError("Benchmark register is invalid")
        if not self.genres or len(self.genres) > 4:
            raise BenchmarkValidationError("Benchmark genres must contain one to four values")
        if not self.moods or len(self.moods) > 4:
            raise BenchmarkValidationError("Benchmark moods must contain one to four values")
        if not 40 <= self.tempo_bpm <= 220:
            raise BenchmarkValidationError("Benchmark tempo is outside 40 to 220 BPM")
        if not math.isfinite(self.duration_seconds) or not 30 <= self.duration_seconds <= 360:
            raise BenchmarkValidationError("Benchmark duration is outside 30 to 360 seconds")
        for value, label, maximum in (
            (self.concept, "concept", 1_000),
            (self.vocal, "vocal", 512),
            (self.direct_prompt_baseline, "direct prompt", 2_000),
            (self.source, "source", 128),
            (self.license_id, "license", 128),
        ):
            if not value.strip() or len(value) > maximum:
                raise BenchmarkValidationError(f"Benchmark {label} is empty or too long")
            if _SENSITIVE_TEXT.search(value):
                raise BenchmarkValidationError(f"Benchmark {label} contains sensitive material")
        if not 3 <= len(self.structure) <= 12:
            raise BenchmarkValidationError("Benchmark structure must contain 3 to 12 sections")
        if not self.constraints or not self.permitted_uses:
            raise BenchmarkValidationError("Benchmark rights and use constraints are required")
        if self.privacy != "public_synthetic":
            raise BenchmarkValidationError(
                "Tracked benchmark content must be public synthetic data"
            )

    def to_json(self) -> JsonObject:
        """Return a canonical JSON-compatible case object."""

        return {
            "case_id": self.case_id,
            "subset": self.subset,
            "language": self.language,
            "region": self.region,
            "register": self.register,
            "genres": list(self.genres),
            "moods": list(self.moods),
            "tempo_bpm": self.tempo_bpm,
            "duration_seconds": self.duration_seconds,
            "concept": self.concept,
            "vocal": self.vocal,
            "structure": list(self.structure),
            "code_switch": self.code_switch,
            "constraints": list(self.constraints),
            "direct_prompt_baseline": self.direct_prompt_baseline,
            "source": self.source,
            "license_id": self.license_id,
            "permitted_uses": list(self.permitted_uses),
            "privacy": self.privacy,
        }


@dataclass(frozen=True, slots=True)
class BenchmarkDataset:
    """One immutable ordered benchmark version with a canonical checksum."""

    dataset_id: str
    version: str
    title: str
    provenance: str
    license_id: str
    permitted_uses: tuple[str, ...]
    created_at: str
    cases: tuple[BenchmarkCase, ...]
    checksum: str

    def validate(self) -> None:
        """Validate coverage and verify the declared immutable checksum."""

        validate_identifier(self.dataset_id)
        if not re.fullmatch(r"[1-9][0-9]*\.[0-9]+\.[0-9]+", self.version):
            raise BenchmarkValidationError("Benchmark version must use semantic versioning")
        if len(self.cases) < MINIMUM_BENCHMARK_CASES:
            raise BenchmarkValidationError("S10 benchmark must contain at least 200 cases")
        if len({case.case_id for case in self.cases}) != len(self.cases):
            raise BenchmarkValidationError("Benchmark case identifiers must be unique")
        for case in self.cases:
            case.validate()
            if case.license_id != self.license_id:
                raise BenchmarkValidationError("Case license differs from dataset license")
            if not set(case.permitted_uses).issubset(self.permitted_uses):
                raise BenchmarkValidationError("Case permitted use exceeds dataset declaration")
        coverage = benchmark_coverage(self.cases)
        for name, minimum in (("regions", 4), ("registers", 6), ("genres", 9)):
            if len(cast(dict[str, int], coverage[name])) < minimum:
                raise BenchmarkValidationError(f"Benchmark {name} coverage is insufficient")
        if (
            _coverage_count(coverage, "code_switch_true") < 30
            or _coverage_count(coverage, "code_switch_false") < 100
        ):
            raise BenchmarkValidationError("Benchmark code-switch coverage is insufficient")
        if not _CHECKSUM.fullmatch(self.checksum):
            raise BenchmarkValidationError("Benchmark checksum format is invalid")
        expected = benchmark_checksum(self.payload(include_checksum=False))
        if self.checksum != expected:
            raise BenchmarkValidationError("Benchmark checksum does not match frozen content")

    def payload(self, *, include_checksum: bool = True) -> JsonObject:
        """Return the complete dataset payload in its canonical field structure."""

        payload: JsonObject = {
            "schema_version": 1,
            "dataset_id": self.dataset_id,
            "version": self.version,
            "title": self.title,
            "provenance": self.provenance,
            "license_id": self.license_id,
            "permitted_uses": list(self.permitted_uses),
            "created_at": self.created_at,
            "cases": [case.to_json() for case in self.cases],
        }
        if include_checksum:
            payload["checksum"] = self.checksum
        return payload


def canonical_json(value: JsonValue | JsonObject) -> str:
    """Serialize finite JSON deterministically for hashes and evidence files."""

    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def benchmark_checksum(payload: JsonObject) -> str:
    """Hash a dataset payload that omits its own checksum field."""

    if "checksum" in payload:
        raise BenchmarkValidationError("Checksum input must omit the checksum field")
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def benchmark_coverage(cases: tuple[BenchmarkCase, ...]) -> JsonObject:
    """Return fixed-dimension coverage counts without creative content."""

    regions: dict[str, int] = {}
    registers: dict[str, int] = {}
    genres: dict[str, int] = {}
    subsets: dict[str, int] = {}
    for case in cases:
        regions[case.region] = regions.get(case.region, 0) + 1
        registers[case.register] = registers.get(case.register, 0) + 1
        subsets[case.subset] = subsets.get(case.subset, 0) + 1
        for genre in case.genres:
            genres[genre] = genres.get(genre, 0) + 1
    return {
        "case_count": len(cases),
        "regions": cast(dict[str, JsonValue], dict(sorted(regions.items()))),
        "registers": cast(dict[str, JsonValue], dict(sorted(registers.items()))),
        "genres": cast(dict[str, JsonValue], dict(sorted(genres.items()))),
        "subsets": cast(dict[str, JsonValue], dict(sorted(subsets.items()))),
        "code_switch_true": sum(case.code_switch for case in cases),
        "code_switch_false": sum(not case.code_switch for case in cases),
    }


def load_vietnamese_benchmark() -> BenchmarkDataset:
    """Load and validate the packaged S10 benchmark version."""

    resource = files("agent_music").joinpath(BENCHMARK_RESOURCE)
    payload = json.loads(resource.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise BenchmarkValidationError("Benchmark resource root must be an object")
    dataset = benchmark_from_payload(cast(dict[str, Any], payload))
    dataset.validate()
    return dataset


def _coverage_count(coverage: JsonObject, name: str) -> int:
    value = coverage.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise BenchmarkValidationError(f"Benchmark coverage {name} must be an integer")
    return value


def benchmark_from_payload(payload: dict[str, Any]) -> BenchmarkDataset:
    """Decode one untrusted benchmark payload without accepting unknown shapes."""

    expected = {
        "schema_version",
        "dataset_id",
        "version",
        "title",
        "provenance",
        "license_id",
        "permitted_uses",
        "created_at",
        "cases",
        "checksum",
    }
    if set(payload) != expected or payload.get("schema_version") != 1:
        raise BenchmarkValidationError("Benchmark resource fields are invalid")
    raw_cases = payload.get("cases")
    if not isinstance(raw_cases, list):
        raise BenchmarkValidationError("Benchmark cases must be a list")
    return BenchmarkDataset(
        dataset_id=_text(payload, "dataset_id"),
        version=_text(payload, "version"),
        title=_text(payload, "title"),
        provenance=_text(payload, "provenance"),
        license_id=_text(payload, "license_id"),
        permitted_uses=_strings(payload, "permitted_uses"),
        created_at=_text(payload, "created_at"),
        cases=tuple(_case(item) for item in raw_cases),
        checksum=_text(payload, "checksum"),
    )


def _case(value: object) -> BenchmarkCase:
    if not isinstance(value, dict):
        raise BenchmarkValidationError("Benchmark case must be an object")
    payload = cast(dict[str, Any], value)
    expected = {
        "case_id",
        "subset",
        "language",
        "region",
        "register",
        "genres",
        "moods",
        "tempo_bpm",
        "duration_seconds",
        "concept",
        "vocal",
        "structure",
        "code_switch",
        "constraints",
        "direct_prompt_baseline",
        "source",
        "license_id",
        "permitted_uses",
        "privacy",
    }
    if set(payload) != expected:
        raise BenchmarkValidationError("Benchmark case fields are invalid")
    tempo = payload.get("tempo_bpm")
    duration = payload.get("duration_seconds")
    code_switch = payload.get("code_switch")
    if isinstance(tempo, bool) or not isinstance(tempo, int):
        raise BenchmarkValidationError("Benchmark tempo must be an integer")
    if isinstance(duration, bool) or not isinstance(duration, int | float):
        raise BenchmarkValidationError("Benchmark duration must be numeric")
    if not isinstance(code_switch, bool):
        raise BenchmarkValidationError("Benchmark code-switch flag must be boolean")
    return BenchmarkCase(
        case_id=_text(payload, "case_id"),
        subset=_text(payload, "subset"),
        language=_text(payload, "language"),
        region=_text(payload, "region"),
        register=_text(payload, "register"),
        genres=_strings(payload, "genres"),
        moods=_strings(payload, "moods"),
        tempo_bpm=tempo,
        duration_seconds=float(duration),
        concept=_text(payload, "concept"),
        vocal=_text(payload, "vocal"),
        structure=_strings(payload, "structure"),
        code_switch=code_switch,
        constraints=_strings(payload, "constraints"),
        direct_prompt_baseline=_text(payload, "direct_prompt_baseline"),
        source=_text(payload, "source"),
        license_id=_text(payload, "license_id"),
        permitted_uses=_strings(payload, "permitted_uses"),
        privacy=_text(payload, "privacy"),
    )


def _text(payload: dict[str, Any], name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str):
        raise BenchmarkValidationError(f"Benchmark {name} must be text")
    return value


def _strings(payload: dict[str, Any], name: str) -> tuple[str, ...]:
    value = payload.get(name)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise BenchmarkValidationError(f"Benchmark {name} must be a string list")
    return tuple(cast(list[str], value))
