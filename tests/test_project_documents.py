"""Authoritative validation tests for browser-editable project documents."""

from __future__ import annotations

import unittest

from agent_music.domain import DocumentType, JsonObject
from agent_music.project_documents import (
    DocumentValidationError,
    LockedDocumentError,
    ReadOnlyDocumentError,
    normalize_editable_document,
)


def _brief() -> JsonObject:
    return {
        "id": "doc_brief",
        "concept": "A warm sunrise",
        "audience": "general",
        "language": "vi",
        "genres": ["acoustic"],
        "moods": ["hopeful"],
        "tempo_bpm": 88,
        "duration_seconds": 120.0,
        "vocal": "duet",
        "references": [],
        "exclusions": [],
        "user_lyrics": None,
        "lyrics_rights": "user_original",
        "style_description": "warm guitar and close harmonies",
    }


def _lyrics(*, text: str = "Mình đi qua đêm", locked: bool = True) -> JsonObject:
    return {
        "id": "doc_lyrics",
        "language": "vi",
        "source_rights": "user_original",
        "lines": [
            {
                "id": "lin_verse_01",
                "section_id": "sec_verse_1",
                "text": text,
                "locked": locked,
            }
        ],
    }


class ProjectDocumentValidationTests(unittest.TestCase):
    def test_brief_is_normalized_and_document_id_is_stable(self) -> None:
        current = _brief()
        proposed = {**current, "concept": "  A brighter sunrise  "}
        normalized = normalize_editable_document(
            DocumentType.BRIEF,
            proposed,
            current_payload=current,
        )
        self.assertEqual("A brighter sunrise", normalized["concept"])

        with self.assertRaises(DocumentValidationError):
            normalize_editable_document(
                DocumentType.BRIEF,
                {**proposed, "id": "doc_replaced"},
                current_payload=current,
            )

    def test_locked_lyrics_can_unlock_but_cannot_change_or_disappear(self) -> None:
        current = _lyrics()
        unlocked = normalize_editable_document(
            DocumentType.LYRICS,
            _lyrics(locked=False),
            current_payload=current,
        )
        lines = unlocked["lines"]
        self.assertIsInstance(lines, list)
        assert isinstance(lines, list)
        self.assertIsInstance(lines[0], dict)
        assert isinstance(lines[0], dict)
        self.assertFalse(lines[0]["locked"])

        for proposed in (
            _lyrics(text="Không được đổi"),
            {**_lyrics(), "lines": []},
        ):
            with self.subTest(proposed=proposed), self.assertRaises(LockedDocumentError):
                normalize_editable_document(
                    DocumentType.LYRICS,
                    proposed,
                    current_payload=current,
                )

    def test_generation_plan_is_read_only(self) -> None:
        with self.assertRaises(ReadOnlyDocumentError):
            normalize_editable_document(
                DocumentType.GENERATION_PLAN,
                {"id": "doc_plan"},
                current_payload=None,
            )


if __name__ == "__main__":
    unittest.main()
