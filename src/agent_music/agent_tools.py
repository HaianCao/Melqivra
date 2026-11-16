"""Concrete allowlisted S02 project tools for the planner harness."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import cast

from agent_music.agent_harness import ToolContext, ToolDefinition, ToolHandler, ToolRegistry
from agent_music.domain import DocumentType, JsonObject, JsonValue, RevisionId
from agent_music.project_documents import normalize_editable_document
from agent_music.project_repository import ProjectRepository, RevisionConflictError

ReadCollection = Callable[[ToolContext], tuple[JsonObject, ...]]


class ProjectToolService:
    """Bind typed planner capabilities to tenant-scoped project services."""

    def __init__(
        self,
        repository: ProjectRepository,
        *,
        read_takes: ReadCollection | None = None,
        read_jobs: ReadCollection | None = None,
        auto_promote_edits: bool = False,
    ) -> None:
        self._repository = repository
        self._read_takes = read_takes or (lambda context: ())
        self._read_jobs = read_jobs or (lambda context: ())
        self._auto_promote_edits = auto_promote_edits

    def register(
        self,
        registry: ToolRegistry,
        *,
        include_revision_accept: bool = True,
    ) -> None:
        registry.register(
            ToolDefinition(
                "project.read",
                "Read the current project and revision pointers.",
                _object_schema({}),
                self._project_read,
                self._owns_project,
            )
        )
        registry.register(
            ToolDefinition(
                "revision.read",
                "Read one immutable revision by ID.",
                _object_schema({"revision_id": {"type": "string"}}, ("revision_id",)),
                self._revision_read,
                self._owns_project,
            )
        )
        for document_type in (
            DocumentType.BRIEF,
            DocumentType.LYRICS,
            DocumentType.BLUEPRINT,
            DocumentType.GENERATION_PLAN,
        ):
            name = document_type.value
            registry.register(
                ToolDefinition(
                    f"{name}.read",
                    f"Read the working {name} revision.",
                    _object_schema({}),
                    self._document_reader(document_type),
                    self._owns_project,
                )
            )
            registry.register(
                ToolDefinition(
                    f"{name}.edit",
                    f"Append an immutable {name} revision.",
                    _object_schema(
                        {
                            "expected_parent_id": {"type": ["string", "null"]},
                            "reason": {"type": "string"},
                            "payload": _document_payload_schema(document_type),
                        },
                        ("expected_parent_id", "reason", "payload"),
                    ),
                    self._document_editor(document_type),
                    self._owns_project,
                )
            )
        if include_revision_accept:
            registry.register(
                ToolDefinition(
                    "revision.accept",
                    (
                        "Propose acceptance of one reviewed working revision. The server may "
                        "resolve an exact user chat confirmation or the revision's Accept button; "
                        "the planner cannot grant approval itself."
                    ),
                    _object_schema(
                        {
                            "document_type": {"type": "string"},
                            "revision_id": {"type": "string"},
                            "expected_working_id": {"type": "string"},
                        },
                        ("document_type", "revision_id", "expected_working_id"),
                    ),
                    self._revision_accept,
                    self._owns_project,
                    approval_action="revision.accept",
                )
            )
        registry.register(
            ToolDefinition(
                "revision.restore",
                "Restore old content as a new immutable revision.",
                _object_schema(
                    {
                        "source_revision_id": {"type": "string"},
                        "expected_working_id": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    ("source_revision_id", "expected_working_id", "reason"),
                ),
                self._revision_restore,
                self._owns_project,
                approval_action="revision.restore",
            )
        )
        for tool_name, reader in (("takes.list", self._read_takes), ("jobs.list", self._read_jobs)):
            registry.register(
                ToolDefinition(
                    tool_name,
                    f"Read project {tool_name.split('.')[0]}.",
                    _object_schema({}),
                    self._collection_reader(reader),
                    self._owns_project,
                )
            )

    def _owns_project(self, context: ToolContext, arguments: JsonObject) -> bool:
        try:
            self._repository.get_project(
                owner_id=context.user_id,
                project_id=context.project_id,
            )
        except KeyError:
            return False
        return True

    def _project_read(self, context: ToolContext, arguments: JsonObject) -> JsonObject:
        project = self._repository.get_project(
            owner_id=context.user_id, project_id=context.project_id
        )
        index = self._repository.get_index(owner_id=context.user_id, project_id=context.project_id)
        return {
            "project_id": str(project.id),
            "title": project.title,
            "selections": [
                {
                    "document_type": item.document_type.value,
                    "working_revision_id": (
                        str(item.working_revision_id) if item.working_revision_id else None
                    ),
                    "accepted_revision_id": (
                        str(item.accepted_revision_id) if item.accepted_revision_id else None
                    ),
                }
                for item in index.selections
            ],
        }

    def _revision_read(self, context: ToolContext, arguments: JsonObject) -> JsonObject:
        revision_id = RevisionId(_required_string(arguments, "revision_id"))
        revision = self._repository.get_revision(
            owner_id=context.user_id,
            project_id=context.project_id,
            revision_id=revision_id,
        )
        return self._revision_result(context, revision.id)

    @staticmethod
    def _collection_reader(reader: ReadCollection) -> ToolHandler:
        def read(context: ToolContext, arguments: JsonObject) -> JsonObject:
            return {"items": list(reader(context))}

        return read

    def _document_reader(self, document_type: DocumentType) -> ToolHandler:
        def read(context: ToolContext, arguments: JsonObject) -> JsonObject:
            selection = self._selection(context, document_type)
            if selection is None:
                return {"revision_id": None, "payload": None}
            return self._revision_result(context, selection)

        return read

    def _document_editor(self, document_type: DocumentType) -> ToolHandler:
        def edit(context: ToolContext, arguments: JsonObject) -> JsonObject:
            expected_raw = arguments.get("expected_parent_id")
            if isinstance(expected_raw, str) and expected_raw.strip().lower() in {
                "none",
                "null",
            }:
                expected_raw = None
            if expected_raw is not None and not isinstance(expected_raw, str):
                raise TypeError("expected_parent_id must be a string or null")
            payload = arguments.get("payload")
            if not isinstance(payload, dict):
                raise TypeError("payload must be an object")
            current_revision_id = self._selection(context, document_type)
            current_payload = None
            if current_revision_id is not None:
                current_revision = self._repository.get_revision(
                    owner_id=context.user_id,
                    project_id=context.project_id,
                    revision_id=current_revision_id,
                )
                current_payload = self._repository.revision_payload(current_revision)
            proposed_payload = dict(payload)
            document_id = proposed_payload.get("id")
            occupied_document_ids: set[str] = set()
            if current_payload is None:
                index = self._repository.get_index(
                    owner_id=context.user_id,
                    project_id=context.project_id,
                )
                for selection in index.selections:
                    if (
                        selection.document_type == document_type
                        or selection.working_revision_id is None
                    ):
                        continue
                    revision = self._repository.get_revision(
                        owner_id=context.user_id,
                        project_id=context.project_id,
                        revision_id=selection.working_revision_id,
                    )
                    other_id = self._repository.revision_payload(revision).get("id")
                    if isinstance(other_id, str) and other_id.strip():
                        occupied_document_ids.add(other_id)
            if (
                not isinstance(document_id, str)
                or not document_id.strip()
                or document_id in occupied_document_ids
            ):
                current_document_id = (
                    current_payload.get("id") if current_payload is not None else None
                )
                proposed_payload["id"] = (
                    current_document_id
                    if isinstance(current_document_id, str) and current_document_id.strip()
                    else f"doc_{document_type.value}"
                )
            if document_type is DocumentType.LYRICS and current_payload is not None:
                _reject_agent_lyrics_deletion(current_payload, proposed_payload)
            normalized_payload = (
                proposed_payload
                if document_type is DocumentType.GENERATION_PLAN
                else normalize_editable_document(
                    document_type,
                    proposed_payload,
                    current_payload=current_payload,
                )
            )
            try:
                revision = self._repository.commit_revision(
                    owner_id=context.user_id,
                    project_id=context.project_id,
                    document_type=document_type,
                    payload=cast(Mapping[str, JsonValue], normalized_payload),
                    expected_working_revision_id=(
                        RevisionId(expected_raw) if isinstance(expected_raw, str) else None
                    ),
                    actor=context.actor,
                    reason=_required_string(arguments, "reason"),
                )
            except RevisionConflictError as error:
                raise ValueError(
                    "expected_parent_id does not match the current working revision"
                ) from error
            if self._auto_promote_edits:
                self._repository.accept_revision(
                    owner_id=context.user_id,
                    project_id=context.project_id,
                    document_type=document_type,
                    revision_id=revision.id,
                    expected_working_revision_id=revision.id,
                )
            return self._revision_result(context, revision.id)

        return edit

    def _revision_accept(self, context: ToolContext, arguments: JsonObject) -> JsonObject:
        document_type = DocumentType(_required_string(arguments, "document_type"))
        revision_id = RevisionId(_required_string(arguments, "revision_id"))
        self._repository.accept_revision(
            owner_id=context.user_id,
            project_id=context.project_id,
            document_type=document_type,
            revision_id=revision_id,
            expected_working_revision_id=RevisionId(
                _required_string(arguments, "expected_working_id")
            ),
        )
        return {"revision_id": str(revision_id), "accepted": True}

    def _revision_restore(self, context: ToolContext, arguments: JsonObject) -> JsonObject:
        source = self._repository.get_revision(
            owner_id=context.user_id,
            project_id=context.project_id,
            revision_id=RevisionId(_required_string(arguments, "source_revision_id")),
        )
        restored = self._repository.commit_revision(
            owner_id=context.user_id,
            project_id=context.project_id,
            document_type=source.document_type,
            payload=self._repository.revision_payload(source),
            expected_working_revision_id=RevisionId(
                _required_string(arguments, "expected_working_id")
            ),
            actor=context.actor,
            reason=_required_string(arguments, "reason"),
        )
        return self._revision_result(context, restored.id)

    def _selection(self, context: ToolContext, document_type: DocumentType) -> RevisionId | None:
        index = self._repository.get_index(owner_id=context.user_id, project_id=context.project_id)
        for selection in index.selections:
            if selection.document_type is document_type:
                return selection.working_revision_id
        return None

    def _revision_result(self, context: ToolContext, revision_id: RevisionId) -> JsonObject:
        revision = self._repository.get_revision(
            owner_id=context.user_id,
            project_id=context.project_id,
            revision_id=revision_id,
        )
        return {
            "revision_id": str(revision.id),
            "document_type": revision.document_type.value,
            "parent_revision_id": (
                str(revision.parent_revision_id) if revision.parent_revision_id else None
            ),
            "payload": self._repository.revision_payload(revision),
            "checksum": revision.checksum,
        }


def _required_string(arguments: JsonObject, name: str) -> str:
    value = arguments.get(name)
    if not isinstance(value, str) or not value.strip():
        raise TypeError(f"{name} must be a non-empty string")
    return value


def _object_schema(properties: JsonObject, required: tuple[str, ...] = ()) -> JsonObject:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _document_payload_schema(document_type: DocumentType) -> JsonObject:
    string_list: JsonObject = {"type": "array", "items": {"type": "string"}}
    if document_type is DocumentType.BRIEF:
        properties: JsonObject = {
            "id": {"type": "string"},
            "concept": {"type": "string"},
            "audience": {"type": "string"},
            "language": {"type": "string"},
            "genres": string_list,
            "moods": string_list,
            "tempo_bpm": {"type": ["integer", "null"]},
            "duration_seconds": {"type": "number"},
            "vocal": {"type": "string"},
            "references": string_list,
            "exclusions": string_list,
            "user_lyrics": {"type": ["string", "null"]},
            "lyrics_rights": {"type": "string"},
            "style_description": {"type": "string"},
        }
        return _object_schema(properties, tuple(properties))
    if document_type is DocumentType.BLUEPRINT:
        section_properties: JsonObject = {
            "id": {"type": "string"},
            "name": {"type": "string"},
            "duration_seconds": {"type": "number"},
            "energy": {"type": "number", "minimum": 0, "maximum": 1},
            "narrative_role": {"type": "string"},
            "instrumentation": string_list,
            "delivery": {"type": "string"},
            "transition": {"type": "string"},
            "is_climax": {"type": "boolean"},
        }
        return _object_schema(
            {
                "id": {"type": "string"},
                "sections": {
                    "type": "array",
                    "minItems": 1,
                    "items": _object_schema(
                        section_properties,
                        tuple(section_properties),
                    ),
                },
            },
            ("id", "sections"),
        )
    if document_type is DocumentType.LYRICS:
        line_properties: JsonObject = {
            "id": {"type": "string"},
            "section_id": {"type": "string"},
            "text": {"type": "string"},
            "locked": {"type": "boolean"},
        }
        return _object_schema(
            {
                "id": {"type": "string"},
                "language": {"type": "string"},
                "lines": {
                    "type": "array",
                    "items": _object_schema(line_properties, tuple(line_properties)),
                },
                "source_rights": {"type": "string"},
            },
            ("id", "language", "lines", "source_rights"),
        )
    return {"type": "object"}


def _reject_agent_lyrics_deletion(current: JsonObject, proposed: JsonObject) -> None:
    missing = _lyrics_line_ids(current) - _lyrics_line_ids(proposed)
    if missing:
        raise ValueError(
            "Agent Lyrics edits must preserve every existing line ID; use "
            "creative.lyrics.rewrite for a narrow change"
        )


def _lyrics_line_ids(payload: Mapping[str, JsonValue]) -> set[str]:
    lines = payload.get("lines")
    if not isinstance(lines, list):
        raise TypeError("lyrics lines must be an array")
    identifiers: set[str] = set()
    for line in lines:
        if not isinstance(line, dict):
            raise TypeError("lyric line must be an object")
        line_id = line.get("id")
        if not isinstance(line_id, str) or not line_id.strip():
            raise TypeError("lyric line id must be a non-empty string")
        identifiers.add(line_id)
    return identifiers
