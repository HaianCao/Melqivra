# ADR-0011: Generation approval pins the current working song contract

- Status: Accepted
- Date: 2026-11-15
- Owners: maintainers
- Supersedes: the per-document generation prerequisite in ADR-0010

## Context

The studio treated every creative document as a separate approval gate. A user
who asked the agent to create a complete song had to accept Brief, Blueprint,
Lyrics, and Generation Plan individually before the same content could be
reviewed again for generation. This made chat feel less capable than a normal
agent workspace even though all document edits were immutable and reversible.

Giving the planner blanket acceptance or GPU authority would remove the friction
but would also let model output grant its own consequential permission. Prompt
instructions alone are not an authorization boundary.

## Decision

Agent creative tools may append immutable working revisions and use those
revisions immediately for dependent planning work. Successful document edits do
not emit per-document approval cards in chat. Manual document acceptance remains
available as an optional curation marker, but it is no longer a prerequisite for
generation.

Generation preview and submission resolve one exact current working contract:
Brief, Blueprint, optional Lyrics, and Generation Plan. The Generation Plan must
pin those same working revision IDs. The server checks every revision and
checksum, compiles backend candidates from that immutable set, and binds the
explicit generation approval to the complete request checksum.

A user-authored generate command or exact backend button may approve and queue
that one contract. Creating or editing a plan never starts generation. If any
working revision changes, the candidate checksum changes and a stale approval or
submission is rejected. All audio work still crosses the durable fenced job
boundary.

The planner remains non-authoritative: it may read and edit allowlisted creative
documents, but it cannot approve GPU work, choose through an ambiguous backend
set, access raw infrastructure, or weaken server validation. Manual Documents
and Generate views continue to use the same contract compiler and approval
service.

## Alternatives considered

- Automatically accept every model-authored document: rejected because accepted
  selection would falsely imply that the user reviewed the exact content.
- Keep four document decisions plus generation approval: rejected because the
  repeated reversible gates do not add authority to the final immutable request.
- Rely only on a system prompt: rejected because prompt text cannot enforce
  authorization, tenant scope, revision fencing, checksum binding, or GPU cost.
- Generate directly from unversioned planner text: rejected because it would
  break reproducibility, audit, lineage, and stale-work protection.

## Consequences

One natural request can produce the complete structured song plan without
interrupting the conversation. The user makes one consequential decision when
generation is requested. Accepted revision markers remain useful for manual
curation but no longer block the normal agent workflow.

The generation compiler must support exact working selections and retain the
existing accepted-contract path for compatibility. Browser UI must hide
per-document approval noise, while system logs and manual Documents keep the
underlying immutable history inspectable.

## Validation

- Brief, Blueprint, Lyrics, and Generation Plan can be created in one agent flow
  with no intermediate approval mutation.
- Generation candidates pin the exact current working revision set and reject a
  plan that references any other revision.
- Editing any source revision invalidates the prior generation checksum.
- Typed generate commands and backend buttons still create an exact GPU approval
  and one durable job; plan creation alone creates none.
- Manual accepted-contract generation remains compatible.
- Browser evidence shows one uninterrupted planning conversation, no internal IDs
  in assistant prose, and no per-document approval cards.
