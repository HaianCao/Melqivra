# S08 evidence — agentic web studio

Status: `DONE`

Recorded from: 2026-11-14 (Asia/Saigon)

## Entry audit

S07 closed at `47497e4` with annotated tag `stage-s07-durable-service`. Its
PostgreSQL and S3 service boundary provides tenant-scoped projects, immutable
revisions, exact approvals, durable tool replay and audit, globally serialized
GPU jobs, replayable job events, authorized artifacts, quotas, backup/restore,
and multi-process recovery.

The S08 audit found that the product is not yet usable as a browser studio:

- no frontend source tree, JavaScript dependency lock, browser build, or browser
  CI gate exists;
- the HTTP API exposes GPU jobs, job SSE, runner state, artifact download, and
  operations metrics, but not projects, revisions, approvals, agent chat,
  generation contracts, or take libraries;
- the agent harness emits typed proposal, diff, approval, result, warning, error,
  and final-text events, but chat turns and their replay cursors are not yet a
  durable browser service;
- project repositories do not yet expose tenant-scoped dashboard pagination;
- production authentication is intentionally injected, while the included
  `X-User-Id` identity remains development-only; the browser session and CSRF
  contract therefore needs an explicit adapter before production claims;
- no component, accessibility, narrow-viewport, refresh-recovery, or
  browser-level chat-to-audio evidence exists.

ADR-0008 selects a same-origin React/TypeScript/Vite client. FastAPI and the
accepted domain services remain authoritative, production uses an injected
HttpOnly browser session with CSRF protection, and the UI stores no provider or
service credentials. The client will use relative `/v1` contracts and replayable
server cursors.

## Planned checkpoints

1. Add the tenant-scoped project dashboard API, session bootstrap, React shell,
   locked web toolchain, component/contract tests, and protected CI gate.
2. Expose revision-backed brief, blueprint, lyrics, lock, diff, accept, restore,
   and import contracts with optimistic conflict UX.
3. Add durable chat turns/events and render tool, diff, approval, warning, error,
   and recovery cards.
4. Bind exact contract approval to generation submission and provide queue,
   runner, cancellation, retry, and refresh-safe progress UX.
5. Add take playback, manifest summaries, comparison, accessibility and narrow
   viewport evidence, security review, and the browser chat-to-audio demo.

## First checkpoint: authenticated project dashboard and web foundation

ADR-0008 is now implemented at the first browser boundary. The repository adds
a locked React 19, TypeScript 7, Vite 8, and Vitest 5 client under `web/`, plus a
dedicated protected CI job for clean installation, type checking, component and
accessibility tests, production build, and dependency audit. The responsive
studio shell has stable project navigation, conversation, revision inspector,
and take-library regions; skip navigation, visible focus, live announcements,
reduced-motion handling, semantic labels, narrow-view layout, and explicit
disabled states are present from the first slice.

The FastAPI service now exposes authenticated `/v1/session` and tenant-scoped
`/v1/projects` create/list/detail contracts. SQLite and PostgreSQL implement the
same stable project pagination port. A cursor is accepted only when it belongs
to the authenticated tenant, and missing versus cross-tenant project reads have
the same 404 contract. Project detail returns immutable working and accepted
revision pointers rather than browser-owned state.

Production cookie-session principals carry an in-memory CSRF token. Unsafe
methods reject missing or mismatched tokens before mutation; the web client
keeps the token only in module memory and sends it through `X-CSRF-Token`.
Development header and bearer authentication remain explicit non-cookie modes.
All `/v1` responses now add a deny-by-default API CSP, same-origin resource
policy, denied framing, no-referrer policy, and a restrictive permissions
policy without changing the safe request-ID, trace, quota, or no-store headers.

The complete Python gate discovers 319 tests: 282 pass and thirty-seven
infrastructure tests skip without configured services. Strict mypy covers 85
source files, Ruff format/lint pass, critical scheduler/job-store branch
coverage is 87%, wheel and source distributions build, and the dependency audit
reports no known vulnerabilities. A disposable PostgreSQL 17.12 service passed
all six project repository contracts, including pagination and tenant cursor
rejection, and was removed with its volume.

A fresh `npm ci` installs the exact lock, three component/contract tests pass,
the automated axe scan reports no enabled-rule violations, the production build
succeeds, and npm reports zero known vulnerabilities. Both the live Vite page
and FastAPI health endpoint returned HTTP 200. Interactive desktop/narrow-view
browser inspection could not run because this environment exposed no browser
control host, so no visual QA claim is made. Exact results and cleanup are in
`web-foundation-results.json`.

The direct web dependency purpose and license review is recorded in
`web-dependency-review.json`; the exact transitive graph remains checksummed by
`web/package-lock.json` and receives weekly Dependabot proposals.

## Second checkpoint: revision editors and atomic import

The browser now consumes authoritative document contracts for brief, blueprint,
lyrics, and generation-plan histories. Brief, blueprint, and lyrics edits are
structured forms normalized by the existing creative-domain validators before a
new immutable revision can commit. Generation plans are visible but read-only.
Lyrics expose per-line locks; a line that was locked in the working revision
cannot change or disappear, and an unlock must be saved before content editing.
Document IDs remain stable across revisions.

The service exposes tenant-scoped document state, historical revision reads,
optimistic revision creation, exact acceptance, and restore-as-new-revision.
Conflicts return the latest working pointer with a stable `revision_conflict`
contract. The browser preserves the submitted draft, loads the latest revision
beside it, and requires the user to choose either the latest content or an
explicit rebase of the preserved draft before retrying. History selection drives
a structured JSON diff, while accept and restore remain server mutations behind
the same authentication and CSRF boundary.

Project and document selection are encoded in the URL. Unsaved drafts use only
tab-scoped session storage, never credentials or durable authority, so refresh
can recover a draft with its original base revision. The project dashboard also
accepts raw portable archives. ZIP structure, manifest size and fields, finite
canonical JSON, identifiers, checksums, linear ancestry, and working/accepted
pointers are all validated before SQLite or PostgreSQL performs one transaction.
Corruption and identifier collisions leave no partial project root.

Backend checkpoint `46acc86` passed the complete Python gate: 328 tests were
discovered, 290 passed, and thirty-eight infrastructure tests skipped without
configured services. Strict mypy covers 86 source files, Ruff format/lint pass,
critical scheduler/job-store branch coverage remains 87%, builds pass, and the
dependency audit reports no known vulnerabilities. A disposable PostgreSQL
17 service passed all seven project repository contracts, including atomic
import rollback, and was removed.

A fresh locked web install passes nine component and contract tests, including
the automated axe scan, structured editors, lyric unlock behavior, history,
accept/restore, stale-draft comparison and explicit rebase, URL/session refresh
recovery, raw archive upload, and CSRF propagation. Type checking, production
build, and high-severity dependency audit pass with zero known vulnerabilities.
The Vite page and FastAPI health endpoint both returned HTTP 200. The available
browser-control host rejected the interactive preview, so desktop and narrow
visual QA remain unclaimed. Exact results and cleanup are recorded in
`revision-editor-results.json`.

## Third checkpoint: durable agent conversation and card replay

The project conversation is now a durable tenant-scoped service rather than a
browser transcript. SQLite and PostgreSQL share one framework-independent
repository contract for immutable user/assistant turns, ordered typed events,
and a single project conversation. User messages commit before planner work and
carry a client message ID: an exact retry replays the original turn, while reuse
with different content conflicts without executing again.

Each active response owns a bounded lease token. A stale worker cannot append or
finish after its lease expires, and the next tenant-scoped read records exactly
one recovery event before releasing the conversation. Concurrent new turns
conflict, cancellation is scoped to the exact active turn, and cross-tenant
conversation, turn, event, cursor, and cancellation access returns the same
not-found shape as missing state. Event payloads and user/assistant content are
bounded before persistence; service logs and metric labels still contain no
creative content or object identifiers.

The FastAPI boundary exposes project conversation state, idempotent message
submission, cursor replay, and exact-turn cancellation under the existing
authentication, CSRF, raw-body, rate-limit, trace, no-store, and security-header
contracts. Agent execution is injected through the existing bounded
`AgentHarness` shape. A deployment without an injected planner records a typed
`planner_unavailable` warning and safe text instead of inventing a mutation.
Chat records narrative and replay state only: revisions, approvals, jobs, and
artifacts remain their existing durable authorities.

PostgreSQL migration `0010_create_chat_replay_store.sql` is ordered,
checksummed, and rejects turn/event updates or deletion. Service backup/restore
coverage now seeds and verifies chat history and tenant isolation; that combined
PostgreSQL/S3 integration remains an infrastructure-gated test and did not run
in this local checkpoint because no S3-compatible endpoint was configured.

Conversation is now the browser's default project view, with Documents
preserved as an explicit peer view. The browser replays all historical events
from sequence zero after refresh, then requests only events after its latest
server cursor while a response is active. Cards cover user/assistant text, tool
proposals, revision diffs, approvals, results, warnings, errors, and recovery.
Approval cards explicitly state that chat text cannot grant approval, and diff
cards lead back to authoritative revision review. The composer is bounded,
CSRF-protected, keyboard-operable, cancellation-aware, and never stores
credentials.

The complete Python gate discovers 338 tests: 297 pass and forty-one expected
infrastructure tests skip without configured services. Strict mypy covers 90
source files, Ruff format/lint pass, critical scheduler/job-store branch
coverage remains 87%, package builds pass, and the dependency audit reports no
known vulnerability. A disposable PostgreSQL 17 service passed all 41
PostgreSQL repository/migration contracts, including three new chat parity,
fencing, idempotency, recovery, and isolation tests, then was removed with its
tmpfs data.

A fresh locked web install passes ten component/contract tests and the
production build. The chat test renders every card family, proves injection
markup stays text, verifies cursor continuation and CSRF propagation, and runs
the automated axe scan. npm reports zero known vulnerabilities. The Vite page
and FastAPI health endpoint returned HTTP 200. Interactive desktop/narrow-view
inspection remained unavailable because the browser-access host rejected the
session; no visual QA claim is made. Exact results and cleanup are recorded in
`durable-chat-results.json`.

## Fourth checkpoint: exact generation approval and durable execution UX

Generation can no longer enter the queue through the generic job endpoint.
`music.generate` is rejected there and is accepted only through a project-scoped
workflow that recompiles the currently accepted brief, blueprint, lyrics, and
generation-plan revisions on the server. Compatible backend choices come from
the existing capability registry with exact source revision, model IDs, license
IDs, operation, language, vocal mode, duration, settings, and take seeds.

The approval action now binds the SHA-256 of the complete compiled generation
request, not only the accepted revision checksum. Pending or rejected approval,
another tenant's approval, changed revisions, backend, model pin, prompt,
lyrics, setting, or seed cannot authorize submission. One approval ID maps to
one durable idempotency key, so browser retries return the original job instead
of duplicating GPU work. SQLite now has the same restart-safe, one-way approval
authority as PostgreSQL; both adapters expose exact lookup and latest-action
recovery for browser refresh.

The service adds project generation review, exact approval proposal/decision,
approval-bound submission, JSON job-event replay, and explicit retry contracts.
Retry is allowed only for failed, cancelled, or dead-lettered generation jobs,
requires the original exact approval to remain valid, and creates at most one
new durable job per source job. Queued and running cancellation keeps the
existing cooperative runner and fencing semantics. Generic legacy or malformed
music jobs cannot use the retry path to acquire authority.

Generate is now a peer browser workspace beside Conversation and Documents. It
shows accepted revision IDs and contract checksum; backend source, model and
license pins; operation, language, vocal mode, duration, and every take seed.
The explicit approve/reject controls are separate from chat. The queue shows
runner strategy/state, concurrency one, queue position, attempt count, durable
event progress, safe failure text, cancellation, and idempotent retry. Refresh
rebuilds approval, jobs, runner state, and progress from service records and
stable event cursors; browser session storage is not an execution authority.

The complete Python gate discovers 340 tests: 299 pass and forty-one expected
infrastructure tests skip without configured services. Strict mypy covers 91
source files, Ruff format/lint pass, critical scheduler/job-store branch
coverage remains 87%, distributions build, and the dependency audit reports no
known vulnerability. A disposable PostgreSQL 17 service passed all 39 real
adapter tests; together with the two migration-catalog tests, the PostgreSQL
contract is 41/41. The container and its data were removed.

A fresh `npm ci` plus strict type checking, eleven component/contract tests,
automated axe scans, production build, and high-severity audit pass with zero
known vulnerabilities. The generation test covers exact approval, CSRF,
submission, failed progress replay, and retry recovery. The Vite page and
FastAPI health endpoint returned HTTP 200. The browser-access host again rejected
the interactive preview, so desktop and narrow visual QA remain unclaimed. No
GPU/provider action or spending occurred. Exact results and cleanup are recorded
in `generation-workflow-results.json`.

## Fifth checkpoint: playable takes and production composition

Completed generation results now appear as a tenant-scoped durable take library.
The API derives typed take records only from the authenticated tenant's
successful `music.generate` jobs and verifies each manifest remains bound to the
requested project. The browser downloads audio through the authenticated
artifact endpoint into short-lived object URLs, so both development identity
headers and production cookies work without putting credentials in an `<audio>`
URL. A/B selectors, native playback controls, backend/revision/model/license,
audio format, environment, checksum, and full provenance manifest views survive
reload from server state.

The filesystem development artifact adapter now persists an atomic owner catalog
beside immutable batches. It rejects cross-tenant reads, missing catalog state,
changed metadata, changed bytes, and checksum/size/path mismatches after restart.
Production S3/PostgreSQL authority is unchanged.

`GPU_RUNNER=fake` adds one explicit `development_only` backend policy. It creates
deterministic synthetic mono WAVs on CPU, then uses the same generation decoder,
audio validation, atomic multi-take publication, job success fencing, manifest,
and authorized download path as a real runner. It is never part of default
backend routing and makes no music-quality, provider, or GPU claim.

`melqivra serve` now composes the existing provider-neutral OpenAI-compatible
planner automatically when the complete HTTPS base URL, API key, and model pin
are configured. The planner still receives only typed allowlisted project and
creative tools; owned replay/audit resources close on normal or failed
composition. Missing configuration preserves the explicit `planner_unavailable`
contract. Doctor reports only readiness and model, never the key.

Production identity now has a concrete injected opaque cookie-session adapter.
It ignores development identity headers, resolves tokens in constant time,
returns a CSRF-required principal, and publishes the correct cookie OpenAPI
scheme. Session issuance, rotation, secure flags, and the identity database stay
deployment-owned.

The complete local Python gate discovers 352 tests: 311 pass and forty-one
expected service/provider tests skip without configured infrastructure. Strict
mypy covers 95 source files, Ruff format/lint pass, critical scheduler/job-store
coverage is 87%, distributions build, and dependency audit finds no known
vulnerability. A fresh locked web install passes twelve component/contract tests,
including authorized audio, A/B selection, reload reconstruction, and axe;
typecheck, production build, and high-severity npm audit pass with zero known
vulnerabilities.

A disposable PostgreSQL 17 plus pinned non-root MinIO environment passes all
57 migration, job, project, approval, tool replay, chat, artifact, quota,
backup/restore, and multi-process recovery contracts at 82% combined adapter
coverage. The chat-inclusive fresh restore preserves immutable turns/events and
tenant isolation. That run found and fixed one real integration regression: the
S07 recovery reset now includes the S08 chat tables before truncating projects.
Both containers and the named MinIO volume were removed.

The local acceptance API and Vite preview both return HTTP 200. Checkpoint
`cfc9b70` adds a locked Playwright-core CLI contract using the installed Chrome
binary, and `322c655` strengthens it with an actual native audio-play assertion.
From a blank project, real Chrome 157 creates the project by keyboard, submits a
durable chat turn, observes three revision-backed diffs, accepts brief,
blueprint, and generation-plan revisions, approves the exact synthetic backend
request, follows durable progress to success, loads two authorized WAV blobs,
keeps distinct A/B selections, starts native playback, opens complete provenance,
and reconstructs the job and take library after reload.

The same CLI run covers 1440 x 1000 and 390 x 844 viewports. It records no
horizontal overflow, browser console error, or page exception. Axe executes in
the rendered browser at both sizes with 29 passing rules and zero WCAG 2 A/AA,
2.1 AA, or 2.2 AA violations. The first real-browser run exposed insufficient
muted-label contrast, a five-pixel narrow take-card overflow, and a missing
favicon; all three were fixed before the passing evidence. The fixture uses only
deterministic CPU audio, launches on free loopback ports, and removes its
temporary database, artifacts, processes, and state. Exact results are in
`final-studio-results.json`.

## Known limits

- Production session issuance is deployment-owned; the repository supplies the
  authenticated cookie/CSRF verifier but intentionally does not implement a
  password or identity database.
- Real backend capability limits remain unchanged. Unsupported operations must
  remain explicit. The closure run makes no new GPU, provider, or music-quality
  claim.
- The closure and tag are local until explicitly pushed; hosted CI results for
  the closure commit are therefore not claimed here.
