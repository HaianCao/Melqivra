"""Authoritative validation for revision-backed editable project documents."""

from __future__ import annotations

from collections.abc import Mapping

from agent_music.creative import (
    CreativePlanningError,
    blueprint_from_json,
    brief_from_json,
    lyrics_from_json,
)
from agent_music.domain import DocumentType, JsonObject, JsonValue, to_json_object


class DocumentValidationError(ValueError):
    """An editable document payload violates its canonical schema."""


class LockedDocumentError(DocumentValidationError):
    """A proposed lyrics revision changes content protected by a line lock."""


class ReadOnlyDocumentError(DocumentValidationError):
    """The selected document family is not directly editable."""


def normalize_editable_document(
    document_type: DocumentType,
    payload: Mapping[str, JsonValue],
    *,
    current_payload: JsonObject | None,
) -> JsonObject:
    """Validate and canonicalize a browser-editable document revision."""

    proposed = dict(payload)
    try:
        if document_type is DocumentType.BRIEF:
            normalized = to_json_object(brief_from_json(proposed))
        elif document_type is DocumentType.BLUEPRINT:
            normalized = to_json_object(blueprint_from_json(proposed))
        elif document_type is DocumentType.LYRICS:
            lyrics = lyrics_from_json(proposed)
            normalized = to_json_object(lyrics)
            if current_payload is not None:
                _validate_lyrics_transition(current_payload, normalized)
        else:
            raise ReadOnlyDocumentError("Generation plans are read-only in the studio editor")
        if current_payload is not None and normalized.get("id") != current_payload.get("id"):
            raise DocumentValidationError("Document ID cannot change between revisions")
    except (ReadOnlyDocumentError, LockedDocumentError):
        raise
    except (CreativePlanningError, TypeError, ValueError) as error:
        raise DocumentValidationError(str(error)) from error
    return normalized


def _validate_lyrics_transition(current: JsonObject, proposed: JsonObject) -> None:
    current_lyrics = lyrics_from_json(current)
    proposed_lyrics = lyrics_from_json(proposed)
    proposed_by_id = {line.id: line for line in proposed_lyrics.lines}
    for line in current_lyrics.lines:
        if not line.locked:
            continue
        next_line = proposed_by_id.get(line.id)
        if (
            next_line is None
            or next_line.text != line.text
            or next_line.section_id != line.section_id
        ):
            raise LockedDocumentError(f"Locked lyric line cannot change: {line.id}")
