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

## Current blockers and limits

- No S08 implementation checkpoint has passed yet.
- Production identity issuance is deployment-owned; S08 must provide and test
  the injected session/CSRF boundary without implementing a password database.
- Real backend capability limits remain unchanged. Unsupported operations must
  remain explicit, and no new GPU or provider claim is authorized by this stage
  start.
