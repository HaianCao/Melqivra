# S08 evidence — agentic web studio

Status: `IN_PROGRESS`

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

## Current blockers and limits

- Browser chat, revision editors, approvals, generation progress, and playable
  take comparison are not implemented yet; the composer is visibly disabled.
- Production identity issuance is deployment-owned; S08 must provide and test
  a concrete injected session adapter without implementing a password database.
- Real backend capability limits remain unchanged. Unsupported operations must
  remain explicit, and no new GPU or provider claim is authorized by this stage
  start.
