"""Real PostgreSQL artifact-publication metadata contract tests."""

from __future__ import annotations

import hashlib
import os
import unittest

import psycopg

from agent_music.artifact_repository import (
    ArtifactPublicationConflictError,
    ArtifactPublicationState,
    ArtifactSpec,
)
from agent_music.domain import (
    ArtifactId,
    DocumentType,
    ProjectId,
    RevisionId,
    UserId,
)
from agent_music.postgres_artifact_repository import PostgresArtifactRepository
from agent_music.postgres_locks import acquire_artifact_lifecycle_shared_lock
from agent_music.postgres_migrations import PostgresConnection
from agent_music.postgres_project_repository import PostgresProjectRepository
from agent_music.service_backup import PostgresServiceBackupCatalog

POSTGRES_DSN = os.getenv("MELQIVRA_TEST_POSTGRES_DSN", "")


@unittest.skipUnless(POSTGRES_DSN, "MELQIVRA_TEST_POSTGRES_DSN is not configured")
class PostgresArtifactRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repository = PostgresArtifactRepository(POSTGRES_DSN)
        self.projects = PostgresProjectRepository(POSTGRES_DSN)
        self.addCleanup(self.repository.close)
        self.addCleanup(self.projects.close)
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
        self.bob = UserId("usr_bob")
        self.project_id = ProjectId("prj_artifacts")
        self.projects.create_project(
            owner_id=self.alice,
            title="Artifact publication",
            project_id=self.project_id,
            created_at=1.0,
        )
        revision = self.projects.commit_revision(
            owner_id=self.alice,
            project_id=self.project_id,
            document_type=DocumentType.GENERATION_PLAN,
            payload={"operation": "text2music"},
            expected_working_revision_id=None,
            actor="user",
            reason="approved plan",
            revision_id=RevisionId("rev_artifact_plan"),
            created_at=2.0,
        )
        self.specs = (
            ArtifactSpec(
                ArtifactId("art_audio"),
                "artifacts/tenant/project/batch/art_audio",
                "audio/wav",
                5,
                hashlib.sha256(b"audio").hexdigest(),
                (revision.id,),
            ),
            ArtifactSpec(
                ArtifactId("art_manifest"),
                "artifacts/tenant/project/batch/art_manifest",
                "application/json",
                3,
                hashlib.sha256(b"{}\n").hexdigest(),
                (revision.id,),
            ),
        )

    def test_backup_snapshot_excludes_artifact_state_transitions(self) -> None:
        catalog = PostgresServiceBackupCatalog(POSTGRES_DSN)
        with catalog.snapshot():
            with self.assertRaises(psycopg.errors.LockNotAvailable):
                with psycopg.connect(POSTGRES_DSN) as connection, connection.transaction():
                    connection.execute("SET LOCAL lock_timeout = '100ms'")
                    protocol_connection: PostgresConnection = connection
                    acquire_artifact_lifecycle_shared_lock(protocol_connection)
        with psycopg.connect(POSTGRES_DSN) as connection, connection.transaction():
            protocol_connection = connection
            acquire_artifact_lifecycle_shared_lock(protocol_connection)

    def test_pending_is_invisible_then_atomic_publish_survives_restart(self) -> None:
        pending = self.repository.reserve_batch(
            owner_id=self.alice,
            project_id=self.project_id,
            batch_id="batch_artifacts",
            artifacts=self.specs,
            created_at=3.0,
        )
        self.assertIs(ArtifactPublicationState.PENDING, pending.state)
        with self.assertRaises(KeyError):
            self.repository.get_published_for_owner(
                owner_id=self.alice,
                artifact_id=ArtifactId("art_audio"),
            )

        published = self.repository.publish_batch(
            owner_id=self.alice,
            project_id=self.project_id,
            batch_id="batch_artifacts",
            published_at=4.0,
        )
        self.assertIs(ArtifactPublicationState.PUBLISHED, published.state)
        self.assertTrue(
            all(item.state is ArtifactPublicationState.PUBLISHED for item in published.artifacts)
        )
        reopened = PostgresArtifactRepository(POSTGRES_DSN)
        self.addCleanup(reopened.close)
        recovered = reopened.get_published_for_owner(
            owner_id=self.alice,
            artifact_id=ArtifactId("art_audio"),
        )
        self.assertEqual(self.specs[0].sha256, recovered.sha256)
        with self.assertRaises(KeyError):
            reopened.get_published_for_owner(
                owner_id=self.bob,
                artifact_id=ArtifactId("art_audio"),
            )

    def test_exact_retry_is_idempotent_and_changed_contract_is_rejected(self) -> None:
        first = self.repository.reserve_batch(
            owner_id=self.alice,
            project_id=self.project_id,
            batch_id="batch_artifacts",
            artifacts=self.specs,
        )
        second = self.repository.reserve_batch(
            owner_id=self.alice,
            project_id=self.project_id,
            batch_id="batch_artifacts",
            artifacts=self.specs,
        )
        self.assertEqual(first, second)
        changed = (
            ArtifactSpec(
                self.specs[0].artifact_id,
                self.specs[0].object_key,
                self.specs[0].media_type,
                self.specs[0].size_bytes,
                "0" * 64,
                self.specs[0].source_revision_ids,
            ),
            self.specs[1],
        )
        with self.assertRaises(ArtifactPublicationConflictError):
            self.repository.reserve_batch(
                owner_id=self.alice,
                project_id=self.project_id,
                batch_id="batch_artifacts",
                artifacts=changed,
            )
        with self.assertRaises(KeyError):
            self.repository.reserve_batch(
                owner_id=self.bob,
                project_id=self.project_id,
                batch_id="batch_unauthorized",
                artifacts=self.specs,
            )

    def test_unknown_revision_and_database_mutation_are_rejected(self) -> None:
        unknown_revision = (
            ArtifactSpec(
                ArtifactId("art_unknown"),
                "artifacts/tenant/project/batch/art_unknown",
                "audio/wav",
                1,
                hashlib.sha256(b"x").hexdigest(),
                (RevisionId("rev_unknown"),),
            ),
        )
        with self.assertRaises(KeyError):
            self.repository.reserve_batch(
                owner_id=self.alice,
                project_id=self.project_id,
                batch_id="batch_unknown",
                artifacts=unknown_revision,
            )
        self.repository.reserve_batch(
            owner_id=self.alice,
            project_id=self.project_id,
            batch_id="batch_artifacts",
            artifacts=self.specs,
        )
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as connection:
            with self.assertRaises(psycopg.Error):
                connection.execute(
                    "UPDATE artifacts SET sha256 = %s WHERE owner_id = %s AND id = %s",
                    ("0" * 64, str(self.alice), "art_audio"),
                )
            with self.assertRaises(psycopg.Error):
                connection.execute(
                    "DELETE FROM artifact_batches WHERE owner_id = %s AND batch_id = %s",
                    (str(self.alice), "batch_artifacts"),
                )
            with self.assertRaises(psycopg.Error):
                connection.execute(
                    """
                    UPDATE artifact_batches
                    SET state_changed_at = state_changed_at + 1
                    WHERE owner_id = %s AND batch_id = %s
                    """,
                    (str(self.alice), "batch_artifacts"),
                )

    def test_reconciliation_transitions_and_live_object_lookup_are_durable(self) -> None:
        pending = self.repository.reserve_batch(
            owner_id=self.alice,
            project_id=self.project_id,
            batch_id="batch_reconcile",
            artifacts=self.specs,
            created_at=3.0,
        )
        self.assertEqual(3.0, pending.state_changed_at)
        published = self.repository.publish_batch(
            owner_id=self.alice,
            project_id=self.project_id,
            batch_id="batch_reconcile",
            published_at=4.0,
        )
        self.assertEqual(4.0, published.state_changed_at)
        self.assertEqual(
            (published,),
            self.repository.list_batches_for_reconciliation(
                states=(ArtifactPublicationState.PUBLISHED,),
                changed_before=4.0,
                limit=10,
            ),
        )
        keys = tuple(spec.object_key for spec in self.specs)
        self.assertEqual(
            frozenset(keys),
            self.repository.known_live_object_keys((*keys, "artifacts/unknown")),
        )

        corrupt = self.repository.mark_batch_corrupt(
            owner_id=self.alice,
            project_id=self.project_id,
            batch_id="batch_reconcile",
            changed_at=5.0,
        )
        self.assertIs(ArtifactPublicationState.CORRUPT, corrupt.state)
        with self.assertRaises(KeyError):
            self.repository.mark_batch_corrupt(
                owner_id=self.bob,
                project_id=self.project_id,
                batch_id="batch_reconcile",
                changed_at=5.0,
            )
        deleting = self.repository.start_batch_deletion(
            owner_id=self.alice,
            project_id=self.project_id,
            batch_id="batch_reconcile",
            changed_at=6.0,
        )
        self.assertIs(ArtifactPublicationState.DELETING, deleting.state)
        deleted = self.repository.finish_batch_deletion(
            owner_id=self.alice,
            project_id=self.project_id,
            batch_id="batch_reconcile",
            deleted_at=7.0,
        )
        self.assertIs(ArtifactPublicationState.DELETED, deleted.state)
        self.assertEqual(7.0, deleted.deleted_at)
        self.assertEqual(frozenset(), self.repository.known_live_object_keys(keys))
        self.assertEqual(
            deleted,
            self.repository.start_batch_deletion(
                owner_id=self.alice,
                project_id=self.project_id,
                batch_id="batch_reconcile",
                changed_at=8.0,
            ),
        )

    def test_version_seven_metadata_backfills_reconciliation_time(self) -> None:
        self.repository.close()
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as connection:
            connection.execute(
                "ALTER TABLE artifact_batches DROP CONSTRAINT artifact_batches_state_time_order"
            )
            connection.execute("ALTER TABLE artifacts DROP CONSTRAINT artifacts_state_time_order")
            connection.execute("ALTER TABLE artifact_batches DROP COLUMN state_changed_at")
            connection.execute("ALTER TABLE artifacts DROP COLUMN state_changed_at")
            connection.execute("DROP INDEX IF EXISTS ix_artifact_batches_reconciliation")
            connection.execute(
                """
                CREATE INDEX ix_artifact_batches_reconciliation
                    ON artifact_batches(state, created_at, owner_id, project_id, batch_id)
                """
            )
            connection.execute("DELETE FROM schema_migrations WHERE version = 8")
            connection.execute(
                """
                INSERT INTO artifact_batches(
                    owner_id, project_id, batch_id, contract_sha256,
                    artifact_count, state, created_at
                ) VALUES (%s, %s, 'batch_v7', %s, 1, 'pending', 10)
                """,
                (str(self.alice), str(self.project_id), "0" * 64),
            )
            connection.execute(
                """
                INSERT INTO artifacts(
                    owner_id, project_id, batch_id, ordinal, id, object_key,
                    media_type, size_bytes, sha256, source_revision_ids,
                    state, created_at
                ) VALUES (
                    %s, %s, 'batch_v7', 0, 'art_v7', 'artifacts/v7/art_v7',
                    'audio/wav', 1, %s, '["rev_artifact_plan"]'::jsonb,
                    'pending', 10
                )
                """,
                (str(self.alice), str(self.project_id), hashlib.sha256(b"x").hexdigest()),
            )

        self.repository = PostgresArtifactRepository(POSTGRES_DSN)
        self.addCleanup(self.repository.close)
        recovered = self.repository.get_batch_for_owner(
            owner_id=self.alice,
            project_id=self.project_id,
            batch_id="batch_v7",
        )
        self.assertEqual(10.0, recovered.state_changed_at)
        self.assertEqual(10.0, recovered.artifacts[0].state_changed_at)


if __name__ == "__main__":
    unittest.main()
