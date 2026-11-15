# ADR-0010: User confirmations resolve exact pending chat actions

- Status: Accepted
- Date: 2026-11-15
- Owners: maintainers
- Supersedes: none

## Context

Chat is the primary studio surface, but the existing revision workflow forced a
user to leave the conversation and repeat the same approval in Documents. The
planner could propose an exact action, yet a later user message such as
`accept` was treated as ordinary model input. Giving the model a general
approval permission would let ambiguous language bypass revision fences,
backend selection, cost review, or the durable GPU job boundary.

## Decision

The service may resolve a user-authored chat confirmation without another
planner call only when it matches a small deterministic command vocabulary and
there is exactly one still-valid pending action for that project. The pending
action must have been emitted previously from an allowlisted typed domain tool
or derived from an exact server generation candidate. Its identifiers,
revision fence, backend pin, request checksum, approval object, and job payload
remain server-owned.

The web client may render an action button from the same exact contract. A
button click and a recognized chat confirmation invoke the same application
service and authorization checks. The resulting user turn and action outcome
remain durable and replayable.

The planner never interprets approval language and never receives a reusable
approval capability. Ambiguous, stale, missing, or multiple pending actions do
not mutate state. The service asks the user to choose a targeted button instead.
Plain revision acceptance does not imply paid generation. Generation requires
an explicit generate command or an `Approve and generate` button for one exact
backend request; all audio work still enters the durable fenced job boundary.

Manual Documents and Generate controls remain available and use the same
authoritative services.

## Alternatives considered

- Give `revision.accept` and generation tools blanket permission after the user
  says yes: rejected because the model could bind approval to the wrong target.
- Treat arbitrary affirmative prose as approval: rejected because it is not
  deterministic across languages and can be induced by project content.
- Keep browser-only approval: safe but conflicts with chat as the primary
  control surface and needlessly repeats an exact decision.
- Automatically generate after accepting a generation-plan revision: rejected
  because document acceptance and expensive backend execution are distinct
  decisions.

## Consequences

Chat becomes a complete control surface for exact revision acceptance and
generation submission while the LLM remains non-authoritative. Pending-action
resolution and command vocabulary require dedicated tests in English and
Vietnamese. UI action cards must explain the creative decision first and hide
technical identifiers in optional system details. Multi-backend or multi-action
states require an explicit targeted choice.

## Validation

- Exact button and chat confirmation reach the same fenced domain operation.
- Ambiguous, stale, cross-tenant, repeated, and multiple-pending confirmations
  cannot mutate state.
- Generation confirmation binds one backend, checksum, approval, and durable
  idempotency key before queue submission.
- Planner execution is skipped for recognized confirmations and cannot grant
  itself approval.
- Browser tests cover keyboard, mobile, replay, cancellation, and manual
  fallback controls.
