# Architecture Decision Records

ADRs record durable decisions that constrain future implementation. They explain
why a choice was made, which alternatives were considered, and its consequences.

Status values are `Proposed`, `Accepted`, `Superseded`, or `Deprecated`.
Accepted ADRs are immutable except for spelling or link fixes. Replace a decision
with a new ADR that links to and supersedes the old one.

## Index

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-domain-tools-are-the-agent-authority.md) | Domain tools are the agent authority | Accepted |
| [0002](0002-all-gpu-work-uses-the-job-boundary.md) | All GPU work uses the job boundary | Accepted |
| [0003](0003-capability-based-runner-abstraction.md) | Capability-based runner abstraction | Accepted |
| [0004](0004-ace-step-is-research-only-on-t4.md) | Keep pinned ACE-Step research-only on T4 | Accepted |
| [0005](0005-modal-is-the-default-remote-transport.md) | Modal is the default remote transport | Accepted |
| [0006](0006-require-client-approved-multi-backend-routing.md) | Require client-approved multi-backend routing | Accepted |
| [0007](0007-postgresql-is-the-service-authority.md) | PostgreSQL is the durable service authority | Accepted |
| [0008](0008-web-studio-is-a-same-origin-client.md) | Same-origin typed web studio | Accepted |
| [0009](0009-evaluation-evidence-is-immutable-and-claim-bounded.md) | Immutable, claim-bounded evaluation evidence | Accepted |
| [0010](0010-user-confirmations-resolve-exact-pending-chat-actions.md) | User confirmations resolve exact pending chat actions | Accepted |
| [0011](0011-generation-approval-pins-current-working-contract.md) | Generation approval pins the current working contract | Accepted |
| [0012](0012-configured-chat-promotes-validated-documents.md) | Configured chat promotes validated documents | Accepted |
| [0013](0013-bound-vietnamese-dual-backend-experiments.md) | Bound unsupported Vietnamese dual-backend experiments | Accepted |
| [0014](0014-bound-vietnamese-full-song-pilots.md) | Bound Vietnamese full-song dual-backend pilots | Accepted |

Use [0000-template.md](0000-template.md) for new decisions.

