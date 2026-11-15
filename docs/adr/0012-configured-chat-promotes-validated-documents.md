# ADR-0012: Configured chat promotes validated creative documents

- Status: Accepted
- Date: 2026-11-15
- Owners: maintainers
- Supersedes: the optional-only accepted marker for configured chat in ADR-0011

## Context

ADR-0011 removed per-document approval interruptions and allowed generation to
pin the immutable working song contract. Configured chat still left every
agent-authored document with `accepted_revision_id = null`, however. Documents
therefore showed a misleading unaccepted state even though the user had
delegated composition through their prompt and the server had already validated
and committed the exact immutable revision.

Generic confirmations also retained the older revision-accept precedence. After
the planner prepared a Generation Plan and asked whether to create audio, a
Vietnamese `đồng ý` could be routed to several historical document decisions
instead of the exact current generation candidate.

## Decision

Every successful Brief, Blueprint, Lyrics, or Generation Plan edit made through
the configured chat tool boundary is immediately promoted to the accepted
selection for that document. Promotion is performed by the trusted tool service
after immutable commit with an exact working-revision fence. The planner still
cannot call `revision.accept`, forge a revision, bypass validation, or authorize
GPU work. Manual document editing and historical restore retain their existing
explicit selection behavior.

Normal chat no longer treats an unqualified confirmation as a document-accept
command. Targeted manual commands such as `accept lyrics` remain compatible.
When the current working contract resolves an exact generation candidate, an
unqualified English or Vietnamese affirmative may authorize that candidate. If
several backends are available, the server asks the user to choose one; it never
guesses or silently falls back. Replies use the language of the confirmation.

Generation remains consequential and unchanged: the server compiles and
checksums the current immutable working contract, creates the exact GPU approval,
records the user's decision, and enters the durable fenced job boundary. Merely
editing or promoting documents never starts audio work.

## Alternatives considered

- Keep accepted selections null and hide them only in the browser: rejected
  because other clients would still observe a state that contradicts the
  delegated configured-chat workflow.
- Restore four explicit document approvals: rejected because it recreates the
  interruption removed by ADR-0011 without adding generation authority.
- Let the planner interpret `yes` or `đồng ý`: rejected because the model is not
  the approval authority and cannot bind an exact current checksum.
- Automatically generate after plan compilation: rejected because it removes the
  user's consequential cost decision.

## Consequences

Configured chat leaves Documents in a coherent current/accepted state without
four clicks. Accepted no longer means that the user manually inspected each
configured-chat edit; it means the trusted workflow selected that validated
immutable revision as the current canonical document. Audit actor and reason
still distinguish agent composition from manual review.

Legacy chat approval events may remain in durable history but are ignored by the
normal confirmation path and hidden from the conversation UI. Existing manual
accept endpoints remain compatible for non-chat curation.

## Validation

- Each configured-chat edit commits one immutable revision and promotes that
  exact revision with a working-revision fence.
- Failed validation or stale parents neither commit nor promote content.
- A Vietnamese affirmative after a ready Generation Plan queues the exact
  current candidate and responds in Vietnamese.
- Multiple generation candidates require an exact backend choice.
- Targeted manual document acceptance remains available, while an unqualified
  confirmation never selects among document revisions.
- No document edit or promotion creates a GPU job.
