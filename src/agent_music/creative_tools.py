"""Authenticated S04 creative capabilities exposed to the planner registry."""

from __future__ import annotations

from collections.abc import Mapping

from agent_music.agent_harness import ToolContext, ToolDefinition, ToolHandler, ToolRegistry
from agent_music.creative import (
    BackendCapabilities,
    BriefRequest,
    CompiledPlan,
    LyricsRights,
    blueprint_from_json,
    brief_from_json,
    build_brief,
    compile_generation_plan,
    constrained_rewrite,
    continue_lyrics,
    create_lyrics,
    critique_lyrics,
    lyrics_from_json,
    plan_blueprint,
    render_approval_view,
    restructure_lyrics,
)
from agent_music.domain import (
    Blueprint,
    Brief,
    DocumentId,
    DocumentType,
    JsonObject,
    JsonValue,
    LyricLineId,
    Lyrics,
    RevisionId,
    SectionId,
    to_json_object,
)
from agent_music.project_repository import ProjectRepository


class CreativeToolService:
    """Register pure, validated creative proposals behind project authorization."""

    def __init__(self, repository: ProjectRepository) -> None:
        self._repository = repository

    def register(self, registry: ToolRegistry) -> None:
        document: JsonObject = {"type": "object"}
        string_list: JsonObject = {"type": "array", "items": {"type": "string"}}
        section_lines: JsonObject = {
            "type": "object",
            "additionalProperties": string_list,
        }
        line_replacements: JsonObject = {
            "type": "object",
            "additionalProperties": {"type": "string"},
        }
        self._register(
            registry,
            "creative.brief.propose",
            "Validate a structured creative brief.",
            {
                "document_id": {"type": "string"},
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
                "lyrics_rights": {
                    "type": "string",
                    "enum": [item.value for item in LyricsRights],
                },
                "style_description": {"type": "string"},
                "protected_identities": string_list,
            },
            (
                "document_id",
                "concept",
                "audience",
                "language",
                "genres",
                "moods",
                "duration_seconds",
                "vocal",
            ),
            self._brief,
        )
        self._register(
            registry,
            "creative.blueprint.propose",
            "Plan a duration-balanced blueprint from the current brief revision.",
            {"document_id": {"type": "string"}, "brief": document},
            ("document_id",),
            self._blueprint,
        )
        self._register(
            registry,
            "creative.lyrics.propose",
            "Structure proposed lyrics with stable IDs from current project revisions.",
            {
                "document_id": {"type": "string"},
                "brief": document,
                "blueprint": document,
                "candidates": section_lines,
                "locked_sections": string_list,
            },
            ("document_id", "candidates"),
            self._lyrics,
        )
        self._register(
            registry,
            "creative.lyrics.continue",
            (
                "Append lines to the current working Lyrics while preserving stable IDs. "
                "Map each section ID directly to a list of new line strings."
            ),
            {"lyrics": document, "additions": section_lines},
            ("additions",),
            self._continue,
        )
        self._register(
            registry,
            "creative.lyrics.rewrite",
            (
                "Rewrite only unlocked lines in the current working Lyrics. Map each existing "
                "lyric line ID directly to its replacement text string; omit unchanged lines."
            ),
            {"lyrics": document, "replacements": line_replacements},
            ("replacements",),
            self._rewrite,
        )
        self._register(
            registry,
            "creative.lyrics.restructure",
            "Reorder sections in the current working Lyrics without mutation.",
            {"lyrics": document, "section_order": string_list},
            ("section_order",),
            self._restructure,
        )
        self._register(
            registry,
            "creative.lyrics.critique",
            "Analyze the current working Lyrics for singability and language warnings.",
            {"lyrics": document},
            (),
            self._critique,
        )
        capabilities_schema = _object_schema(
            {
                "operations": string_list,
                "max_duration_seconds": {"type": "number"},
                "supported_languages": string_list,
                "supports_vocals": {"type": "boolean"},
            },
            ("operations", "max_duration_seconds", "supported_languages"),
        )
        compile_properties: JsonObject = {
            "document_id": {"type": "string"},
            "brief_revision_id": {"type": "string"},
            "blueprint_revision_id": {"type": "string"},
            "lyrics_revision_id": {"type": ["string", "null"]},
            "brief": document,
            "blueprint": document,
            "lyrics": {"type": ["object", "null"]},
            "operation": {"type": "string"},
            "take_count": {"type": "integer", "minimum": 2, "maximum": 4},
            "base_seed": {"type": "integer"},
            "capabilities": capabilities_schema,
        }
        compile_required = (
            "document_id",
            "brief_revision_id",
            "blueprint_revision_id",
            "operation",
            "take_count",
            "base_seed",
            "capabilities",
        )
        self._register(
            registry,
            "creative.plan.compile",
            (
                "Compile a capability-aware take strategy proposal. This does not save a "
                "revision; call generation_plan.edit with the returned plan to persist it."
            ),
            compile_properties,
            compile_required,
            self._compile,
        )
        self._register(
            registry,
            "creative.contract.review",
            "Render the full contract approval view.",
            compile_properties,
            compile_required,
            self._review,
        )

    def _register(
        self,
        registry: ToolRegistry,
        name: str,
        description: str,
        properties: JsonObject,
        required: tuple[str, ...],
        handler: ToolHandler,
    ) -> None:
        registry.register(
            ToolDefinition(
                name,
                description,
                _object_schema(properties, required),
                handler,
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

    def _brief(self, context: ToolContext, arguments: JsonObject) -> JsonObject:
        user_lyrics = _optional_string(arguments, "user_lyrics")
        request = BriefRequest(
            concept=_string(arguments, "concept"),
            audience=_string(arguments, "audience"),
            language=_string(arguments, "language"),
            genres=_strings(arguments, "genres"),
            moods=_strings(arguments, "moods"),
            tempo_bpm=_optional_int(arguments, "tempo_bpm"),
            duration_seconds=_number(arguments, "duration_seconds"),
            vocal=_string(arguments, "vocal"),
            references=_strings(arguments, "references", required=False),
            exclusions=_strings(arguments, "exclusions", required=False),
            user_lyrics=user_lyrics,
            lyrics_rights=_lyrics_rights(arguments, user_lyrics),
            style_description=_optional_string(arguments, "style_description") or "",
            protected_identities=_strings(arguments, "protected_identities", required=False),
        )
        brief = build_brief(DocumentId(_string(arguments, "document_id")), request)
        return {"brief": to_json_object(brief)}

    def _blueprint(self, context: ToolContext, arguments: JsonObject) -> JsonObject:
        brief = brief_from_json(
            self._working_or_argument_payload(
                context,
                arguments,
                document_type=DocumentType.BRIEF,
                argument_name="brief",
                fallback_document_id=DocumentId("doc_brief"),
            )
        )
        blueprint = plan_blueprint(
            _distinct_document_id(
                arguments,
                fallback=DocumentId("doc_blueprint"),
                occupied=(brief.id,),
            ),
            brief,
        )
        return {"blueprint": to_json_object(blueprint)}

    def _lyrics(self, context: ToolContext, arguments: JsonObject) -> JsonObject:
        brief = brief_from_json(
            self._working_or_argument_payload(
                context,
                arguments,
                document_type=DocumentType.BRIEF,
                argument_name="brief",
                fallback_document_id=DocumentId("doc_brief"),
            )
        )
        blueprint = blueprint_from_json(
            self._working_or_argument_payload(
                context,
                arguments,
                document_type=DocumentType.BLUEPRINT,
                argument_name="blueprint",
                fallback_document_id=DocumentId("doc_blueprint"),
            )
        )
        raw_candidates = _object(arguments, "candidates")
        candidates: dict[SectionId, tuple[str, ...]] = {}
        for key, value in raw_candidates.items():
            if key == "locked_sections":
                continue
            if isinstance(value, str):
                candidates[SectionId(key)] = (value,)
                continue
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise TypeError("candidate lines must be string lists")
            candidates[SectionId(key)] = tuple(item for item in value if isinstance(item, str))
        locked = frozenset(
            SectionId(value) for value in _strings(arguments, "locked_sections", required=False)
        )
        lyrics = create_lyrics(
            _distinct_document_id(
                arguments,
                fallback=DocumentId("doc_lyrics"),
                occupied=(brief.id, blueprint.id),
            ),
            brief,
            blueprint,
            candidates,
            locked_sections=locked,
        )
        return {"lyrics": to_json_object(lyrics)}

    def _continue(self, context: ToolContext, arguments: JsonObject) -> JsonObject:
        lyrics = lyrics_from_json(
            self._working_or_argument_payload(
                context,
                arguments,
                document_type=DocumentType.LYRICS,
                argument_name="lyrics",
                fallback_document_id=DocumentId("doc_lyrics"),
            )
        )
        raw_additions = _object(arguments, "additions")
        additions: dict[SectionId, tuple[str, ...]] = {}
        for key, value in raw_additions.items():
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise TypeError("addition lines must be string lists")
            additions[SectionId(key)] = tuple(item for item in value if isinstance(item, str))
        return {"lyrics": to_json_object(continue_lyrics(lyrics, additions))}

    def _rewrite(self, context: ToolContext, arguments: JsonObject) -> JsonObject:
        lyrics = lyrics_from_json(
            self._working_or_argument_payload(
                context,
                arguments,
                document_type=DocumentType.LYRICS,
                argument_name="lyrics",
                fallback_document_id=DocumentId("doc_lyrics"),
            )
        )
        raw_replacements = _object(arguments, "replacements")
        replacements = {
            LyricLineId(key): _mapping_string(raw_replacements, key) for key in raw_replacements
        }
        return {"lyrics": to_json_object(constrained_rewrite(lyrics, replacements))}

    def _restructure(self, context: ToolContext, arguments: JsonObject) -> JsonObject:
        lyrics = lyrics_from_json(
            self._working_or_argument_payload(
                context,
                arguments,
                document_type=DocumentType.LYRICS,
                argument_name="lyrics",
                fallback_document_id=DocumentId("doc_lyrics"),
            )
        )
        order = tuple(SectionId(value) for value in _strings(arguments, "section_order"))
        return {"lyrics": to_json_object(restructure_lyrics(lyrics, order))}

    def _critique(self, context: ToolContext, arguments: JsonObject) -> JsonObject:
        lyrics = lyrics_from_json(
            self._working_or_argument_payload(
                context,
                arguments,
                document_type=DocumentType.LYRICS,
                argument_name="lyrics",
                fallback_document_id=DocumentId("doc_lyrics"),
            )
        )
        return {"warnings": [to_json_object(warning) for warning in critique_lyrics(lyrics)]}

    def _compile(self, context: ToolContext, arguments: JsonObject) -> JsonObject:
        brief_revision_id, brief, blueprint_revision_id, blueprint, _ = (
            self._authoritative_compile_documents(context, arguments)
        )
        compiled = self._compile_value(
            arguments,
            brief_revision_id=brief_revision_id,
            brief=brief,
            blueprint_revision_id=blueprint_revision_id,
            blueprint=blueprint,
        )
        return {
            "plan": to_json_object(compiled.plan),
            "variations": [to_json_object(item) for item in compiled.variations],
            "warnings": [to_json_object(item) for item in compiled.warnings],
            "saved": False,
            "required_edit_tool": "generation_plan.edit",
        }

    def _review(self, context: ToolContext, arguments: JsonObject) -> JsonObject:
        brief_revision_id, brief, blueprint_revision_id, blueprint, lyrics = (
            self._authoritative_compile_documents(context, arguments)
        )
        compiled = self._compile_value(
            arguments,
            brief_revision_id=brief_revision_id,
            brief=brief,
            blueprint_revision_id=blueprint_revision_id,
            blueprint=blueprint,
        )
        warnings = critique_lyrics(lyrics) if lyrics is not None else ()
        return {
            "approval_view": render_approval_view(
                brief,
                blueprint,
                lyrics,
                compiled,
                warnings=warnings,
            ),
            "warning_count": len(warnings),
        }

    def _authoritative_compile_documents(
        self,
        context: ToolContext,
        arguments: JsonObject,
    ) -> tuple[RevisionId, Brief, RevisionId, Blueprint, Lyrics | None]:
        brief_revision_id = RevisionId(_string(arguments, "brief_revision_id"))
        blueprint_revision_id = RevisionId(_string(arguments, "blueprint_revision_id"))
        brief = brief_from_json(
            self._revision_payload(
                context,
                revision_id=brief_revision_id,
                document_type=DocumentType.BRIEF,
            )
        )
        blueprint = blueprint_from_json(
            self._revision_payload(
                context,
                revision_id=blueprint_revision_id,
                document_type=DocumentType.BLUEPRINT,
            )
        )
        lyrics_revision = _optional_string(arguments, "lyrics_revision_id")
        lyrics = (
            lyrics_from_json(
                self._revision_payload(
                    context,
                    revision_id=RevisionId(lyrics_revision),
                    document_type=DocumentType.LYRICS,
                )
            )
            if lyrics_revision
            else None
        )
        return brief_revision_id, brief, blueprint_revision_id, blueprint, lyrics

    @staticmethod
    def _compile_value(
        arguments: JsonObject,
        *,
        brief_revision_id: RevisionId,
        brief: Brief,
        blueprint_revision_id: RevisionId,
        blueprint: Blueprint,
    ) -> CompiledPlan:
        capabilities_payload = _object(arguments, "capabilities")
        capabilities = BackendCapabilities(
            operations=frozenset(_strings_or_single(capabilities_payload, "operations")),
            max_duration_seconds=_number(capabilities_payload, "max_duration_seconds"),
            supported_languages=frozenset(
                _strings_or_single(capabilities_payload, "supported_languages")
            ),
            supports_vocals=_boolean(capabilities_payload, "supports_vocals", True),
        )
        return compile_generation_plan(
            DocumentId(_string(arguments, "document_id")),
            brief_revision_id=brief_revision_id,
            blueprint_revision_id=blueprint_revision_id,
            lyrics_revision_id=(
                RevisionId(value)
                if (value := _optional_string(arguments, "lyrics_revision_id"))
                else None
            ),
            brief=brief,
            blueprint=blueprint,
            operation=_string(arguments, "operation"),
            take_count=_int(arguments, "take_count"),
            base_seed=_int(arguments, "base_seed"),
            capabilities=capabilities,
        )

    def _working_or_argument_payload(
        self,
        context: ToolContext,
        arguments: JsonObject,
        *,
        document_type: DocumentType,
        argument_name: str,
        fallback_document_id: DocumentId,
    ) -> JsonObject:
        index = self._repository.get_index(
            owner_id=context.user_id,
            project_id=context.project_id,
        )
        selection = next(
            (
                item
                for item in index.selections
                if item.document_type == document_type and item.working_revision_id is not None
            ),
            None,
        )
        if selection is not None:
            assert selection.working_revision_id is not None
            return self._revision_payload(
                context,
                revision_id=selection.working_revision_id,
                document_type=document_type,
            )
        payload = dict(_object(arguments, argument_name))
        document_id = payload.get("id")
        if not isinstance(document_id, str) or not document_id.strip():
            payload["id"] = str(fallback_document_id)
        return payload

    def _revision_payload(
        self,
        context: ToolContext,
        *,
        revision_id: RevisionId,
        document_type: DocumentType,
    ) -> JsonObject:
        revision = self._repository.get_revision(
            owner_id=context.user_id,
            project_id=context.project_id,
            revision_id=revision_id,
        )
        if revision.document_type != document_type:
            raise ValueError(f"{revision_id} is not a {document_type.value} revision")
        return self._repository.revision_payload(revision)


def _object_schema(properties: JsonObject, required: tuple[str, ...] = ()) -> JsonObject:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _object(payload: Mapping[str, JsonValue], name: str) -> JsonObject:
    value = payload.get(name)
    if not isinstance(value, dict):
        raise TypeError(f"{name} must be an object")
    return value


def _string(payload: Mapping[str, JsonValue], name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value.strip():
        raise TypeError(f"{name} must be a non-empty string")
    return value


def _distinct_document_id(
    arguments: Mapping[str, JsonValue],
    *,
    fallback: DocumentId,
    occupied: tuple[DocumentId, ...],
) -> DocumentId:
    requested = DocumentId(_string(arguments, "document_id"))
    return fallback if requested in occupied else requested


def _mapping_string(payload: Mapping[str, JsonValue], name: str) -> str:
    return _string(payload, name)


def _optional_string(payload: Mapping[str, JsonValue], name: str) -> str | None:
    value = payload.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string or null")
    return value


def _strings(
    payload: Mapping[str, JsonValue], name: str, *, required: bool = True
) -> tuple[str, ...]:
    value = payload.get(name)
    if value is None and not required:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise TypeError(f"{name} must be a string list")
    return tuple(item for item in value if isinstance(item, str))


def _strings_or_single(payload: Mapping[str, JsonValue], name: str) -> tuple[str, ...]:
    value = payload.get(name)
    if isinstance(value, str):
        return (value,)
    return _strings(payload, name)


def _number(payload: Mapping[str, JsonValue], name: str) -> float:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(f"{name} must be numeric")
    return float(value)


def _int(payload: Mapping[str, JsonValue], name: str) -> int:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    return value


def _optional_int(payload: Mapping[str, JsonValue], name: str) -> int | None:
    value = payload.get(name)
    if value is None:
        return None
    if isinstance(value, str):
        normalized = value.strip()
        if normalized and len(normalized) <= 10 and normalized.lstrip("+-").isdigit():
            return int(normalized)
    return _int(payload, name)


def _lyrics_rights(payload: Mapping[str, JsonValue], user_lyrics: str | None) -> LyricsRights:
    value = payload.get("lyrics_rights", LyricsRights.UNKNOWN.value)
    if value == "original" and not (user_lyrics or "").strip():
        return LyricsRights.GENERATED_ORIGINAL
    return LyricsRights(str(value))


def _boolean(payload: Mapping[str, JsonValue], name: str, default: bool) -> bool:
    value = payload.get(name, default)
    if not isinstance(value, bool):
        raise TypeError(f"{name} must be boolean")
    return value
