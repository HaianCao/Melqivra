"""CPU-only browser acceptance planner fixture tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_music.agent_harness import Message, Role, ToolContext
from agent_music.domain import DocumentType, ProjectId, UserId
from agent_music.project_repository import SqliteProjectRepository
from scripts.s08_browser_demo import DeterministicStudioExecutor


class S08BrowserDemoTests(unittest.TestCase):
    def test_chat_creates_working_revisions_without_accepting_them(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository = SqliteProjectRepository(Path(temporary) / "service.db")
            owner = UserId("usr_local")
            project_id = ProjectId("prj_browser_demo")
            repository.create_project(
                owner_id=owner,
                project_id=project_id,
                title="Browser demo",
                created_at=1.0,
            )
            executor = DeterministicStudioExecutor(repository)
            context = ToolContext(owner, project_id, str(owner), turn_id="turn_demo")
            try:
                events = tuple(
                    executor.run_stream(
                        context,
                        (Message(Role.USER, "Create a short instrumental."),),
                    )
                )
                index = repository.get_index(owner_id=owner, project_id=project_id)
                selections = {item.document_type: item for item in index.selections}

                self.assertEqual(
                    {
                        DocumentType.BRIEF,
                        DocumentType.BLUEPRINT,
                        DocumentType.GENERATION_PLAN,
                    },
                    set(selections),
                )
                self.assertTrue(
                    all(item.working_revision_id is not None for item in selections.values())
                )
                self.assertTrue(
                    all(item.accepted_revision_id is None for item in selections.values())
                )
                self.assertEqual(3, sum(event.kind.value == "diff" for event in events))
                approvals = tuple(event for event in events if event.kind.value == "approval")
                self.assertEqual(3, len(approvals))
                approval = approvals[0]
                self.assertEqual("brief", approval.data["document_type"])
                self.assertEqual(
                    str(selections[DocumentType.BRIEF].working_revision_id),
                    approval.data["revision_id"],
                )
                self.assertIn("plain `accept`", events[-1].data["text"].lower())

                replay = tuple(
                    executor.run_stream(
                        context,
                        (Message(Role.USER, "Do it again."),),
                    )
                )
                self.assertEqual(1, len(replay))
                self.assertEqual(index, repository.get_index(owner_id=owner, project_id=project_id))
            finally:
                repository.close()


if __name__ == "__main__":
    unittest.main()
