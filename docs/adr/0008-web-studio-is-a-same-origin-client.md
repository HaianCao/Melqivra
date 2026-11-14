# ADR-0008: The web studio is a same-origin typed client

- Status: Accepted
- Date: 2026-11-14
- Owners: maintainers
- Supersedes: none

## Context

S03 through S07 provide typed agent tools, immutable project revisions, exact
approvals, durable GPU jobs, replayable job events, tenant authorization, and
PostgreSQL/S3 service recovery. They do not yet provide a browser product. The
current HTTP surface exposes jobs, job events, runner state, artifacts, and
operations metrics, while project, revision, approval, generation, and agent
contracts remain internal Python services.

The browser must not become a second authority or receive planner, provider,
database, or object-storage credentials. S08 also needs reliable refresh and
network recovery, accessible interaction, and a build that can evolve without
coupling domain logic to a UI framework.

## Decision

The S08 studio is a React and TypeScript application built with Vite under
`web/`. It is deployed behind the same origin as the FastAPI `/v1` service. The
development server may proxy `/v1`, but production browser code uses relative
URLs and never connects directly to the planner, GPU provider, PostgreSQL, or
object storage.

FastAPI remains the browser-facing policy boundary. Every mutation maps to a
typed, tenant-scoped service operation and an immutable server revision or
durable job. Consequential actions use the existing exact approval authority.
Long-running chat and job progress use replayable server events with stable
cursors; transient client state is never the recovery authority.

The browser authentication contract is same-origin and deployment-injected.
Production deployments use a secure, HttpOnly session cookie resolved by an
injected authenticator and require CSRF protection for unsafe methods. The
existing `X-User-Id` adapter remains local-development-only. Browser code must
not persist bearer tokens, session credentials, or infrastructure secrets in
local storage, session storage, IndexedDB, URLs, logs, or rendered state.

The initial layout uses four stable product regions: project navigation,
conversation, revision/approval inspector, and take playback. Narrow viewports
may present those regions as tabs or sheets without removing functionality.
WCAG 2.2 AA is the target; keyboard order, visible focus, announcements,
contrast, reduced motion, and error recovery are release contracts rather than
polish tasks.

The TypeScript client has its own locked dependencies, type check, component and
contract tests, production build, and dependency audit. Python and web gates run
in protected CI. The reference deployment may build and serve the static client
separately, but a reverse proxy presents one origin and routes `/v1` only to the
API.

## Alternatives considered

- Server-rendered templates: reduce tooling but make the streaming, revision,
  comparison, and audio workspace harder to test and evolve.
- Browser calls directly to OpenAI-compatible or GPU providers: bypass policy,
  expose credentials, and break durable recovery.
- A separately hosted cross-origin single-page application: adds CORS, token
  storage, and CSRF complexity without a product requirement.
- Persist browser state as the source of truth: loses history and conflicts with
  the accepted project, approval, job, and audit authorities.

## Consequences

S08 adds a Node toolchain and a second locked quality gate. Missing project,
revision, approval, chat, generation, and take APIs must be designed before the
corresponding screens can be authoritative. Production session and CSRF
adapters remain explicit deployment work and cannot silently fall back to the
development identity header.

The UI can be replaced without changing domain state, and refresh recovery can
be tested against durable server cursors and immutable identifiers.

## Validation

S08 must prove typed client/API contract compatibility, tenant non-disclosure,
exact approval binding, refresh during chat and generation, SSE replay,
keyboard-only completion, focus restoration, automated accessibility checks,
narrow-view behavior, security headers, locked dependency audits, and a
browser-level idea-or-authorized-lyrics to playable-take flow.
