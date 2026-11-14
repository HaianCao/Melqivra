"""Real PostgreSQL project and immutable-revision contract tests."""

from __future__ import annotations

import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

import psycopg

from agent_music.domain import DocumentType, ProjectId, RevisionId, UserId
from agent_music.postgres_project_repository import PostgresProjectRepository
from agent_music.project_repository import (
    CorruptRevisionError,
    InvalidProjectCursorError,
    ProjectImport,
    ProjectImportConflictError,
    ProjectImportRevision,
    ProjectImportSelection,
    RevisionConflictError,
)

POSTGRES_DSN = os.getenv("MELQIVRA_TEST_POSTGRES_DSN", "")


@unittest.skipUnless(POSTGRES_DSN, "MELQIVRA_TEST_POSTGRES_DSN is not configured")
class PostgresProjectRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repository = PostgresProjectRepository(POSTGRES_DSN)
        self.addCleanup(self.repository.close)
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as connection:
            connection.execute(
                """
                TRUNCATE TABLE
                    evaluation_ratings,
                    evaluation_assignments,
                    evaluation_metrics,
                    evaluation_reports,
                    evaluation_candidates,
                    evaluation_experiments,
                    chat_events,
                    chat_turns,
                    chat_conversations,
                    artifacts,
                    artifact_batches,
                    tool_audit_events,
                    tool_executions,
                    approval_requests,
                    project_revision_index,
                    project_revisions,
                    projects
                RESTART IDENTITY
                """
            )
        self.alice = UserId("usr_alice")
        self.project = self.repository.create_project(
            owner_id=self.alice,
            title="PostgreSQL song",
            project_id=ProjectId("prj_postgres_song"),
            created_at=1.0,
        )

    def test_revision_ancestry_acceptance_and_stable_order_match_sqlite(self) -> None:
        first = self.repository.commit_revision(
            owner_id=self.alice,
            project_id=self.project.id,
            document_type=DocumentType.LYRICS,
            payload={"line_ids": ["lin_one"], "texts": ["Một"]},
            expected_working_revision_id=None,
            actor="user",
            reason="initial",
            revision_id=RevisionId("rev_pg_one"),
            created_at=2.0,
        )
        second = self.repository.commit_revision(
            owner_id=self.alice,
            project_id=self.project.id,
            document_type=DocumentType.LYRICS,
            payload={"line_ids": ["lin_one"], "texts": ["Một mới"]},
            expected_working_revision_id=first.id,
            actor="agent",
            reason="revision",
            revision_id=RevisionId("rev_pg_two"),
            created_at=2.0,
        )
        accepted = self.repository.accept_revision(
            owner_id=self.alice,
            project_id=self.project.id,
            document_type=DocumentType.LYRICS,
            revision_id=first.id,
            expected_working_revision_id=second.id,
        )

        self.assertEqual(first.id, second.parent_revision_id)
        self.assertEqual(
            (first, second),
            self.repository.list_revisions(
                owner_id=self.alice,
                project_id=self.project.id,
                document_type=DocumentType.LYRICS,
            ),
        )
        self.assertEqual(["lin_one"], self.repository.revision_payload(second)["line_ids"])
        selection = accepted.selections[0]
        self.assertEqual(second.id, selection.working_revision_id)
        self.assertEqual(first.id, selection.accepted_revision_id)

    def test_cross_tenant_reads_and_mutations_do_not_reveal_project(self) -> None:
        bob = UserId("usr_bob")
        for operation in (
            lambda: self.repository.get_project(owner_id=bob, project_id=self.project.id),
            lambda: self.repository.get_index(owner_id=bob, project_id=self.project.id),
            lambda: self.repository.list_revisions(
                owner_id=bob,
                project_id=self.project.id,
                document_type=DocumentType.BRIEF,
            ),
            lambda: self.repository.commit_revision(
                owner_id=bob,
                project_id=self.project.id,
                document_type=DocumentType.BRIEF,
                payload={"concept": "hidden"},
                expected_working_revision_id=None,
                actor="bob",
                reason="unauthorized",
            ),
            lambda: self.repository.rename_project(
                owner_id=bob,
                project_id=self.project.id,
                title="Stolen name",
            ),
            lambda: self.repository.delete_project(
                owner_id=bob,
                project_id=self.project.id,
            ),
        ):
            with self.subTest(operation=operation), self.assertRaises(KeyError):
                operation()

    def test_project_pagination_is_stable_and_tenant_scoped(self) -> None:
        second = self.repository.create_project(
            owner_id=self.alice,
            title="Second",
            project_id=ProjectId("prj_pg_second"),
            created_at=2.0,
        )
        third = self.repository.create_project(
            owner_id=self.alice,
            title="Third",
            project_id=ProjectId("prj_pg_third"),
            created_at=3.0,
        )
        self.repository.create_project(
            owner_id=UserId("usr_bob"),
            title="Private",
            project_id=ProjectId("prj_pg_private"),
            created_at=1.5,
        )

        first_page = self.repository.list_projects(owner_id=self.alice, limit=2)
        self.assertEqual((self.project, second), first_page.items)
        self.assertEqual(str(second.id), first_page.next_cursor)
        second_page = self.repository.list_projects(
            owner_id=self.alice,
            limit=2,
            cursor=first_page.next_cursor,
        )
        self.assertEqual((third,), second_page.items)
        self.assertIsNone(second_page.next_cursor)
        with self.assertRaises(InvalidProjectCursorError):
            self.repository.list_projects(
                owner_id=UserId("usr_bob"),
                limit=2,
                cursor=str(second.id),
            )

    def test_project_rename_and_tombstone_preserve_immutable_history(self) -> None:
        revision = self.repository.commit_revision(
            owner_id=self.alice,
            project_id=self.project.id,
            document_type=DocumentType.BRIEF,
            payload={"concept": "preserved"},
            expected_working_revision_id=None,
            actor="user",
            reason="initial",
        )
        renamed = self.repository.rename_project(
            owner_id=self.alice,
            project_id=self.project.id,
            title="  PostgreSQL renamed  ",
        )
        self.assertEqual("PostgreSQL renamed", renamed.title)

        self.repository.delete_project(
            owner_id=self.alice,
            project_id=self.project.id,
            deleted_at=4.0,
        )
        with self.assertRaises(KeyError):
            self.repository.get_project(owner_id=self.alice, project_id=self.project.id)
        with self.assertRaises(KeyError):
            self.repository.get_revision(
                owner_id=self.alice,
                project_id=self.project.id,
                revision_id=revision.id,
            )
        self.assertEqual((), self.repository.list_projects(owner_id=self.alice, limit=10).items)

        with psycopg.connect(POSTGRES_DSN) as connection:
            project_row = connection.execute(
                "SELECT title, deleted_at FROM projects WHERE id = %s",
                (str(self.project.id),),
            ).fetchone()
            revision_count = connection.execute(
                "SELECT COUNT(*) FROM project_revisions WHERE project_id = %s",
                (str(self.project.id),),
            ).fetchone()
        self.assertEqual(("PostgreSQL renamed", 4.0), project_row)
        self.assertEqual(1, revision_count[0])

    def test_competing_writers_allow_exactly_one_optimistic_commit(self) -> None:
        first = self.repository.commit_revision(
            owner_id=self.alice,
            project_id=self.project.id,
            document_type=DocumentType.BRIEF,
            payload={"concept": "base"},
            expected_working_revision_id=None,
            actor="user",
            reason="initial",
        )
        peer = PostgresProjectRepository(POSTGRES_DSN)
        barrier = threading.Barrier(2)

        def commit(repository: PostgresProjectRepository, revision_id: str) -> str | None:
            barrier.wait()
            try:
                revision = repository.commit_revision(
                    owner_id=self.alice,
                    project_id=self.project.id,
                    document_type=DocumentType.BRIEF,
                    payload={"concept": revision_id},
                    expected_working_revision_id=first.id,
                    actor="agent",
                    reason="competing writer",
                    revision_id=RevisionId(revision_id),
                )
            except RevisionConflictError:
                return None
            return str(revision.id)

        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = tuple(
                    executor.map(
                        lambda item: commit(*item),
                        (
                            (self.repository, "rev_competing_one"),
                            (peer, "rev_competing_two"),
                        ),
                    )
                )
        finally:
            peer.close()

        winners = [result for result in results if result is not None]
        self.assertEqual(1, len(winners))
        revisions = self.repository.list_revisions(
            owner_id=self.alice,
            project_id=self.project.id,
            document_type=DocumentType.BRIEF,
        )
        self.assertEqual(2, len(revisions))
        self.assertEqual(first.id, revisions[1].parent_revision_id)

    def test_database_trigger_prevents_revision_mutation(self) -> None:
        revision = self.repository.commit_revision(
            owner_id=self.alice,
            project_id=self.project.id,
            document_type=DocumentType.BLUEPRINT,
            payload={"sections": ["sec_intro"]},
            expected_working_revision_id=None,
            actor="user",
            reason="initial",
        )
        with (
            psycopg.connect(POSTGRES_DSN, autocommit=True) as connection,
            self.assertRaisesRegex(psycopg.errors.RaiseException, "immutable"),
        ):
            connection.execute(
                "UPDATE project_revisions SET actor = 'tampered' WHERE id = %s",
                (str(revision.id),),
            )

    def test_checksum_detects_database_corruption(self) -> None:
        revision = self.repository.commit_revision(
            owner_id=self.alice,
            project_id=self.project.id,
            document_type=DocumentType.GENERATION_PLAN,
            payload={"seed": 7},
            expected_working_revision_id=None,
            actor="user",
            reason="initial",
        )
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as connection:
            connection.execute(
                "ALTER TABLE project_revisions DISABLE TRIGGER immutable_project_revisions_update"
            )
            try:
                connection.execute(
                    "UPDATE project_revisions SET payload_json = '{\"seed\":8}' WHERE id = %s",
                    (str(revision.id),),
                )
            finally:
                connection.execute(
                    "ALTER TABLE project_revisions "
                    "ENABLE TRIGGER immutable_project_revisions_update"
                )
        with self.assertRaises(CorruptRevisionError):
            self.repository.get_revision(
                owner_id=self.alice,
                project_id=self.project.id,
                revision_id=revision.id,
            )

    def test_atomic_project_import_matches_sqlite_and_rolls_back_conflicts(self) -> None:
        imported = ProjectImport(
            project_id=ProjectId("prj_pg_imported"),
            title="Imported",
            created_at=10.0,
            revisions=(
                ProjectImportRevision(
                    id=RevisionId("rev_pg_imported"),
                    document_type=DocumentType.BRIEF,
                    parent_revision_id=None,
                    payload={"concept": "portable"},
                    actor="user",
                    reason="archive",
                    created_at=11.0,
                ),
            ),
            selections=(
                ProjectImportSelection(
                    document_type=DocumentType.BRIEF,
                    working_revision_id=RevisionId("rev_pg_imported"),
                    accepted_revision_id=RevisionId("rev_pg_imported"),
                ),
            ),
        )
        project = self.repository.import_project(owner_id=self.alice, project=imported)
        self.assertEqual(imported.project_id, project.id)
        self.assertEqual(
            imported.revisions[0].payload,
            self.repository.revision_payload(
                self.repository.get_revision(
                    owner_id=self.alice,
                    project_id=project.id,
                    revision_id=imported.revisions[0].id,
                )
            ),
        )

        collision = ProjectImport(
            project_id=ProjectId("prj_pg_import_rollback"),
            title="Rollback",
            created_at=12.0,
            revisions=(
                ProjectImportRevision(
                    id=RevisionId("rev_pg_imported"),
                    document_type=DocumentType.BRIEF,
                    parent_revision_id=None,
                    payload={"concept": "collision"},
                    actor="user",
                    reason="archive",
                    created_at=13.0,
                ),
            ),
            selections=(
                ProjectImportSelection(
                    document_type=DocumentType.BRIEF,
                    working_revision_id=RevisionId("rev_pg_imported"),
                    accepted_revision_id=None,
                ),
            ),
        )
        with self.assertRaises(ProjectImportConflictError):
            self.repository.import_project(owner_id=self.alice, project=collision)
        with self.assertRaises(KeyError):
            self.repository.get_project(
                owner_id=self.alice,
                project_id=collision.project_id,
            )


if __name__ == "__main__":
    unittest.main()
