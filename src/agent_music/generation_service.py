"""Approval-bound submission of immutable generation contracts."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from typing import Protocol

from agent_music.agent_harness import ToolPolicyError
from agent_music.approval_repository import (
    ApprovalPolicyError,
    ApprovalRepository,
    ApprovalRequest,
    RiskClass,
)
from agent_music.backend_routing import (
    DEFAULT_BACKEND_POLICIES,
    BackendIntent,
    BackendOption,
    BackendPolicy,
    propose_backends,
)
from agent_music.creative import (
    ApprovedGenerationContract,
    CreativePlanningError,
    blueprint_from_json,
    brief_from_json,
    lyrics_from_json,
    pin_accepted_contract,
    pin_working_contract,
)
from agent_music.domain import Blueprint, Brief, JsonObject, Lyrics, ProjectId, SectionId, UserId
from agent_music.generation import (
    MusicGenerationRequest,
    TakeSpec,
    VocalMode,
    request_to_json,
)
from agent_music.models import GpuJob
from agent_music.project_repository import ProjectRepository, canonical_json


class JobSubmitter(Protocol):
    """Narrow durable-job boundary used by the generation service."""

    def enqueue(
        self,
        *,
        user_id: str,
        kind: str,
        payload: dict[str, object],
        idempotency_key: str | None = None,
        max_active_jobs: int | None = None,
    ) -> GpuJob: ...


@dataclass(frozen=True, slots=True)
class GenerationCandidate:
    """One exact backend request derived from immutable project revisions."""

    contract: ApprovedGenerationContract
    request: MusicGenerationRequest
    request_checksum: str
    backend: BackendOption


def generation_request_checksum(request: MusicGenerationRequest) -> str:
    """Hash every exact backend, revision, setting, prompt, lyric, and seed field."""

    return hashlib.sha256(canonical_json(request_to_json(request)).encode("utf-8")).hexdigest()


def generation_approval_action(request_checksum: str) -> str:
    """Bind approval to one immutable, fully compiled generation request."""

    return f"music.generate:{request_checksum}"


def build_generation_candidates(
    repository: ProjectRepository,
    *,
    owner_id: UserId,
    project_id: ProjectId,
    policies: tuple[BackendPolicy, ...] = DEFAULT_BACKEND_POLICIES,
    use_working_contract: bool = False,
) -> tuple[GenerationCandidate, ...]:
    """Compile exact requests from accepted or current working revisions."""

    contract_builder = pin_working_contract if use_working_contract else pin_accepted_contract
    contract = contract_builder(repository, owner_id=owner_id, project_id=project_id)
    brief = brief_from_json(
        repository.revision_payload(
            repository.get_revision(
                owner_id=owner_id,
                project_id=project_id,
                revision_id=contract.brief_revision_id,
            )
        )
    )
    blueprint = blueprint_from_json(
        repository.revision_payload(
            repository.get_revision(
                owner_id=owner_id,
                project_id=project_id,
                revision_id=contract.blueprint_revision_id,
            )
        )
    )
    lyrics = (
        lyrics_from_json(
            repository.revision_payload(
                repository.get_revision(
                    owner_id=owner_id,
                    project_id=project_id,
                    revision_id=contract.lyrics_revision_id,
                )
            )
        )
        if contract.lyrics_revision_id is not None
        else None
    )
    plan_payload = repository.revision_payload(
        repository.get_revision(
            owner_id=owner_id,
            project_id=project_id,
            revision_id=contract.plan_revision_id,
        )
    )
    operation = _generation_operation(_required_string(plan_payload, "operation"))
    take_count = _required_integer(plan_payload, "take_count")
    settings = _required_object(plan_payload, "settings")
    duration = _required_number(settings, "duration_seconds")
    seeds = _integer_list(settings, "variation_seeds", expected=take_count)
    labels = _string_list(settings, "variation_labels", expected=take_count)
    vocal_mode = (
        VocalMode.INSTRUMENTAL if brief.vocal.casefold() == "instrumental" else VocalMode.VOCAL
    )
    proposal = propose_backends(
        BackendIntent(operation, brief.language, vocal_mode, duration),
        policies=policies,
    )
    source_revision_ids = (
        contract.brief_revision_id,
        contract.blueprint_revision_id,
        *((contract.lyrics_revision_id,) if contract.lyrics_revision_id is not None else ()),
        contract.plan_revision_id,
    )
    prompt = _generation_prompt(brief, blueprint)
    lyric_text = _generation_lyrics(lyrics, blueprint) if lyrics is not None else None
    candidates: list[GenerationCandidate] = []
    for backend in proposal.options:
        identity_payload: JsonObject = {
            "project_id": str(project_id),
            "contract_checksum": contract.checksum,
            "backend_id": backend.backend_id,
            "backend_revision": backend.backend_revision,
        }
        request_id = (
            "gen_"
            + hashlib.sha256(canonical_json(identity_payload).encode("utf-8")).hexdigest()[:32]
        )
        request = MusicGenerationRequest(
            schema_version=1,
            request_id=request_id,
            project_id=project_id,
            contract_checksum=contract.checksum,
            source_revision_ids=source_revision_ids,
            backend_id=backend.backend_id,
            backend_revision=backend.backend_revision,
            operation=operation,
            language=brief.language,
            vocal_mode=vocal_mode,
            prompt=prompt,
            lyrics=lyric_text,
            duration_seconds=duration,
            takes=tuple(
                TakeSpec(
                    take_id=f"take_{index + 1:02d}",
                    label=label,
                    seed=seed,
                    settings={"variation": label},
                )
                for index, (seed, label) in enumerate(zip(seeds, labels, strict=True))
            ),
        )
        request.validate()
        candidates.append(
            GenerationCandidate(
                contract,
                request,
                generation_request_checksum(request),
                backend,
            )
        )
    return tuple(candidates)


class GenerationSubmissionService:
    """Require exact client approval before enqueuing expensive music work."""

    def __init__(self, approvals: ApprovalRepository, jobs: JobSubmitter) -> None:
        self._approvals = approvals
        self._jobs = jobs

    def propose_approval(
        self,
        *,
        user_id: UserId,
        candidate: GenerationCandidate,
        approval_id: str | None = None,
    ) -> ApprovalRequest:
        """Create a pending GPU approval for one exact compiled request."""

        candidate.request.validate()
        if candidate.request.project_id != candidate.contract.project_id:
            raise ToolPolicyError("Generation candidate project binding is invalid")
        if candidate.request.contract_checksum != candidate.contract.checksum:
            raise ToolPolicyError("Generation candidate contract binding is invalid")
        if candidate.request_checksum != generation_request_checksum(candidate.request):
            raise ToolPolicyError("Generation candidate checksum is invalid")
        if (
            candidate.backend.backend_id != candidate.request.backend_id
            or candidate.backend.backend_revision != candidate.request.backend_revision
        ):
            raise ToolPolicyError("Generation candidate backend binding is invalid")
        request = ApprovalRequest(
            approval_id or f"approval_{uuid.uuid4().hex}",
            generation_approval_action(candidate.request_checksum),
            RiskClass.GPU,
            candidate.contract.project_id,
            user_id,
        )
        return self._approvals.propose(request)

    def submit(
        self,
        *,
        user_id: UserId,
        contract: ApprovedGenerationContract,
        request: MusicGenerationRequest,
        approval_id: str,
        idempotency_key: str,
        max_active_jobs: int | None = None,
    ) -> GpuJob:
        """Queue an exact approved request without changing backend or content."""

        request.validate()
        if request.project_id != contract.project_id:
            raise ToolPolicyError("Generation request project does not match approval")
        if request.contract_checksum != contract.checksum:
            raise ToolPolicyError("Generation request changed after approval")
        expected_revisions = (
            contract.brief_revision_id,
            contract.blueprint_revision_id,
            *((contract.lyrics_revision_id,) if contract.lyrics_revision_id is not None else ()),
            contract.plan_revision_id,
        )
        if request.source_revision_ids != expected_revisions:
            raise ToolPolicyError("Generation request revisions changed after approval")
        try:
            self._approvals.require_approved(
                approval_id=approval_id,
                user_id=user_id,
                project_id=contract.project_id,
                action=generation_approval_action(generation_request_checksum(request)),
                risk=RiskClass.GPU,
            )
        except ApprovalPolicyError as error:
            raise ToolPolicyError(str(error)) from error
        return self._jobs.enqueue(
            user_id=str(user_id),
            kind="music.generate",
            payload={
                "approval_id": approval_id,
                "generation_request_checksum": generation_request_checksum(request),
                "generation_request": request_to_json(request),
                "plan_revision_id": str(contract.plan_revision_id),
            },
            idempotency_key=idempotency_key,
            max_active_jobs=max_active_jobs,
        )


def _generation_operation(operation: str) -> str:
    aliases = {"text_to_music": "text2music", "text2music": "text2music"}
    return aliases.get(operation, operation)


def _generation_prompt(brief: Brief, blueprint: Blueprint) -> str:
    section_summary = "; ".join(
        (
            f"{section.name}: {', '.join(section.instrumentation) or 'open instrumentation'}, "
            f"{section.delivery} delivery"
        )
        for section in blueprint.sections
    )
    parts = [
        brief.concept,
        ", ".join((*brief.genres, *brief.moods)),
        brief.style_description,
        f"vocal: {brief.vocal}",
        f"sections: {section_summary}",
    ]
    if brief.tempo_bpm is not None:
        parts.append(f"tempo: {brief.tempo_bpm} BPM")
    if brief.exclusions:
        parts.append(f"avoid: {', '.join(brief.exclusions)}")
    return ". ".join(part.strip(" .") for part in parts if part.strip(" ."))


def _generation_lyrics(lyrics: Lyrics, blueprint: Blueprint) -> str:
    names = {section.id: section.name for section in blueprint.sections}
    grouped: list[str] = []
    current: SectionId | None = None
    for line in lyrics.lines:
        if line.section_id != current:
            grouped.append(f"[{names.get(line.section_id, str(line.section_id))}]")
            current = line.section_id
        grouped.append(line.text)
    text = "\n".join(grouped).strip()
    if not text:
        raise CreativePlanningError("Accepted vocal lyrics are empty")
    return text


def _required_string(payload: JsonObject, name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value.strip():
        raise CreativePlanningError(f"Generation plan {name} is required")
    return value


def _required_integer(payload: JsonObject, name: str) -> int:
    value = payload.get(name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise CreativePlanningError(f"Generation plan {name} must be an integer")
    return value


def _required_number(payload: JsonObject, name: str) -> float:
    value = payload.get(name)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise CreativePlanningError(f"Generation plan {name} must be a number")
    return float(value)


def _required_object(payload: JsonObject, name: str) -> JsonObject:
    value = payload.get(name)
    if not isinstance(value, dict):
        raise CreativePlanningError(f"Generation plan {name} must be an object")
    return value


def _integer_list(payload: JsonObject, name: str, *, expected: int) -> tuple[int, ...]:
    value = payload.get(name)
    if not isinstance(value, list) or len(value) != expected:
        raise CreativePlanningError(f"Generation plan {name} must contain {expected} values")
    result: list[int] = []
    for item in value:
        if not isinstance(item, int) or isinstance(item, bool):
            raise CreativePlanningError(f"Generation plan {name} must contain integers")
        result.append(item)
    return tuple(result)


def _string_list(payload: JsonObject, name: str, *, expected: int) -> tuple[str, ...]:
    value = payload.get(name)
    if not isinstance(value, list) or len(value) != expected:
        raise CreativePlanningError(f"Generation plan {name} must contain {expected} values")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise CreativePlanningError(f"Generation plan {name} must contain strings")
        result.append(item)
    return tuple(result)
