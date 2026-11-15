"""S04 creative capabilities through the authenticated S03 registry."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_music.agent_harness import ToolCall, ToolContext, ToolPolicyError, ToolRegistry
from agent_music.creative import BriefRequest, LyricsRights, build_brief, plan_blueprint
from agent_music.creative_tools import CreativeToolService
from agent_music.domain import (
    DocumentId,
    DocumentType,
    JsonObject,
    ProjectId,
    UserId,
    to_json_object,
)
from agent_music.project_repository import SqliteProjectRepository


class CreativeToolServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.repository = SqliteProjectRepository(Path(self.temporary.name) / "projects.db")
        self.owner = UserId("usr_alice")
        self.project_id = ProjectId("prj_creative")
        self.repository.create_project(
            owner_id=self.owner,
            project_id=self.project_id,
            title="Creative",
            created_at=1.0,
        )
        self.context = ToolContext(self.owner, self.project_id, "agent")
        self.registry = ToolRegistry()
        CreativeToolService(self.repository).register(self.registry)

    def tearDown(self) -> None:
        self.repository.close()
        self.temporary.cleanup()

    def test_agent_can_propose_reviewable_contract_without_gpu(self) -> None:
        brief_result = self.registry.invoke(
            self.context,
            ToolCall(
                "brief",
                "creative.brief.propose",
                {
                    "document_id": "doc_brief",
                    "concept": "Một ngày mới",
                    "audience": "general",
                    "language": "vi",
                    "genres": ["acoustic"],
                    "moods": ["hopeful"],
                    "tempo_bpm": 90,
                    "duration_seconds": 120.0,
                    "vocal": "duet",
                    "lyrics_rights": "user_original",
                    "style_description": "warm acoustic pop",
                },
            ),
        )
        brief_payload = brief_result["brief"]
        self.assertIsInstance(brief_payload, dict)
        blueprint_result = self.registry.invoke(
            self.context,
            ToolCall(
                "blueprint",
                "creative.blueprint.propose",
                {"document_id": "doc_blueprint", "brief": brief_payload},
            ),
        )
        blueprint_payload = blueprint_result["blueprint"]
        self.assertIsInstance(blueprint_payload, dict)
        lyrics_result = self.registry.invoke(
            self.context,
            ToolCall(
                "lyrics",
                "creative.lyrics.propose",
                {
                    "document_id": "doc_lyrics",
                    "brief": brief_payload,
                    "blueprint": blueprint_payload,
                    "candidates": {
                        "sec_verse_1": ["Mình đi qua đêm"],
                        "sec_chorus_1": ["Đón ngày bình yên"],
                    },
                    "locked_sections": ["sec_verse_1"],
                },
            ),
        )
        lyrics_payload = lyrics_result["lyrics"]
        continued = self.registry.invoke(
            self.context,
            ToolCall(
                "continue",
                "creative.lyrics.continue",
                {
                    "lyrics": lyrics_payload,
                    "additions": {"sec_chorus_1": ["Ngày mai nắng lên"]},
                },
            ),
        )
        lyrics_payload = continued["lyrics"]
        self.assertEqual(
            0,
            len(
                self.repository.get_index(
                    owner_id=self.owner, project_id=self.project_id
                ).selections
            ),
        )
        assert isinstance(brief_payload, dict)
        assert isinstance(blueprint_payload, dict)
        assert isinstance(lyrics_payload, dict)
        brief_revision = self.repository.commit_revision(
            owner_id=self.owner,
            project_id=self.project_id,
            document_type=DocumentType.BRIEF,
            payload=brief_payload,
            expected_working_revision_id=None,
            actor="test",
            reason="pin brief",
        )
        blueprint_revision = self.repository.commit_revision(
            owner_id=self.owner,
            project_id=self.project_id,
            document_type=DocumentType.BLUEPRINT,
            payload=blueprint_payload,
            expected_working_revision_id=None,
            actor="test",
            reason="pin blueprint",
        )
        lyrics_revision = self.repository.commit_revision(
            owner_id=self.owner,
            project_id=self.project_id,
            document_type=DocumentType.LYRICS,
            payload=lyrics_payload,
            expected_working_revision_id=None,
            actor="test",
            reason="pin lyrics",
        )
        rewritten = self.registry.invoke(
            self.context,
            ToolCall(
                "rewrite_current",
                "creative.lyrics.rewrite",
                {"replacements": {"lin_chorus_1_01": "Bình minh đang lên"}},
            ),
        )
        rewritten_payload = rewritten["lyrics"]
        self.assertIsInstance(rewritten_payload, dict)
        assert isinstance(rewritten_payload, dict)
        rewritten_lines = rewritten_payload["lines"]
        self.assertIsInstance(rewritten_lines, list)
        assert isinstance(rewritten_lines, list)
        chorus = next(
            item
            for item in rewritten_lines
            if isinstance(item, dict) and item.get("id") == "lin_chorus_1_01"
        )
        self.assertEqual("Bình minh đang lên", chorus["text"])
        compile_arguments: JsonObject = {
            "document_id": "doc_plan",
            "brief_revision_id": str(brief_revision.id),
            "blueprint_revision_id": str(blueprint_revision.id),
            "lyrics_revision_id": str(lyrics_revision.id),
            "brief": {"id": "planner_echo_is_ignored"},
            "blueprint": {"id": "planner_echo_is_ignored"},
            "lyrics": {"id": "planner_echo_is_ignored"},
            "operation": "text_to_music",
            "take_count": 2,
            "base_seed": 7,
            "capabilities": {
                "operations": "text_to_music",
                "max_duration_seconds": 240.0,
                "supported_languages": "vi",
                "supports_vocals": True,
            },
        }
        compiled = self.registry.invoke(
            self.context,
            ToolCall("compile", "creative.plan.compile", compile_arguments),
        )
        plan_payload = compiled["plan"]
        self.assertIsInstance(plan_payload, dict)
        assert isinstance(plan_payload, dict)
        self.assertEqual(2, plan_payload["take_count"])
        self.assertFalse(compiled["saved"])
        self.assertEqual("generation_plan.edit", compiled["required_edit_tool"])
        review = self.registry.invoke(
            self.context,
            ToolCall("review", "creative.contract.review", compile_arguments),
        )
        approval_view = review["approval_view"]
        self.assertIsInstance(approval_view, str)
        self.assertIn("2 takes", str(approval_view))
        self.assertEqual(
            3,
            len(
                self.repository.get_index(
                    owner_id=self.owner, project_id=self.project_id
                ).selections
            ),
        )
        brief_schema = next(
            schema
            for schema in self.registry.schemas()
            if schema["function"]["name"] == "creative.brief.propose"  # type: ignore[index]
        )
        parameters = brief_schema["function"]["parameters"]  # type: ignore[index]
        self.assertFalse(parameters["additionalProperties"])  # type: ignore[index]
        self.assertIn("concept", parameters["required"])  # type: ignore[index]
        rewrite_schema = next(
            schema
            for schema in self.registry.schemas()
            if schema["function"]["name"] == "creative.lyrics.rewrite"  # type: ignore[index]
        )
        rewrite_parameters = rewrite_schema["function"]["parameters"]  # type: ignore[index]
        self.assertNotIn("lyrics", rewrite_parameters["required"])  # type: ignore[index]
        self.assertEqual(  # type: ignore[index]
            {"type": "string"},
            rewrite_parameters["properties"]["replacements"]["additionalProperties"],
        )

    def test_dependent_proposals_replace_a_reused_source_document_id(self) -> None:
        brief_result = self.registry.invoke(
            self.context,
            ToolCall(
                "brief_for_distinct_ids",
                "creative.brief.propose",
                {
                    "document_id": "doc_brief",
                    "concept": "Tin nhắn lúc hai giờ",
                    "audience": "general",
                    "language": "vi",
                    "genres": ["synthwave", "pop"],
                    "moods": ["playful"],
                    "tempo_bpm": 118,
                    "duration_seconds": 30,
                    "vocal": "male lead",
                },
            ),
        )
        brief = brief_result["brief"]
        self.assertIsInstance(brief, dict)
        blueprint_result = self.registry.invoke(
            self.context,
            ToolCall(
                "blueprint_with_reused_id",
                "creative.blueprint.propose",
                {"document_id": "doc_brief", "brief": brief},
            ),
        )
        blueprint = blueprint_result["blueprint"]
        self.assertIsInstance(blueprint, dict)
        assert isinstance(blueprint, dict)
        self.assertEqual("doc_blueprint", blueprint["id"])

        first_section = blueprint["sections"][0]  # type: ignore[index]
        self.assertIsInstance(first_section, dict)
        lyrics_result = self.registry.invoke(
            self.context,
            ToolCall(
                "lyrics_with_reused_id",
                "creative.lyrics.propose",
                {
                    "document_id": "doc_blueprint",
                    "brief": brief,
                    "blueprint": blueprint,
                    "candidates": {
                        first_section["id"]: ["Màn hình sáng giữa đêm"],  # type: ignore[index]
                    },
                },
            ),
        )
        lyrics = lyrics_result["lyrics"]
        self.assertIsInstance(lyrics, dict)
        assert isinstance(lyrics, dict)
        self.assertEqual("doc_lyrics", lyrics["id"])

    def test_brief_normalizes_integer_form_tempo_from_planner(self) -> None:
        result = self.registry.invoke(
            self.context,
            ToolCall(
                "brief_string_tempo",
                "creative.brief.propose",
                {
                    "document_id": "doc_brief_string_tempo",
                    "concept": "Energetic Vietnamese pop",
                    "audience": "general",
                    "language": "vi",
                    "genres": ["pop"],
                    "moods": ["energetic"],
                    "tempo_bpm": "128",
                    "duration_seconds": 180,
                    "vocal": "lead",
                    "lyrics_rights": "original",
                },
            ),
        )
        brief = result["brief"]
        self.assertIsInstance(brief, dict)
        assert isinstance(brief, dict)
        self.assertEqual(128, brief["tempo_bpm"])
        self.assertEqual("generated_original", brief["lyrics_rights"])

    def test_original_alias_does_not_claim_rights_for_user_lyrics(self) -> None:
        with self.assertRaises(ToolPolicyError):
            self.registry.invoke(
                self.context,
                ToolCall(
                    "brief_ambiguous_rights",
                    "creative.brief.propose",
                    {
                        "document_id": "doc_brief_ambiguous_rights",
                        "concept": "User lyric draft",
                        "audience": "general",
                        "language": "vi",
                        "genres": ["pop"],
                        "moods": ["energetic"],
                        "duration_seconds": 180,
                        "vocal": "lead",
                        "user_lyrics": "Private user-authored line",
                        "lyrics_rights": "original",
                    },
                ),
            )

    def test_creative_tools_hydrate_working_documents_and_ignore_reserved_candidate_key(
        self,
    ) -> None:
        brief = build_brief(
            DocumentId("doc_authoritative_brief"),
            BriefRequest(
                concept="Sôi động và tích cực",
                audience="general",
                language="vi",
                genres=("dance-pop",),
                moods=("energetic",),
                tempo_bpm=128,
                duration_seconds=180.0,
                vocal="lead",
                lyrics_rights=LyricsRights.GENERATED_ORIGINAL,
            ),
        )
        brief_revision = self.repository.commit_revision(
            owner_id=self.owner,
            project_id=self.project_id,
            document_type=DocumentType.BRIEF,
            payload=to_json_object(brief),
            expected_working_revision_id=None,
            actor="test",
            reason="authoritative brief",
        )
        blueprint = plan_blueprint(DocumentId("doc_authoritative_blueprint"), brief)
        self.repository.commit_revision(
            owner_id=self.owner,
            project_id=self.project_id,
            document_type=DocumentType.BLUEPRINT,
            payload=to_json_object(blueprint),
            expected_working_revision_id=None,
            actor="test",
            reason="authoritative blueprint",
        )

        proposed_blueprint = self.registry.invoke(
            self.context,
            ToolCall(
                "authoritative_blueprint",
                "creative.blueprint.propose",
                {
                    "document_id": "doc_next_blueprint",
                    "brief": {"id": ""},
                },
            ),
        )["blueprint"]
        self.assertIsInstance(proposed_blueprint, dict)

        first_section = str(blueprint.sections[0].id)
        lyrics = self.registry.invoke(
            self.context,
            ToolCall(
                "authoritative_lyrics",
                "creative.lyrics.propose",
                {
                    "document_id": "doc_authoritative_lyrics",
                    "brief": {"id": ""},
                    "blueprint": {"id": ""},
                    "candidates": {
                        first_section: ["Ta cùng bật sáng đêm nay"],
                        "locked_sections": [first_section],
                    },
                },
            ),
        )["lyrics"]
        self.assertIsInstance(lyrics, dict)
        assert isinstance(lyrics, dict)
        lines = lyrics["lines"]
        self.assertIsInstance(lines, list)
        assert isinstance(lines, list)
        self.assertEqual("Ta cùng bật sáng đêm nay", lines[0]["text"])
        self.assertFalse(lines[0]["locked"])
        self.assertIsNotNone(brief_revision.id)

        with self.assertRaises(ToolPolicyError):
            self.registry.invoke(
                self.context,
                ToolCall(
                    "unknown_candidate",
                    "creative.lyrics.propose",
                    {
                        "document_id": "doc_invalid_lyrics",
                        "candidates": {"unexpected": ["Không hợp lệ"]},
                    },
                ),
            )

    def test_dependent_proposals_repair_only_missing_structural_document_ids(self) -> None:
        brief = build_brief(
            DocumentId("doc_source_brief"),
            BriefRequest(
                concept="Đêm hội thành phố",
                audience="general",
                language="vi",
                genres=("dance-pop",),
                moods=("energetic",),
                tempo_bpm=126,
                duration_seconds=150.0,
                vocal="lead",
                lyrics_rights=LyricsRights.GENERATED_ORIGINAL,
            ),
        )
        brief_payload = to_json_object(brief)
        brief_payload["id"] = ""
        proposed_blueprint = self.registry.invoke(
            self.context,
            ToolCall(
                "fallback_blueprint",
                "creative.blueprint.propose",
                {
                    "document_id": "doc_fallback_blueprint",
                    "brief": brief_payload,
                },
            ),
        )["blueprint"]
        self.assertIsInstance(proposed_blueprint, dict)
        assert isinstance(proposed_blueprint, dict)
        proposed_blueprint["id"] = ""
        section_ids = [
            section["id"] for section in proposed_blueprint["sections"] if isinstance(section, dict)
        ]
        result = self.registry.invoke(
            self.context,
            ToolCall(
                "fallback_lyrics",
                "creative.lyrics.propose",
                {
                    "document_id": "doc_fallback_lyrics",
                    "brief": brief_payload,
                    "blueprint": proposed_blueprint,
                    "candidates": {
                        str(section_ids[0]): "Mình cùng cháy sáng đêm nay",
                        "locked_sections": [str(section_ids[0])],
                    },
                },
            ),
        )
        self.assertIsInstance(result["lyrics"], dict)

    def test_tools_reject_cross_tenant_and_unsafe_identity(self) -> None:
        arguments: JsonObject = {
            "document_id": "doc_brief",
            "concept": "Idea",
            "audience": "general",
            "language": "vi",
            "genres": ["pop"],
            "moods": ["bright"],
            "tempo_bpm": 100,
            "duration_seconds": 90.0,
            "vocal": "clone the voice of X",
        }
        with self.assertRaises(ToolPolicyError):
            self.registry.invoke(
                ToolContext(UserId("usr_bob"), self.project_id, "agent"),
                ToolCall("cross", "creative.brief.propose", arguments),
            )
        arguments["style_description"] = "clone the voice"
        with self.assertRaises(ToolPolicyError):
            self.registry.invoke(
                self.context,
                ToolCall("unsafe", "creative.brief.propose", arguments),
            )

    def test_locked_line_rewrite_fails_without_mutating_payload(self) -> None:
        brief = build_brief(
            DocumentId("doc_brief"),
            BriefRequest(
                concept="Idea",
                audience="general",
                language="vi",
                genres=("pop",),
                moods=("calm",),
                tempo_bpm=90,
                duration_seconds=90.0,
                vocal="solo",
                lyrics_rights=LyricsRights.USER_ORIGINAL,
            ),
        )
        blueprint = plan_blueprint(DocumentId("doc_blueprint"), brief)
        lyrics = self.registry.invoke(
            self.context,
            ToolCall(
                "lyrics_locked",
                "creative.lyrics.propose",
                {
                    "document_id": "doc_lyrics",
                    "brief": to_json_object(brief),
                    "blueprint": to_json_object(blueprint),
                    "candidates": {"sec_verse_1": ["Giữ nguyên câu này"]},
                    "locked_sections": ["sec_verse_1"],
                },
            ),
        )["lyrics"]
        with self.assertRaises(ToolPolicyError):
            self.registry.invoke(
                self.context,
                ToolCall(
                    "rewrite_locked",
                    "creative.lyrics.rewrite",
                    {
                        "lyrics": lyrics,
                        "replacements": {"lin_verse_1_01": "Đổi câu này"},
                    },
                ),
            )


if __name__ == "__main__":
    unittest.main()
