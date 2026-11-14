# Melqivra

[![CI](https://github.com/HaianCao/Melqivra/actions/workflows/ci.yml/badge.svg)](https://github.com/HaianCao/Melqivra/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)

Melqivra is an open-source, chat-controlled music studio for developing a song
from an idea or partial lyrics into structured revisions, approved generation
plans, multiple audio takes, focused edits, and provenance-rich exports.

The project is being built in evidence-gated stages. The current implementation
includes immutable song-project revisions, a safe provider-neutral agent tool
boundary, a CPU-only creative workflow, scoped real T4 audio adapters, and a
durable PostgreSQL/S3 multi-user service. The S08 browser studio now includes
an authenticated project dashboard, atomic archive import, revision-backed
brief/blueprint/lyrics editors, locks, history/diff review, accept/restore, and
refresh-safe draft recovery. It now also includes durable project chat with
idempotent user turns, replayable event cursors, interruption recovery, and
typed text/tool/diff/approval/result/warning/error cards. Exact generation
review, approval-bound submission, durable queue progress, cancellation, and
retry are now available. Authorized take playback, A/B comparison, full
provenance manifests, production cookie-session composition, and optional
OpenAI-compatible planner composition are also implemented. The deterministic
Chrome CLI acceptance covers desktop and narrow layouts, keyboard navigation,
chat-to-audio, exact approval, authenticated playback, accessibility, and reload
recovery without GPU or provider activity. S09 adds capability-aware focused
repaint, extend, section-regeneration, and reference review; immutable derived
take lineage; waveform/section selection; loudness-matched audition; and
checksummed WAV, FLAC, MP3, manifest, and confidence-gated timed-lyrics export.

Repository: <https://github.com/HaianCao/Melqivra>

Project policies: [contributing](CONTRIBUTING.md),
[security](SECURITY.md), [support](SUPPORT.md),
[code of conduct](CODE_OF_CONDUCT.md), and
[architecture decisions](docs/adr/README.md).

Development references: [support matrix](docs/development/support-matrix.md),
[dependency policy](docs/development/dependency-policy.md), and
[release policy](docs/development/release-policy.md). Model and weight candidates
are tracked separately in [MODEL_LICENSES.md](MODEL_LICENSES.md); the repository
license does not grant redistribution rights for those assets.

## Available today

- Durable SQLite FIFO queue.
- Per-user idempotency keys.
- Fencing tokens that reject stale worker commits.
- Exactly one concurrent GPU job.
- On-demand runner provisioning.
- Five-minute idle grace period, configured by
  GPU_IDLE_TIMEOUT_SECONDS with a default of 300.
- Session reuse when another job arrives during the grace period.
- Strategy-selected Modal or Colab runner using argument arrays without shell
  interpolation.
- Fake runner for development and CI without a GPU.
- FastAPI endpoints for submit, inspect, cancel, and runner status.
- One self-contained allowlisted health/transport worker shared by Modal and
  Colab.
- Immutable, checksummed project revisions and portable project archives.
- OpenAI-compatible planner client with allowlisted authenticated domain tools.
- Structured briefs and duration-balanced blueprints.
- Lock-safe lyrics generation, continuation, restructuring, critique, and
  constrained rewriting.
- Vietnamese syllable, tone, rhyme, Unicode, and mixed-language warnings.
- Identity/copyright safeguards and explicit lyrics-rights declarations.
- Capability-aware 2–4 take planning and human-readable contract review.
- PostgreSQL-authorized multi-process jobs, projects, approvals, audit, SSE,
  artifact publication, quotas, and disaster recovery.
- Tenant-scoped browser session and project dashboard contracts.
- Accessible responsive web studio with structured brief, blueprint, and lyrics
  editors; read-only generation plans; immutable history/diff review; exact
  accept/restore actions; lyric locks; optimistic conflict recovery; and
  tab-scoped unsaved-draft recovery.
- SQLite/PostgreSQL durable project conversations with fenced active turns,
  stable replay cursors, exact message idempotency, cross-tenant non-disclosure,
  cancellation, and recovery cards. Chat content never becomes project or
  approval authority.
- Project-scoped generation review that recompiles accepted revisions, exposes
  exact backend/model/license/seed pins, requires approval of the complete
  request checksum, and restores durable queue/progress/cancel/retry state after
  refresh. The generic job endpoint rejects `music.generate`.
- Tenant-authorized playable take lists with authenticated blob playback, A/B
  selection, backend/model/license/environment summaries, complete manifests,
  and checksum display. The filesystem development adapter persists an
  owner-scoped artifact catalog across restart.
- Non-destructive take iteration with exact approval-bound durable jobs,
  source-byte preservation checks, explicit smallest-operation negotiation,
  parent/root lineage, waveform and section-range controls, cancel/retry
  recovery, and read-only RMS-matched A/B playback. Unsupported local edits
  require a separately reviewed whole-song generation instead of silently
  falling back.
- Checksummed WAV, FLAC, MP3, and provenance-manifest export. LRC/VTT are
  offered only when alignment confidence meets the declared threshold.
- A clearly labeled `fake_studio` backend is proposed only when
  `GPU_RUNNER=fake`; it publishes deterministic CPU-generated WAV files through
  the same durable result and artifact path without making a model-quality or
  provider claim.

S05 has now produced two validated 20-second HeartMuLa vocal takes through the
durable Modal T4 path and persisted them with immutable manifests. HeartMuLa is
a scoped candidate for its declared `zh`, `en`, `ja`, `ko`, and `es` vocal
capabilities; it is not a universal default, does not claim Vietnamese or
instrumental support, and has a narrow measured T4 memory margin. The pinned
ACE-Step path remains research-only for its verified 30-second instrumental
contract. See [the S05 evidence](docs/evidence/S05/README.md).

Run the S04 CPU-only creative-contract demonstration:

~~~shell
uv run --frozen python scripts/s04_creative_demo.py
~~~

It uses synthetic Vietnamese fixtures, makes no provider request, and starts no
GPU runner. See [the S04 evidence](docs/evidence/S04/README.md).

## Product direction

Melqivra is designed around a few durable rules:

- Chat is the primary control surface, but typed domain tools are the authority.
- Briefs, lyrics, blueprints, settings, and takes are immutable revisions.
- Expensive GPU work requires an explicit durable job and approval boundary.
- Unsupported model capabilities fail explicitly instead of silently falling
  back to a different operation or model.
- Artifacts carry revision, model, configuration, seed, license, lineage, and
  checksum provenance.
- Voice identity features remain disabled until consent, revocation, deletion,
  leakage evaluation, and abuse controls are implemented.

## Requirements

- Python 3.11 or newer.
- uv is recommended.
- For default Modal mode: the official Modal CLI, an authenticated account, and
  a valid workspace. Run the API in the same Linux/WSL environment that owns the
  Modal profile.
- For Colab mode: Google Colab CLI running on Linux or macOS. On Windows, use
  WSL2 or a Linux container because upstream does not currently support native
  Windows.
- A Colab plan/account entitled to provision T4 runtimes.

## Local development

~~~shell
uv sync --extra dev
uv run melqivra doctor
uv run melqivra serve --host 127.0.0.1 --port 8000
~~~

In another terminal, start the S08 browser shell. Its development client sends
only the explicit local identity `usr_local`; production builds expect the
deployment-injected same-origin session described by ADR-0008.

~~~shell
cd web
npm ci
npm run dev
~~~

Open <http://127.0.0.1:5173>. Vite proxies relative `/v1` calls to the local
FastAPI service. The browser never receives planner, provider, database, or
object-storage credentials. Project, conversation/document view, and document
selection are encoded in the URL for refresh recovery. Conversation events are
replayed from durable server cursors; browser text cannot accept a revision or
authorize work. Unsaved editor content is kept only in tab-scoped session
storage and is never treated as authoritative; a stale save preserves the draft
and requires explicit comparison with the latest server revision. Portable
project archives are uploaded as raw bounded request bodies and are fully
validated before one atomic repository transaction.

The application factory accepts a bounded `ChatExecutor` backed by the existing
allowlisted agent harness. `melqivra serve` builds that executor automatically
when `PLANNER_BASE_URL`, `PLANNER_API_KEY`, and `PLANNER_MODEL` are all set. The
endpoint must use HTTPS; timeout and retry bounds are configured with
`PLANNER_TIMEOUT_SECONDS` and `PLANNER_MAX_ATTEMPTS`. The key stays server-side,
is omitted from settings representations and doctor output, and never reaches
the browser. If planner configuration is absent, the service still
persists/replays the message and emits an explicit `planner_unavailable` warning
instead of inventing a response or mutating project state.

The earlier `agent-music` command remains available as a compatibility alias
during the pre-release period.

Modal T4 is the application default. Set `GPU_RUNNER=fake` for credential-free
CPU-only development and CI. Provider selection is explicit and never falls
back automatically:

| `GPU_RUNNER` | Strategy | Lifecycle |
|---|---|---|
| `modal` | Modal | CPU transport checks; T4 only for GPU jobs; scales to zero |
| `colab` | Named Colab T4 session | Starts on demand; scheduler stops after idle grace |
| `fake` | Deterministic CPU fake | Development and CI only |
| `local` | Local CUDA placeholder | Fails until the S11 implementation exists |

SQLite remains the safe development job store. The PostgreSQL adapter is
opt-in and never falls back to SQLite:

~~~shell
uv sync --locked --extra postgres
~~~

~~~dotenv
JOB_STORE=postgres
POSTGRES_DSN=postgresql://user:password@database:5432/melqivra
GPU_JOB_MAX_ATTEMPTS=3
~~~

`melqivra doctor` checks the PostgreSQL connection and applies only tracked,
checksummed migrations. Each accepted job snapshots the configured positive
attempt limit; an expired final attempt becomes `dead_lettered` instead of being
retried forever. The same migration set now includes tenant-owned projects,
immutable checksummed revisions, and optimistic working/accepted pointers behind
the provider-neutral `ProjectRepository` port. It also includes exact one-way
approvals plus restart-safe tool-call replay and append-only, content-minimal
audit records. Durable job events use per-job sequences and can be replayed after
an API restart. Migration `0010_create_chat_replay_store.sql` adds immutable
chat turns/events and fenced active-turn state; PostgreSQL backup/restore covers
that history with the rest of the service database. PostgreSQL is also the
global request-rate authority across API processes; development mode uses a
bounded in-memory adapter with the same contract.

The local quickstart keeps the scheduler embedded in the API. A service
deployment separates the process roles while retaining PostgreSQL as the single
durable queue and capacity authority:

~~~dotenv
API_EMBEDDED_WORKER=false
~~~

~~~shell
uv run melqivra serve
uv run melqivra worker
~~~

Multiple worker processes are safe, but the database capacity row still permits
exactly one active GPU attempt in the reference deployment.

Production artifact publication is available through the optional locked
object-storage dependency set:

~~~shell
uv sync --locked --extra postgres --extra object-storage
~~~

~~~dotenv
JOB_STORE=postgres
ARTIFACT_STORAGE=s3
S3_ENDPOINT_URL=https://s3-compatible.example
S3_BUCKET=melqivra-artifacts
S3_REGION=us-east-1
S3_ADDRESSING_STYLE=auto
~~~

PostgreSQL reserves tenant/project ownership, lineage, checksum, and publication
state before any upload. S3/MinIO stores immutable bytes only. A batch remains
invisible until every object has been downloaded back and checksum-verified;
exact retries are idempotent and changed retries conflict. `melqivra doctor`
checks both authorities without printing the DSN, endpoint credentials, or
object keys. Credentials use the standard AWS provider chain and must not be
placed in committed files.

Artifact cleanup is an explicit operational pass, not an import-time side
effect. It recovers complete interrupted publications, removes incomplete stale
batches, resumes crash-interrupted deletions, applies optional published-byte
retention, and deletes only untracked objects older than the configured orphan
grace period:

~~~dotenv
ARTIFACT_PENDING_TIMEOUT_SECONDS=3600
ARTIFACT_CORRUPT_RETENTION_SECONDS=86400
ARTIFACT_ORPHAN_GRACE_SECONDS=86400
# Empty disables automatic retention of healthy published artifacts.
ARTIFACT_PUBLISHED_RETENTION_SECONDS=
ARTIFACT_RECONCILE_BATCH_LIMIT=100
ARTIFACT_RECONCILE_OBJECT_PAGE_SIZE=100
~~~

~~~shell
uv run melqivra reconcile-artifacts
~~~

The command prints content-free counters. If `next_orphan_cursor` is non-null,
run another bounded page with `--orphan-cursor '<cursor>'`. Deletion first commits
a PostgreSQL `deleting` tombstone, removes every immutable object idempotently,
and only then commits `deleted`; a crash at any point is safe to retry.

Create a checksummed PostgreSQL/S3 disaster-recovery archive and restore it only
into fresh targets:

~~~shell
uv run melqivra backup-service --output /secure/backups/melqivra-YYYYMMDD
uv run melqivra restore-service --input /secure/backups/melqivra-YYYYMMDD
~~~

The archive is confidential and must be encrypted outside the application. The
restore verifies all checksums, uploads immutable bytes before metadata, refuses
non-empty targets, and supports an exact retry after interruption. See
[`docs/development/service-backup-and-restore.md`](docs/development/service-backup-and-restore.md)
for the archive contract, bounds, Docker client mode, recovery procedure, and
post-restore checks. The S07 multi-process proof is executable through
`scripts/s07_service_recovery_demo.py`; it requires explicit disposable
PostgreSQL/S3 test endpoints and is also run by the protected service-contract
CI job.

Submit a job:

~~~shell
curl -X POST http://127.0.0.1:8000/v1/gpu/jobs \
  -H "Content-Type: application/json" \
  -H "X-User-Id: demo-user" \
  -d '{"kind":"harness.echo","payload":{"message":"hello"}}'
~~~

Inspect runner state:

~~~shell
curl http://127.0.0.1:8000/v1/gpu/runner \
  -H "X-User-Id: demo-user"
~~~

## Modal T4 mode (default)

Install and authenticate the official CLI in Linux/WSL:

~~~shell
uv tool install modal==1.6.3
modal setup
modal token info
~~~

Copy `.env.example` to `.env`. The default selection is:

~~~dotenv
GPU_RUNNER=modal
MODAL_CLI_VERSION=1.6.3
MODAL_APP_NAME=melqivra-gpu-runner
TRANSFER_ROOT=data/transfers
~~~

Run `uv run melqivra doctor` from the same environment that owns the Modal
profile. The scheduler submits only file-backed requests. Health, echo, and
unsupported-kind validation run without a GPU; `music.generate` is fixed to a
T4 with one container. Every function scales to zero after each job. Use
`harness.healthcheck` for the real transport smoke test. Private payload content
is not placed in CLI arguments or provider log events. The Modal app and shared
worker are installed package assets, so the default also works from a built
wheel rather than requiring a repository checkout.

A real `music.generate` backend that stores output in a Modal Volume must also
set `MODAL_ARTIFACT_VOLUME` and its safe relative `MODAL_ARTIFACT_PREFIX`.
Declared output files are downloaded into a job-scoped transfer directory,
independently revalidated, and atomically imported before the durable job can be
marked successful. Backend routing is capability-based: the agent may recommend
compatible exact revisions, but the client approves the chosen backend and
contract, and no provider/model/precision/operation fallback occurs. The default
general-purpose app still fails explicitly until an accepted plugin and its
model volume are configured.

Switch to Colab by changing one setting:

~~~dotenv
GPU_RUNNER=colab
~~~

## Colab T4 mode

Install and authenticate the official CLI in Linux/WSL:

~~~shell
uv tool install google-colab-cli==0.8.0
colab version
colab new -s smoke --gpu T4
colab stop -s smoke
~~~

Copy .env.example to .env, then set:

~~~dotenv
GPU_RUNNER=colab
GPU_MAX_CONCURRENCY=1
GPU_IDLE_TIMEOUT_SECONDS=300
COLAB_CLI_VERSION=0.8.0
COLAB_SESSION_NAME=melqivra-t4
COLAB_GPU=T4
COLAB_AUTH_PROVIDER=oauth2
~~~

Run the API from the same Linux/WSL environment that owns the Colab
credentials. A real transport smoke job uses kind harness.healthcheck.

The scheduler performs:

1. colab status for the named session.
2. colab new --gpu T4 only if no session exists.
3. Optional Drive mount.
4. Upload the job request.
5. Execute the packaged `agent_music/remote/worker.py` allowlisted worker.
6. Download and validate the JSON result.
7. Keep the session warm while the queue is active.
8. Call colab stop after 300 seconds with no queued or running job.

## API

| Method | Path | Purpose |
|---|---|---|
| POST | /v1/gpu/jobs | Enqueue an allowed non-generation job |
| GET | /v1/gpu/jobs | List own jobs with cursor pagination |
| GET | /v1/gpu/jobs/{id} | Inspect own job |
| GET | /v1/gpu/jobs/{id}/events | Stream durable progress with SSE replay |
| GET | /v1/gpu/jobs/{id}/events/replay | Replay a bounded JSON event page |
| DELETE | /v1/gpu/jobs/{id} | Request cancellation |
| POST | /v1/gpu/jobs/{id}/retry | Retry an approval-bound terminal generation job |
| GET | /v1/projects/{id}/chat | Open durable project conversation state |
| POST | /v1/projects/{id}/chat/messages | Submit one idempotent bounded message |
| GET | /v1/projects/{id}/chat/events | Replay typed cards after a stable cursor |
| DELETE | /v1/projects/{id}/chat/turns/{turn_id} | Request response cancellation |
| GET | /v1/projects/{id}/generation | Review exact compatible generation requests |
| POST | /v1/projects/{id}/generation/approvals | Propose approval for one exact request |
| POST | /v1/projects/{id}/generation/approvals/{approval_id}/decision | Approve or reject the exact request |
| POST | /v1/projects/{id}/generation/jobs | Submit the approved request idempotently |
| GET | /v1/projects/{id}/takes | List playable completed takes and manifests |
| GET | /v1/artifacts/{id} | Download one authorized, checksum-verified artifact |
| GET | /v1/gpu/runner | Runner/session/idle deadline |
| GET | /v1/operations/metrics | Authenticated, content-free process metrics |
| GET | /healthz | Process health |

Every GPU endpoint requires an authenticated principal. `API_AUTH_MODE` defaults
to `development`, where `X-User-Id` is an explicit local-only identity adapter.
Production deployments set `API_AUTH_MODE=injected` and pass an `Authenticator`
to the application factory. `StaticCookieSessionAuthenticator` is the concrete
same-origin browser adapter for deployment-issued opaque HttpOnly sessions and
requires the exact session CSRF token on unsafe methods; session issuance and
secure cookie flags remain deployment-owned. The included static bearer adapter
remains suitable for bounded non-browser deployments and tests without coupling
domain logic to an identity SDK.
The service returns stable error codes, propagates or creates `X-Request-ID`,
propagates strict W3C trace correlation, rejects oversized raw bodies before JSON
parsing, limits request rate, payload size, and active jobs per tenant, and never
exposes lease owners or fencing tokens. Successful authenticated responses include
standard `RateLimit-*` headers; rejected requests also include `Retry-After`.
Cursor values are tenant-scoped and cannot be reused to enumerate another user's
jobs. Logs and metrics use fixed route classes rather than raw object IDs. See
[`docs/development/service-quotas-and-observability.md`](docs/development/service-quotas-and-observability.md)
for operational semantics and configuration bounds.

Job streams use standard server-sent events. Each durable event has a monotonic
per-job `id`; reconnect with `Last-Event-ID` to receive only later events. A
missing or cross-tenant job remains indistinguishable, and a cursor beyond the
authoritative stream is rejected instead of silently skipping data:

~~~shell
curl -N http://127.0.0.1:8000/v1/gpu/jobs/JOB_ID/events \
  -H "X-User-Id: demo-user" \
  -H "Last-Event-ID: 12"
~~~

## Docker

~~~shell
docker compose up --build
~~~

The default container deliberately uses the fake runner so the credential-free
quickstart remains reproducible. Set `COMPOSE_GPU_RUNNER` only in a container
image that also contains the selected provider CLI and isolated credentials.

## Verification

The standard-library test suite does not require installed project
dependencies:

~~~shell
python -m unittest discover -s tests -v
~~~

The complete local quality gate is:

~~~shell
uv sync --locked --extra dev
uv run --frozen ruff format --check src tests scripts
uv run --frozen ruff check src tests scripts
uv run --frozen mypy
uv run --frozen coverage run -m unittest discover -s tests -v
uv run --frozen coverage report
uv build
uv run --frozen pip-audit
cd web
npm ci
npm run check
npm run test:e2e:s08
npm run test:e2e:s09
npm audit --audit-level=high
~~~

The S08 and S09 end-to-end commands use an installed Chrome/Chromium binary and
the repository's locked Python environment. Set `S08_CHROME_PATH` only when the
browser is installed outside the standard Windows, macOS, or Linux locations.
They launch disposable local API/Vite processes, exercise deterministic CPU
audio through the real durable result path, and remove temporary state. The S09
mode additionally proves source immutability, chorus-to-repaint planning,
derived lineage, loudness matching, browser exports, reload recovery, and
desktop/narrow accessibility.

Install the repository-managed hooks with `uv run pre-commit install
--install-hooks --hook-type pre-commit --hook-type pre-push`. CI runs the same
core gates on Python 3.11 and 3.13 on both Linux and Windows. GitHub Actions are
pinned to immutable commit SHAs.

Tests cover the durable GPU harness plus immutable project history, safe agent
tools, approvals, creative planning, lock invariance, contract pinning, and
Vietnamese lyrics validation.

## License

Source code is licensed under Apache-2.0. Model weights retain their own licenses
and are not bundled in this repository.

