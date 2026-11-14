"""Durable approval policy boundary for consequential actions."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from agent_music.domain import ProjectId, UserId, validate_identifier


class ApprovalPolicyError(RuntimeError):
    """An approval is unavailable, mismatched, or not approved."""


class RiskClass(StrEnum):
    """Consequential action categories that require explicit consent."""

    GPU = "gpu"
    EXTERNAL = "external"
    IDENTITY = "identity"
    DESTRUCTIVE = "destructive"


class ApprovalDecision(StrEnum):
    """One-way approval decision state."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """One exact, tenant-scoped consequential-action approval."""

    approval_id: str
    action: str
    risk: RiskClass
    project_id: ProjectId
    user_id: UserId
    decision: ApprovalDecision = ApprovalDecision.PENDING
    created_at: float | None = None
    decided_at: float | None = None
    decision_actor: str | None = None


class ApprovalRepository(Protocol):
    """Tenant-scoped durable authority for approval requests and decisions."""

    def close(self) -> None: ...

    def propose(self, request: ApprovalRequest) -> ApprovalRequest: ...

    def decide(
        self,
        *,
        approval_id: str,
        user_id: UserId,
        approved: bool,
        actor: str = "user",
    ) -> ApprovalRequest: ...

    def get_for_user(self, *, approval_id: str, user_id: UserId) -> ApprovalRequest: ...

    def latest_for_action(
        self,
        *,
        user_id: UserId,
        project_id: ProjectId,
        action: str,
        risk: RiskClass,
    ) -> ApprovalRequest | None: ...

    def approved_actions(self, *, user_id: UserId, project_id: ProjectId) -> frozenset[str]: ...

    def require_approved(
        self,
        *,
        approval_id: str,
        user_id: UserId,
        project_id: ProjectId,
        action: str,
        risk: RiskClass,
    ) -> ApprovalRequest: ...


class InMemoryApprovalRepository:
    """Thread-safe development adapter implementing the durable approval contract."""

    def __init__(self, *, wall_clock: Callable[[], float] = time.time) -> None:
        self._wall_clock = wall_clock
        self._requests: dict[str, ApprovalRequest] = {}
        self._lock = threading.RLock()

    def close(self) -> None:
        """Release adapter resources; the in-memory adapter owns none."""

    def propose(self, request: ApprovalRequest) -> ApprovalRequest:
        """Create one pending request and reject identifier reuse."""

        validate_approval_request(request)
        if request.decision is not ApprovalDecision.PENDING:
            raise ValueError("A new approval request must be pending")
        created = replace(request, created_at=request.created_at or self._wall_clock())
        with self._lock:
            if request.approval_id in self._requests:
                raise ValueError("Duplicate approval ID")
            self._requests[request.approval_id] = created
        return created

    def decide(
        self,
        *,
        approval_id: str,
        user_id: UserId,
        approved: bool,
        actor: str = "user",
    ) -> ApprovalRequest:
        """Commit one final decision without revealing another tenant's request."""

        if not actor.strip():
            raise ValueError("Approval decision actor must not be empty")
        with self._lock:
            current = self._requests.get(approval_id)
            if current is None or current.user_id != user_id:
                raise KeyError(approval_id)
            if current.decision is not ApprovalDecision.PENDING:
                raise ValueError("Approval is already decided")
            decided = replace(
                current,
                decision=(ApprovalDecision.APPROVED if approved else ApprovalDecision.REJECTED),
                decided_at=self._wall_clock(),
                decision_actor=actor.strip(),
            )
            self._requests[approval_id] = decided
        return decided

    def get_for_user(self, *, approval_id: str, user_id: UserId) -> ApprovalRequest:
        """Load one approval without disclosing another tenant's request."""

        with self._lock:
            current = self._requests.get(approval_id)
        if current is None or current.user_id != user_id:
            raise KeyError(approval_id)
        return current

    def latest_for_action(
        self,
        *,
        user_id: UserId,
        project_id: ProjectId,
        action: str,
        risk: RiskClass,
    ) -> ApprovalRequest | None:
        """Return the newest exact approval proposal for one action."""

        with self._lock:
            matches = [
                request
                for request in self._requests.values()
                if request.user_id == user_id
                and request.project_id == project_id
                and request.action == action
                and request.risk is risk
            ]
        return max(
            matches,
            key=lambda request: (request.created_at or 0.0, request.approval_id),
            default=None,
        )

    def approved_actions(self, *, user_id: UserId, project_id: ProjectId) -> frozenset[str]:
        """Return approved actions scoped to exactly one tenant project."""

        with self._lock:
            return frozenset(
                request.action
                for request in self._requests.values()
                if request.user_id == user_id
                and request.project_id == project_id
                and request.decision is ApprovalDecision.APPROVED
            )

    def require_approved(
        self,
        *,
        approval_id: str,
        user_id: UserId,
        project_id: ProjectId,
        action: str,
        risk: RiskClass,
    ) -> ApprovalRequest:
        """Resolve one exact approval without leaking other users' requests."""

        with self._lock:
            current = self._requests.get(approval_id)
        return require_matching_approval(
            current,
            user_id=user_id,
            project_id=project_id,
            action=action,
            risk=risk,
        )


class SqliteApprovalRepository:
    """SQLite authority for durable, tenant-scoped approval decisions."""

    def __init__(
        self,
        database_path: Path,
        *,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._wall_clock = wall_clock
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            database_path,
            check_same_thread=False,
            isolation_level=None,
        )
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA foreign_keys=ON")
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS approval_requests (
                    approval_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    risk_class TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    decided_at REAL,
                    decision_actor TEXT,
                    CHECK (LENGTH(TRIM(action)) BETWEEN 1 AND 512),
                    CHECK (risk_class IN ('gpu', 'external', 'identity', 'destructive')),
                    CHECK (decision IN ('pending', 'approved', 'rejected')),
                    CHECK (
                        (decision = 'pending' AND decided_at IS NULL AND decision_actor IS NULL)
                        OR
                        (decision IN ('approved', 'rejected')
                            AND decided_at IS NOT NULL
                            AND LENGTH(TRIM(decision_actor)) > 0)
                    )
                );
                CREATE INDEX IF NOT EXISTS ix_approval_requests_project_decision
                ON approval_requests(user_id, project_id, decision, created_at, approval_id);
                CREATE TRIGGER IF NOT EXISTS approval_request_one_way_update
                BEFORE UPDATE ON approval_requests
                FOR EACH ROW
                WHEN OLD.approval_id <> NEW.approval_id
                  OR OLD.user_id <> NEW.user_id
                  OR OLD.project_id <> NEW.project_id
                  OR OLD.action <> NEW.action
                  OR OLD.risk_class <> NEW.risk_class
                  OR OLD.created_at <> NEW.created_at
                  OR OLD.decision <> 'pending'
                  OR NEW.decision NOT IN ('approved', 'rejected')
                BEGIN
                    SELECT RAISE(ABORT, 'approval request transition is invalid');
                END;
                CREATE TRIGGER IF NOT EXISTS approval_request_no_delete
                BEFORE DELETE ON approval_requests
                FOR EACH ROW
                BEGIN
                    SELECT RAISE(ABORT, 'approval requests are retained');
                END;
                """
            )

    def close(self) -> None:
        """Close the underlying SQLite connection."""

        with self._lock:
            self._connection.close()

    def propose(self, request: ApprovalRequest) -> ApprovalRequest:
        """Persist one immutable pending approval request."""

        validate_approval_request(request)
        if request.decision is not ApprovalDecision.PENDING:
            raise ValueError("A new approval request must be pending")
        created = replace(request, created_at=request.created_at or self._wall_clock())
        with self._lock:
            try:
                self._connection.execute(
                    """
                    INSERT INTO approval_requests(
                        approval_id, user_id, project_id, action, risk_class,
                        decision, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (
                        created.approval_id,
                        str(created.user_id),
                        str(created.project_id),
                        created.action,
                        created.risk.value,
                        created.created_at,
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise ValueError("Duplicate approval ID") from error
        return created

    def decide(
        self,
        *,
        approval_id: str,
        user_id: UserId,
        approved: bool,
        actor: str = "user",
    ) -> ApprovalRequest:
        """Commit one final tenant-scoped decision."""

        if not actor.strip():
            raise ValueError("Approval decision actor must not be empty")
        decision = ApprovalDecision.APPROVED if approved else ApprovalDecision.REJECTED
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = self._connection.execute(
                    """
                    UPDATE approval_requests
                    SET decision = ?, decided_at = ?, decision_actor = ?
                    WHERE approval_id = ? AND user_id = ? AND decision = 'pending'
                    """,
                    (
                        decision.value,
                        self._wall_clock(),
                        actor.strip(),
                        approval_id,
                        str(user_id),
                    ),
                )
                if cursor.rowcount != 1:
                    current = self._connection.execute(
                        """
                        SELECT approval_id FROM approval_requests
                        WHERE approval_id = ? AND user_id = ?
                        """,
                        (approval_id, str(user_id)),
                    ).fetchone()
                    if current is None:
                        raise KeyError(approval_id)
                    raise ValueError("Approval is already decided")
                self._connection.execute("COMMIT")
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
        return self.get_for_user(approval_id=approval_id, user_id=user_id)

    def get_for_user(self, *, approval_id: str, user_id: UserId) -> ApprovalRequest:
        """Load one approval without disclosing another tenant's request."""

        with self._lock:
            row = self._connection.execute(
                """
                SELECT * FROM approval_requests
                WHERE approval_id = ? AND user_id = ?
                """,
                (approval_id, str(user_id)),
            ).fetchone()
        if row is None:
            raise KeyError(approval_id)
        return self._row_to_request(row)

    def latest_for_action(
        self,
        *,
        user_id: UserId,
        project_id: ProjectId,
        action: str,
        risk: RiskClass,
    ) -> ApprovalRequest | None:
        """Return the newest exact approval proposal for one action."""

        with self._lock:
            row = self._connection.execute(
                """
                SELECT * FROM approval_requests
                WHERE user_id = ? AND project_id = ? AND action = ? AND risk_class = ?
                ORDER BY created_at DESC, approval_id DESC
                LIMIT 1
                """,
                (str(user_id), str(project_id), action, risk.value),
            ).fetchone()
        return self._row_to_request(row) if row is not None else None

    def approved_actions(self, *, user_id: UserId, project_id: ProjectId) -> frozenset[str]:
        """Return approved actions scoped to exactly one tenant project."""

        with self._lock:
            rows = self._connection.execute(
                """
                SELECT action FROM approval_requests
                WHERE user_id = ? AND project_id = ? AND decision = 'approved'
                """,
                (str(user_id), str(project_id)),
            ).fetchall()
        return frozenset(str(row["action"]) for row in rows)

    def require_approved(
        self,
        *,
        approval_id: str,
        user_id: UserId,
        project_id: ProjectId,
        action: str,
        risk: RiskClass,
    ) -> ApprovalRequest:
        """Resolve one exact approval without cross-tenant disclosure."""

        try:
            current = self.get_for_user(approval_id=approval_id, user_id=user_id)
        except KeyError:
            current = None
        return require_matching_approval(
            current,
            user_id=user_id,
            project_id=project_id,
            action=action,
            risk=risk,
        )

    @staticmethod
    def _row_to_request(row: sqlite3.Row) -> ApprovalRequest:
        return ApprovalRequest(
            approval_id=str(row["approval_id"]),
            action=str(row["action"]),
            risk=RiskClass(str(row["risk_class"])),
            project_id=ProjectId(str(row["project_id"])),
            user_id=UserId(str(row["user_id"])),
            decision=ApprovalDecision(str(row["decision"])),
            created_at=float(row["created_at"]),
            decided_at=(float(row["decided_at"]) if row["decided_at"] is not None else None),
            decision_actor=(
                str(row["decision_actor"]) if row["decision_actor"] is not None else None
            ),
        )


def require_matching_approval(
    current: ApprovalRequest | None,
    *,
    user_id: UserId,
    project_id: ProjectId,
    action: str,
    risk: RiskClass,
) -> ApprovalRequest:
    """Apply the shared non-disclosing exact-approval policy."""

    if current is None or current.user_id != user_id or current.project_id != project_id:
        raise ApprovalPolicyError("Approval is unavailable")
    if current.action != action or current.risk is not risk:
        raise ApprovalPolicyError("Approval does not match the requested action")
    if current.decision is not ApprovalDecision.APPROVED:
        raise ApprovalPolicyError("Approval is not approved")
    return current


def validate_approval_request(request: ApprovalRequest) -> None:
    """Validate one approval proposal consistently across adapters."""

    validate_identifier(request.approval_id)
    validate_identifier(str(request.user_id))
    validate_identifier(str(request.project_id))
    if not request.action.strip() or len(request.action) > 512:
        raise ValueError("Approval action must contain 1 to 512 characters")
