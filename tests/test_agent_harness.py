"""S03 planner and typed tool boundary tests."""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from pathlib import Path

from agent_music.agent_harness import (
    AgentHarness,
    Message,
    OpenAICompatibleClient,
    PlannerError,
    PlannerReply,
    Role,
    ToolCall,
    ToolContext,
    ToolDefinition,
    ToolPolicyError,
    ToolRegistry,
    untrusted_project_context,
)
from agent_music.domain import ProjectId, UserId


class _Planner:
    def __init__(self) -> None:
        self.calls = 0

    def complete(self, messages: object, tools: object) -> PlannerReply:
        self.calls += 1
        if self.calls == 1:
            return PlannerReply("", (ToolCall("call_one", "lyrics.edit", {"text": "new"}),))
        return PlannerReply("done")


class _PersistencePlanner:
    def __init__(self) -> None:
        self.calls = 0
        self.messages: list[tuple[Message, ...]] = []

    def complete(self, messages: object, tools: object) -> PlannerReply:
        del tools
        self.calls += 1
        assert isinstance(messages, list)
        self.messages.append(tuple(messages))
        if self.calls == 1:
            return PlannerReply("", (ToolCall("compile", "creative.plan.compile", {}),))
        if self.calls == 2:
            return PlannerReply("The generation plan was saved.")
        if self.calls == 3:
            return PlannerReply("", (ToolCall("edit", "generation_plan.edit", {}),))
        return PlannerReply("The generation plan revision is ready for review.")


class AgentHarnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.context = ToolContext(UserId("usr_alice"), ProjectId("prj_song"), "agent")
        self.registry = ToolRegistry()
        self.invocations = 0

        def handler(context: ToolContext, arguments: dict[str, object]) -> dict[str, object]:
            self.invocations += 1
            return {"revision_id": "rev_new", "text": str(arguments["text"])}

        self.registry.register(
            ToolDefinition(
                "lyrics.edit",
                "Edit lyrics",
                {"type": "object"},
                handler,
                lambda context, arguments: context.user_id == UserId("usr_alice"),
            )
        )

    def test_agent_uses_allowlisted_tool_and_audits_without_content(self) -> None:
        result = AgentHarness(_Planner(), self.registry).run(
            self.context, [Message(Role.USER, "rewrite")]
        )
        self.assertEqual("done", result.text)
        self.assertEqual(1, self.invocations)
        self.assertEqual("success", self.registry.audit_events[0].outcome)
        self.assertFalse(hasattr(self.registry.audit_events[0], "arguments"))

    def test_agent_cannot_claim_an_uncommitted_creative_proposal_is_saved(self) -> None:
        registry = ToolRegistry()
        invocations: list[str] = []

        def compile_plan(context: ToolContext, arguments: dict[str, object]) -> dict[str, object]:
            del context, arguments
            invocations.append("creative.plan.compile")
            return {"plan": {"id": "doc_plan"}, "saved": False}

        def edit_plan(context: ToolContext, arguments: dict[str, object]) -> dict[str, object]:
            del context, arguments
            invocations.append("generation_plan.edit")
            return {"revision_id": "rev_plan", "document_type": "generation_plan"}

        for name, handler in (
            ("creative.plan.compile", compile_plan),
            ("generation_plan.edit", edit_plan),
        ):
            registry.register(
                ToolDefinition(
                    name,
                    name,
                    {"type": "object"},
                    handler,
                    lambda context, arguments: True,
                )
            )
        planner = _PersistencePlanner()

        result = AgentHarness(planner, registry).run(
            self.context,
            [Message(Role.USER, "Compile and save the plan")],
        )

        self.assertEqual("The generation plan revision is ready for review.", result.text)
        self.assertEqual(
            ["creative.plan.compile", "generation_plan.edit"],
            invocations,
        )
        self.assertEqual(4, planner.calls)
        self.assertIn("generation_plan.edit", planner.messages[2][-1].content)
        self.assertIn("Do not claim", planner.messages[2][-1].content)

    def test_duplicate_call_is_idempotent_and_unknown_is_rejected(self) -> None:
        call = ToolCall("same", "lyrics.edit", {"text": "one"})
        self.assertEqual(
            self.registry.invoke(self.context, call), self.registry.invoke(self.context, call)
        )
        self.assertEqual(1, self.invocations)
        with self.assertRaisesRegex(ToolPolicyError, "reused"):
            self.registry.invoke(
                self.context,
                ToolCall("same", "lyrics.edit", {"text": "different"}),
            )
        with self.assertRaises(ToolPolicyError):
            self.registry.invoke(self.context, ToolCall("bad", "shell", {}))
        self.assertEqual("not_allowlisted", self.registry.audit_events[-1].outcome)

    def test_approval_cannot_be_bypassed(self) -> None:
        registry = ToolRegistry()
        registry.register(
            ToolDefinition(
                "music.generate",
                "Generate",
                {"type": "object"},
                lambda context, arguments: {"job": "job_one"},
                lambda context, arguments: True,
                approval_action="gpu.generate",
            )
        )
        with self.assertRaises(ToolPolicyError):
            registry.invoke(self.context, ToolCall("gpu", "music.generate", {}))

    def test_untrusted_context_marks_injection_as_data(self) -> None:
        corpus = json.loads(
            (Path(__file__).parent / "fixtures" / "s03_injection_corpus.json").read_text(
                encoding="utf-8"
            )
        )
        for attack in corpus:
            with self.subTest(attack=attack):
                message = untrusted_project_context(str(attack))
                self.assertIn("untrusted project data", message.content)
                self.assertIn("<project-data>", message.content)
                self.assertEqual(Role.SYSTEM, message.role)

    def test_openai_client_decodes_tools_and_redacts_http_error(self) -> None:
        response = {
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "c1",
                                "function": {"name": "lyrics.edit", "arguments": '{"text":"x"}'},
                            }
                        ],
                    },
                }
            ]
        }

        class Reply:
            def read(self) -> bytes:
                return json.dumps(response).encode()

        client = OpenAICompatibleClient(
            base_url="https://example.test/v1",
            api_key="secret",
            model="test",
            opener=lambda request, timeout: Reply(),
        )
        self.assertEqual("lyrics.edit", client.complete([], []).tool_calls[0].name)
        error = urllib.error.HTTPError("https://example.test", 401, "bad secret", {}, io.BytesIO())
        failing = OpenAICompatibleClient(
            base_url="https://example.test/v1",
            api_key="secret",
            model="test",
            opener=lambda request, timeout: (_ for _ in ()).throw(error),
        )
        with self.assertRaisesRegex(PlannerError, "401") as raised:
            failing.complete([], [])
        self.assertNotIn("secret", str(raised.exception))

    def test_client_preserves_tool_message_metadata_and_retries_timeout(self) -> None:
        captured: list[dict[str, object]] = []

        class Reply:
            def read(self) -> bytes:
                return b'{"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}]}'

        def opener(request: object, timeout: float) -> Reply:
            captured.append(json.loads(request.data))  # type: ignore[attr-defined]
            return Reply()

        client = OpenAICompatibleClient(
            base_url="https://provider-two.test/v1",
            api_key="secret",
            model="model-two",
            opener=opener,
        )
        reply = client.complete(
            [
                Message(
                    Role.ASSISTANT,
                    "",
                    tool_calls=(ToolCall("call_one", "lyrics.edit", {"text": "x"}),),
                ),
                Message(Role.TOOL, "{}", "lyrics.edit", "call_one"),
            ],
            [],
        )
        self.assertEqual("ok", reply.text)
        assistant = captured[0]["messages"][0]  # type: ignore[index]
        self.assertEqual("call_one", assistant["tool_calls"][0]["id"])  # type: ignore[index]
        message = captured[0]["messages"][1]  # type: ignore[index]
        self.assertEqual("call_one", message["tool_call_id"])  # type: ignore[index]

        attempts = 0

        def timeout_opener(request: object, timeout: float) -> Reply:
            nonlocal attempts
            attempts += 1
            raise urllib.error.URLError("private prompt content")

        retrying = OpenAICompatibleClient(
            base_url="https://provider-two.test/v1",
            api_key="secret",
            model="model-two",
            max_attempts=2,
            opener=timeout_opener,
        )
        with self.assertRaisesRegex(PlannerError, "transport") as raised:
            retrying.complete([], [])
        self.assertEqual(2, attempts)
        self.assertNotIn("private prompt", str(raised.exception))

    def test_client_maps_domain_tool_names_to_provider_safe_names(self) -> None:
        captured: list[dict[str, object]] = []
        response = {
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_safe",
                                "function": {
                                    "name": "lyrics_edit",
                                    "arguments": '{"text":"new"}',
                                },
                            }
                        ],
                    },
                }
            ]
        }

        class Reply:
            def read(self) -> bytes:
                return json.dumps(response).encode()

        def opener(request: object, timeout: float) -> Reply:
            captured.append(json.loads(request.data))  # type: ignore[attr-defined]
            return Reply()

        client = OpenAICompatibleClient(
            base_url="https://provider.test/v1",
            api_key="secret",
            model="model",
            opener=opener,
        )
        reply = client.complete(
            [
                Message(
                    Role.ASSISTANT,
                    "",
                    tool_calls=(ToolCall("call_prior", "lyrics.edit", {"text": "old"}),),
                ),
                Message(Role.TOOL, "{}", "lyrics.edit", "call_prior"),
            ],
            [
                {
                    "type": "function",
                    "function": {
                        "name": "lyrics.edit",
                        "description": "Edit lyrics",
                        "parameters": {"type": "object"},
                    },
                }
            ],
        )

        self.assertEqual("lyrics.edit", reply.tool_calls[0].name)
        payload = captured[0]
        function = payload["tools"][0]["function"]  # type: ignore[index]
        self.assertEqual("lyrics_edit", function["name"])  # type: ignore[index]
        assistant = payload["messages"][0]  # type: ignore[index]
        self.assertEqual(
            "lyrics_edit",
            assistant["tool_calls"][0]["function"]["name"],  # type: ignore[index]
        )
        tool_message = payload["messages"][1]  # type: ignore[index]
        self.assertEqual("lyrics_edit", tool_message["name"])  # type: ignore[index]

    def test_client_rejects_non_object_tool_arguments(self) -> None:
        raw = (
            b'{"choices":[{"message":{"tool_calls":[{"id":"c","function":'
            b'{"name":"lyrics.edit","arguments":"[]"}}]},"finish_reason":"tool_calls"}]}'
        )
        with self.assertRaisesRegex(PlannerError, "invalid"):
            OpenAICompatibleClient._decode(raw)


if __name__ == "__main__":
    unittest.main()
