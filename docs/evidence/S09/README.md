# S09 evidence — non-destructive audio iteration

Status: `DONE`

Recorded from: 2026-11-14 (Asia/Saigon)

## Scope and checkpoints

S09 closes the focused-audio editing boundary without changing the accepted
generation, approval, job, artifact, or tenant authorities established in
earlier stages:

- `c9bdfcc` adds immutable, capability-aware repaint, extend,
  regenerate-section, and reference contracts. The smallest-operation planner
  maps section regeneration to repaint when supported and returns an explicit
  whole-song-generation requirement when local editing is unavailable.
- `9d71e86` binds the complete `music.iterate` request to exact approval and one
  durable idempotent job. The deterministic CPU runner edits only the selected
  sample range, publication verifies source SHA and unchanged out-of-range
  samples, and the derived take records parent/root lineage. WAV, FLAC, MP3,
  provenance manifest, and confidence-gated LRC/VTT exports are checksummed.
- `1158c41` adds the browser Iterate workspace: immutable source/reference take
  selection, waveform and section-range controls, exact route review,
  approval/submission, durable cancel/retry recovery, lineage, exports, and
  loudness-matched read-only A/B audition.
- `c6938dd` fixes the inactive timeline-label contrast defect found by real
  Chrome axe validation.
- `17ea046` adds the locked S09 real-Chrome CLI acceptance mode while preserving
  the existing S08 acceptance command.

The planner-facing tool is proposal-only. It can describe the smallest valid
repair but cannot approve or enqueue work. Every edit remains tenant-scoped,
exactly approved, durable, cancellable, retryable, and non-destructive.

## Acceptance proof

The final CLI run starts from a blank project and uses only the local
`fake_studio` CPU backend. Chrome creates the project, produces and accepts the
three source revisions, approves a two-take source generation, then opens
Iterate. It selects the chorus and requests `regenerate_section`; the capability
planner exposes and executes `repaint` as the smaller supported operation.

The run proves all of the following:

- the original source WAV remains byte-identical and retains SHA-256
  `3a6fe95af2f22cc9d3adf264c3bbedfb32d5143166cff49c2251596faff785b2`;
- the derived take has parent/root lineage depth one and records
  `regenerate_section → repaint`;
- A/B playback applies RMS-based attenuation only and creates no mutation;
- source and derived provenance manifests download successfully;
- derived WAV, FLAC, and MP3 downloads have recognized formats and response
  checksums equal independent SHA-256 calculations;
- exported manifests contain no repository or disposable runtime path;
- alignment confidence is `0`, below the `0.92` threshold, so LRC/VTT controls
  stay unavailable instead of publishing misleading timing;
- reload reconstructs the successful job, progress events, lineage, takes, and
  audio from authoritative server state;
- Chrome 157 passes the completed workflow at 1440 × 1000 and 390 × 844 with no
  horizontal overflow, console error, page exception, or axe violation.

Exact machine-readable results are in `non-destructive-iteration-results.json`.

## Quality and service gates

Environment: Windows x86_64, Python 3.13.9, uv 0.12.23, Node 24.13.1,
npm 11.13.0, Chrome 157.0.8103.51, Docker Engine 29.4.3, and the pinned local
FFmpeg 2026-08-23 build.

The complete locked gate passed:

- Ruff format and lint over `src`, `tests`, and `scripts`;
- strict mypy over 101 source files;
- 363 Python tests discovered: 322 passed and 41 expected infrastructure tests
  skipped without configured services;
- 87% critical scheduler/job-store branch coverage;
- wheel and source distribution build;
- Python dependency audit with no known vulnerability, excluding only the
  unpublished local `melqivra` package as expected;
- fresh `npm ci`, 13 component/contract/axe tests, strict typecheck, production
  build, and high-severity npm audit with zero known vulnerability;
- both S08 and S09 Chrome CLI modes after the fresh install.

A disposable PostgreSQL 17.12 and pinned non-root MinIO service passed 57/57
migration, job, project/revision, approval, tool replay/audit, chat, artifact,
quota, backup/restore, and multi-process recovery contracts at 82% combined
adapter branch coverage. The two S09-named containers, their dedicated MinIO
volume, browser state, preview processes, and temporary project data were
removed.

## Known limits

- `fake_studio` is deterministic synthetic CPU evidence. S09 makes no new real
  model, GPU, provider, or subjective music-quality claim.
- LRC/VTT export is implemented and tested at the domain/API layer, but the
  browser demo intentionally has no qualified alignment and therefore proves
  threshold enforcement by hiding those exports.
- Exact production repaint/extend/reference availability remains backend-pin
  dependent. Unsupported backends must continue to require separately reviewed
  whole-song generation; there is no silent fallback.
- The closure and annotated tag are local until the user explicitly requests a
  push, so hosted CI for the closure commit is not claimed.

Next canonical stage: `S10 — Evaluation and Vietnamese quality`.
