# S10 evidence — evaluation and Vietnamese quality

Status: `IN_PROGRESS`

Recorded from: 2026-11-14 (Asia/Saigon)

## Entry audit

S05 supplies immutable generation manifests and real but narrowly scoped T4
audio evidence. S09 supplies source-preserving focused edits, derived lineage,
audition, and export. Both dependencies are closed. The repository also has 20
project-authored Vietnamese S01 briefs and deterministic CPU audio, but it does
not yet have the S10 evaluation authority or enough evidence for a comparative
Vietnamese-quality claim.

The entry audit found these missing boundaries:

- no immutable 200+ case Vietnamese benchmark version or coverage contract;
- no preregistered experiment/candidate registry;
- no shared technical audio/alignment metric record;
- no native-speaker rubric, blind assignment, rating, agreement, or confidence
  contract;
- no Vietnamese Prosody Critic or evidence-bound candidate ranker;
- no controlled comparison of no repair, focused repair, and regenerate-all;
- no privacy-controlled fixed-cardinality product telemetry;
- no reproducible registered benchmark report or S13 quality threshold.

ADR-0009 requires immutable checksummed evidence, minimal reviewer attributes,
order-balanced blinding, opt-in content-free telemetry, and strict separation of
synthetic software-test ratings from native-speaker claims.

## Planned checkpoints

1. Add the versioned benchmark, immutable evaluation domain, preregistration,
   technical metrics, statistics, prosody critic, ranker, and CPU-only report
   tooling.
2. Add durable tenant-scoped experiment/rating persistence plus API contracts,
   blind assignment and consent enforcement, and privacy-controlled telemetry.
3. Add the browser Evaluation workspace for blind pairwise review, rubric
   completion, progress, aggregate results, and failure tracing.
4. Run a frozen synthetic acceptance study to prove reproducibility and clearly
   record that it cannot support a native-speaker quality claim.
5. Run the authorized native-speaker study, publish population/confidence and
   repair-loop results, set S13 thresholds, then close S10.

## Current external evidence requirement

Engineering can proceed locally without a GPU or provider. Final S10 closure
still requires consented ratings from multiple native Vietnamese speakers and,
if new model outputs are desired, separately authorized provider/GPU budget.
No synthetic fixture, maintainer rating, or LLM judgment will be presented as
that missing human evidence.

## Implemented engineering checkpoints

Checkpoint `752bc88` freezes benchmark version `1.0.0`: 216 provenance-reviewed
Vietnamese briefs across four regions, six registers, nine genres, three frozen
subsets, and explicit code-switch coverage. Its canonical SHA-256 is
`473b1294f14ad56b2d97a8c8b0eccacc9a25db5114b18b045cd90801345fdfde`.
The same checkpoint defines technical audio/alignment metrics, the deterministic
Vietnamese Prosody Critic, blind-order balancing, Wilson intervals, inter-rater
agreement, candidate ranking, and repair-loop comparison contracts.

Checkpoint `ef48b04` adds the complete immutable evaluation authority:

- SQLite and PostgreSQL experiments, candidates, blind assignments, ratings,
  technical/prosody/repair metrics, and reproducible reports;
- exact replay, mutation/delete triggers, tenant non-disclosure, restart parity,
  and migration `0011_create_evaluation_evidence.sql`;
- server-side take authorization and blind audio resolution without candidate,
  arm, backend, or storage-path disclosure;
- the five-dimension Vietnamese rubric, consent/source/region enforcement,
  failure aggregation, and report reproduction over the frozen statistics and
  repair-comparison contracts;
- opt-in fixed-cardinality numeric/boolean telemetry, disabled by default and
  rejected when it contains content or identifiers;
- `melqivra evaluation` benchmark, preregistration, candidate, assignment,
  rating, metric, report, and listing commands;
- disaster backup/restore coverage for evaluation evidence.

Checkpoint `895321a` adds the browser Evaluation workspace. Blind review is the
default surface and never renders candidate identity. A separate study-setup
mode preregisters comparisons, binds existing authorized takes, creates
order-balanced assignments, publishes reports, and shows the synthetic/native
claim boundary. The UI collects explicit consent, evidence source, optional
region category, overall preference, and all five rubric dimensions.

Checkpoint `fc931af` adds two local-only acceptance gates:

- `scripts/s10_synthetic_acceptance.py` exercises the installed CLI in separate
  processes over a disposable SQLite authority, three preregistered arms, six
  metrics, a blind synthetic rating, a reproducible repair comparison, and
  content-free telemetry;
- `npm run test:e2e:s10` drives real Chrome through project creation, accepted
  revisions, exact generation approval, two deterministic CPU takes,
  preregistration, candidate registration, blind playback, rating, reporting,
  and reload recovery at desktop and 390px widths.

## Verified engineering baseline

- Python: 383 tests discovered; 338 passed and 45 expected infrastructure tests
  skipped. Ruff and strict mypy pass on 115 source files. Critical
  scheduler/job-store branch coverage remains 87%. Wheel/sdist build and
  dependency audit pass with no known vulnerability.
- PostgreSQL: 41/41 migration, evaluation, job, project, policy, chat, and
  artifact contracts pass against disposable PostgreSQL 17. The evaluation
  adapter reaches 79% branch coverage. Opt-in PostgreSQL evaluation telemetry
  survives restart without identifiers. A fresh PostgreSQL/S3 restore preserves
  evaluation experiments, synthetic rating boundaries, metrics, reports, and
  tenant isolation.
- Web: fresh `npm ci`, strict typecheck, 14 component/contract tests including
  axe, production build, and high-severity audit pass with zero vulnerabilities.
- Chrome CLI: Chrome 157 passes 29 axe rules at desktop and narrow widths with
  zero violations, browser errors, or horizontal overflow. Blind audio,
  synthetic exclusion, report state, and reload recovery pass.
- No provider, GPU, or paid activity occurred. Acceptance audio is the existing
  deterministic `fake_studio` CPU fixture and makes no music-quality claim.

Canonical machine-readable evidence:

- `evaluation-engineering-results.json`
- `synthetic-acceptance-results.json`
- `browser-acceptance-results.json`

## Remaining S10 closure gate

Engineering work is complete, but S10 remains `IN_PROGRESS`. Closure requires a
consented study with multiple native Vietnamese speakers across the
preregistered population, followed by a report that states population, sample
size, agreement, effect intervals, failure modes, and the thresholds inherited
by S13. The current synthetic report deliberately records zero eligible native
ratings and `claim_eligible=false`.

## Post-baseline planner and chat-shell maintenance

A local configured OpenAI-compatible planner exposed a real transport
compatibility defect after the engineering baseline: the selected NVIDIA route
advertised function calling but rejected dotted domain names such as
`project.read`. The planner client now maps domain tool names to provider-safe
ASCII names only at the HTTP boundary and reverses the mapping before allowlist,
authorization, replay, and audit processing. Internal tool authority and audit
names remain unchanged. A regression covers schemas, prior assistant tool calls,
tool-result messages, and decoded calls.

Three bounded content-free compatibility probes were sent through the configured
planner endpoint while diagnosing this defect: a minimal safe-name probe passed,
the complete pre-fix Melqivra schema reproduced HTTP 400 with the invalid-name
reason, and the complete post-fix schema returned HTTP 200 with no tool call. No
creative project data, credential, GPU job, or music-generation request was sent.

The Conversation view now uses a viewport-bound application shell. Its composer
remains visible while only the durable chat history scrolls; project navigation
and authority panels do not force document scrolling. Real Chrome measurements
passed at 1440 x 1000 and 390 x 844: document and body scroll heights exactly
matched the viewport, the chat pane reported `overflow: auto`, and the composer
remained inside the viewport at both sizes.

The complete maintenance gate discovers 384 tests: 339 pass and 45 expected
infrastructure tests skip. Ruff and strict mypy pass on 115 source files,
critical scheduler/job-store coverage remains 87%, wheel/sdist and dependency
audits pass, and the web gate passes 14 component/contract tests plus typecheck
and production build with zero high-severity npm vulnerabilities.

## Configured-planner creative workflow repair

A real configured-planner Vietnamese planning request exposed several equivalent
but provider-dependent argument shapes: integer-form tempo strings, an `original`
rights alias for newly generated lyrics, missing structural document IDs,
single-line lyric candidates, singleton capability strings, and a reserved
`locked_sections` key nested under candidates. The planner also omitted document
IDs while copying validated proposals into revision-edit calls. Before this
checkpoint, those malformed edits could become working revisions and dependent
tools repeatedly returned the generic `Tool arguments are invalid` warning.

The repair keeps the LLM non-authoritative:

- validation detail is bounded and returned privately to the planner while the
  browser and audit stream retain the content-free generic error;
- brief, blueprint, and lyrics edits are canonicalized at the tool boundary,
  with only a missing structural document ID repaired before immutable commit;
- dependent creative tools prefer tenant-authorized working revisions, and plan
  compilation loads the exact revision IDs rather than trusting echoed objects;
- provider-equivalent singleton strings are normalized only at typed fields,
  reserved candidate metadata is ignored, and unknown section IDs still fail;
- stale edit parents become correctable tool feedback, while read results with a
  null revision are no longer mislabeled as diffs;
- the configured service harness allows 16 planner turns, 24 tool calls, and 240
  seconds, below the durable 300-second chat lease.

The final disposable configured-planner run completed project read, brief
proposal/edit, blueprint proposal/edit, lyrics proposal/edit, exact plan
compile/edit, and final text. One malformed lyric-candidate attempt was corrected
from private validator feedback. No audio generation, GPU runner, artifact, or
provider control-plane operation occurred. All disposable databases and preview
state were removed.

The complete repair gate discovers 391 tests: 346 pass and 45 expected
infrastructure tests skip. Ruff and strict mypy pass on 115 source files,
critical scheduler/job-store coverage remains 87%, wheel/sdist and dependency
audits pass, and the unchanged web gate passes 14 component/contract tests plus
typecheck and production build.

Machine-readable evidence: `planner-workflow-results.json`.

## Web studio conversation and project-lifecycle repair

The Conversation workspace now renders safe CommonMark responses, including
headings, strong/emphasized text, lists, links, inline code, fenced code, and
block quotes. Raw HTML is disabled. Long URLs, identifiers, code, and JSON wrap
inside their cards; the chat pane explicitly hides horizontal overflow and is
the only scrolling conversation surface. The redundant authority inspector was
removed, leaving project navigation and the full-width conversation at desktop
sizes. The viewport shell now uses the root percentage height so browser resize
and 390 px layouts remain pinned without document scrolling.

Every active project now has accessible inline rename and delete controls.
Rename preserves the project ID and all revision history. Delete is an
authorized soft tombstone: it removes the project from active tenant reads while
preserving immutable revisions and audit/evaluation evidence. It is refused
while an agent turn or project generation/edit job remains active. SQLite schema
version 3 and PostgreSQL migration `0012_add_project_lifecycle.sql` implement the
same contract without cross-tenant existence disclosure.

The complete gate discovers 395 tests: 349 pass and 46 expected infrastructure
tests skip. Ruff and strict mypy pass on 115 source files; critical
scheduler/job-store coverage remains 87%; wheel/sdist and dependency audits
pass. PostgreSQL 17 passes 46/46 migration and adapter contracts. The web gate
passes 15 component/accessibility tests, strict typecheck, production build, and
the high-severity audit with zero vulnerabilities. Chrome 157 passes the full
S10 acceptance flow at 1440 x 1000 and 390 x 844 with 29 axe rules, zero
violations, zero browser errors, no horizontal overflow, safe Markdown, project
rename/delete, and pinned chat scrolling. No GPU, provider, or paid activity
occurred.

Updated machine-readable evidence: `browser-acceptance-results.json`.

## Focused conversation layout

The Conversation workspace now treats chat as the primary surface. At wide
viewports the project workspace remains on the left, the Take Library moves from
the bottom edge to a right-side drawer, and both panels collapse to compact
rails. Collapsing both panels measurably increases the conversation width while
the chat history remains the only scrolling conversation surface. At 390 px the
panels start collapsed and expand one at a time so the viewport remains pinned.

Rename and delete no longer occupy permanent space beside every project. Each
project card exposes one accessible three-dot action trigger; rename and delete
appear only after activation, while the existing exact rename and confirmed
soft-delete contracts remain unchanged. Panel toggles restore keyboard focus
after their expanded content is replaced.

The complete gate remains green: 395 Python tests are discovered (349 pass and
46 expected infrastructure tests skip), strict mypy covers 115 source files,
critical scheduler/job-store coverage is 87%, wheel/sdist and dependency audits
pass, and the fresh-install web gate passes 15 component/accessibility tests,
typecheck, production build, and high-severity audit. Chrome 157 passes the S10
flow at 1440 x 1000 and 390 x 844 with 29 axe rules, zero violations, zero
browser errors, and no horizontal overflow. No GPU, provider, or paid activity
occurred. The self-contained Chrome harness uses an explicit 1000-request
test-only ceiling so its full create/chat/generate/iterate/evaluate/reload path
does not test the unrelated default development quota; product defaults and
rate-limit contract tests are unchanged.

Updated machine-readable evidence: `browser-acceptance-results.json`.

## Adaptive chat composer

The Conversation prompt now starts at one visible line, grows with explicit or
wrapped content through a maximum of three measured line heights, and then keeps
that height while scrolling internally. It recalculates after panel-width
changes and shrinks when the draft is cleared or sent. The existing 8,000
character bound and Ctrl/Command+Enter submission contract are unchanged.

Component coverage verifies the one-row baseline, hidden overflow below the
cap, internal scrolling above it, and shrink-back behavior. Chrome 157 measures
the one-, two-, three-, and six-line states directly, confirms the six-line
prompt remains within the three-line maximum, and passes the complete S10 flow
at desktop and 390 px with zero axe violations, browser errors, or horizontal
overflow. No GPU, provider, or paid activity occurred.

Updated machine-readable evidence: `browser-acceptance-results.json`.

## Durable agent response streaming and keyboard submission

The chat service now publishes the safe final assistant response as bounded,
ordered `text_delta` events under the existing fenced turn lease. Planner tool
reasoning remains private. Each delta is durable and replayable across refresh;
the browser coalesces matching deltas into one live Markdown message, then
replaces that partial rendering with the authoritative final `text` event. Only
the final event creates an assistant history turn. Cancellation is checked
between chunks, so an interrupted response retains its partial replay plus the
existing recovery card without inventing a completed assistant turn.

PostgreSQL migration `0013_alter_chat_event_types.sql` adds `text_delta` to the
checked immutable event family, matching SQLite replay behavior. Active-turn
polling is 100 ms so the progressive response is visible without changing tool,
revision, approval, or project authority.

The composer now sends with Enter. Shift+Enter inserts a new line, existing
Ctrl/Command+Enter behavior remains compatible, and Enter is ignored during IME
composition so Vietnamese input is not submitted prematurely. The one-to-three
line adaptive-height contract remains unchanged.

The complete gate discovers 396 tests: 350 pass and 46 expected infrastructure
tests skip. Ruff and strict mypy pass on 115 source files; critical
scheduler/job-store coverage remains 87%; wheel/sdist and dependency audits
pass. PostgreSQL 17 passes all 46 migration and adapter contracts. The
fresh-install web gate passes 16 component/accessibility tests, typecheck,
production build, and high-severity audit. Chrome 157 observes a partial durable
response before finalization and verifies Enter submission at 1440 x 1000 and
390 x 844 with 29 axe rules, zero violations, zero browser errors, and no
horizontal overflow. No provider, GPU, or paid activity occurred.

Updated machine-readable evidence: `browser-acceptance-results.json`.

## Configured bilingual conversation and pipeline hardening

An explicitly authorized configured-planner exercise ran ten real browser turns
through the Conversation workspace: five Vietnamese and five English turns
covering Brief, Blueprint, Lyrics, a narrow Lyrics revision, and Generation
Plan. The exercise used disposable SQLite/artifact state, a disabled worker,
and the FakeRunner route; no GPU, audio generation, or provider control-plane
operation occurred. Generated creative text is not stored in repository
evidence. Only response hashes, timings, rendered-element counts, card counts,
and preservation hashes are retained.

Every initial response produced 48--60 distinct visible streaming states.
GitHub Flavored Markdown tables now render as real accessible table elements
with bounded horizontal scrolling, while raw HTML remains disabled. Exact
Verse 1 hashes match before and after both the Vietnamese and English narrow
Lyrics revisions, proving the requested preservation contract rather than
inferring it from final prose.

The real run found a critical authority defect: the Vietnamese planner called
`creative.plan.compile`, then claimed a saved revision without calling
`generation_plan.edit`. The initial turn therefore had no diff card and no
Generation Plan selection. The agent harness now tracks validated creative
proposals and withholds premature final text until the matching edit tool
returns a real revision ID. A second real Vietnamese browser turn persisted
`rev_07ee4206119d49918573ffb0fbfccf16`, rendered one diff card and one Markdown
comparison table, cited the exact revision ID, and left the GPU job list empty.
One malformed English Blueprint edit was corrected through the existing private
validator-feedback path and persisted successfully.

The exercise also exposed a quota interaction: 100 ms polling during long
planner/tool work could exhaust the default 120-request/minute API quota before
the durable response completed. Conversation replay now polls once per second
until the active turn begins emitting `text_delta`, then switches to 150 ms for
word-paced rendering. A final real English read-only turn under the unchanged
120-request default produced 30 visible streaming states, rendered a Markdown
table, returned zero 429 responses, created no revision, and submitted no GPU
job. The isolated Chrome harness now synchronizes its blind-review assertions
with the authoritative API responses and actually applies its documented
test-only 1000-request ceiling.

The complete gate discovers 397 tests: 351 pass and 46 expected infrastructure
tests skip. Ruff and strict mypy pass on 115 source files; critical
scheduler/job-store coverage remains 87%; wheel/sdist and dependency audits
pass. PostgreSQL 17 passes all 46 migration and adapter contracts. The
fresh-install web gate passes 17 component/accessibility tests, strict
typecheck, production build, and high-severity audit. Chrome 157 passes the S10
flow at 1440 x 1000 and 390 x 844 with 29 axe rules, zero violations, zero
browser errors, no horizontal overflow, visible durable streaming, and
claim-ineligible synthetic evaluation evidence. These results make no native
Vietnamese speaker or music-quality claim.

Machine-readable configured-planner evidence: `real-chat-results.json`.

## Revision-approval routing repair

A configured-planner conversation exposed a misleading approval dead end. The
agent correctly could not accept a revision through chat, but the approval card
invented a `Pending server object` label, did not preserve the target document
or revision, and the follow-up prose referred to a nonexistent Revisions tab.

The agent harness now publishes only the bounded identifiers required for
reviewing `revision.accept`: `document_type` and `revision_id`. It does not copy
the expected-working fence or unrelated tool arguments into durable chat
events. Trusted planner feedback now directs the user to the exact Accept
control in Documents and explicitly forbids suggesting a Revisions tab or a
return to chat for acceptance.

The approval card no longer fabricates an approval object. Its keyboard-accessible
`Review and accept in Documents` action opens the named document and exact
revision while leaving acceptance untouched. The authoritative mutation still
occurs only when the user presses Accept, through the existing fenced server
endpoint with the current working revision ID.

The complete gate discovers 398 Python tests: 352 pass and 46 expected
infrastructure tests skip. Ruff, strict mypy on 115 source files, 87% critical
coverage, wheel/sdist, and dependency audit pass. PostgreSQL 17 passes all 46
migration and adapter contracts. A fresh `npm ci` followed by the web gate
passes 18 component/accessibility tests, strict typecheck, production build,
and the high-severity audit. Chrome 157 verifies the approval-card route at
1440 x 1000 and 390 x 844 alongside durable streaming and Markdown tables,
with 29 axe rules, zero violations, zero browser errors, and no horizontal
overflow. No planner, GPU, provider-control-plane, or paid operation ran for
this repair.

Updated machine-readable evidence: `browser-acceptance-results.json`.

## Chat-first confirmations and compact conversation controls

Accepted ADR-0010 is now implemented end to end. Every successful Brief,
Blueprint, Lyrics, or Generation Plan edit produces a server-derived decision
card even when the planner omits `revision.accept`. The model never receives a
general approval capability. Exact English/Vietnamese confirmations are resolved
deterministically before planner execution; an unqualified confirmation works
only when one current revision is pending, while targeted buttons submit exact
document commands through the same durable chat service. Stale, repeated,
missing, cross-tenant, and multiple-pending states do not guess or mutate.

Generation remains a separate explicit decision. The chat button submits the
exact backend command through the same resolver as typed chat, then creates and
approves the checksum-bound GPU approval before entering the durable fenced job
queue. The chat and manual Generate surfaces now use the same backend policy set,
so a backend cannot appear in one surface and disappear in the other. Button and
typed-command outcomes are durable user/result/text events and replay after a
refresh; the deterministic Chrome flow uses FakeRunner only.

The composer now contains one small symbolic action: Send changes to Stop while
a response is active. It starts at one line, grows to three, then scrolls. Enter
sends, Shift+Enter inserts a line, IME composition remains protected, and the
8,000-character warning appears only at the limit while submission is disabled.
Tool proposals and their matching result/diff share one collapsed System log;
the result payload is a second nested disclosure. Approval cards explain the
creative decision first and keep identifiers under optional system details.

The earlier authorized ten-turn Vietnamese/English planner exercise remains the
primary pipeline evidence. A post-fix real Vietnamese Brief turn added 31 visible
streaming states, one revision decision card, one rendered Markdown table, zero
browser errors, and zero GPU/audio jobs. Generated response and lyric text remain
excluded from evidence; only hashes and structural counts are stored.

The complete gate discovers 405 Python tests: 359 pass and 46 expected
infrastructure tests skip. Ruff and strict mypy pass on 116 source files;
critical scheduler/job-store coverage remains 87%; wheel/sdist and dependency
audits pass. PostgreSQL 17 passes all 46 migration and adapter contracts. The
fresh web gate passes 19 component/accessibility tests, strict typecheck,
production build, and the high-severity audit. Chrome 157 passes the full S10
flow at 1440 x 1000 and 390 x 844 with durable exact chat actions, visible
streaming, collapsed grouped logs, the composer limits, 29 axe rules, zero
violations, zero browser errors, and no horizontal overflow. This checkpoint
makes no native-speaker or music-quality claim.

Updated machine-readable evidence: `real-chat-results.json` and
`browser-acceptance-results.json`.

## Autonomous working-contract conversation

Accepted ADR-0011 supersedes per-document chat confirmation for the normal
creative workflow. The configured planner may append immutable working Brief,
Blueprint, Lyrics, and Generation Plan revisions and immediately use them for
dependent planning. Manual acceptance remains available in Documents as an
optional curation marker, but chat no longer emits document approval cards or
offers `revision.accept` to the planner. One explicit user Generate action pins
the exact current working contract, creates the server-owned checksum-bound GPU
approval, and enters the unchanged durable job boundary.

The browser conversation now removes the redundant durable-conversation header,
project title, and replay label. Assistant prose is scrubbed of server-only
revision, project, tool-call, job, artifact, take, and checksum references while
preserving ordinary creative phrases such as `call-and-response`. Historical
revision-approval events are hidden from chat. Each visible tool entry is titled
with its actual allowlisted tool name; its matching result is nested in a second
collapsed disclosure. The project navigation container stays fixed while only
the project list scrolls. A Segoe UI/system font stack replaces the previous
mixed serif stacks.

The final authorized configured-planner exercise used a real browser and ten
sequential turns: five Vietnamese and five English steps covering Brief,
table-based Blueprint, complete Lyrics, a narrow Lyrics revision, and Generation
Plan. All ten turns completed with 25--35 visible streamed states and zero
revision-approval cards. Both Blueprint turns, both narrow revisions, both plans,
and the English Lyrics response rendered Markdown tables. Evidence stores only
response hashes, timings, structural counts, and card counts; generated creative
text is excluded.

The run found and repaired three pipeline defects rather than masking them in
the browser: generation overview still pinned accepted revisions, Vietnamese
Lyrics rewrite required the planner to echo an underspecified full document, and
the English complete-Lyrics sequence exceeded the old 8,000-token configured
context. Working-contract pinning is now used consistently; Lyrics continuation,
rewrite, restructure, and critique hydrate the authorized working document
server-side with an explicit replacement mapping; the proposal-to-edit guard now
recognizes the real `creative.lyrics.propose` tool; and configured context is
bounded at 32,000 tokens under the unchanged turn/tool/time limits.

The final complete gate discovers 407 Python tests: 361 pass and 46 expected
infrastructure tests skip. Ruff and strict mypy pass on 116 source files;
critical scheduler/job-store coverage remains 87%; wheel/sdist and Python/npm
dependency audits pass. Disposable PostgreSQL 17 passes all 46 migration and
adapter contracts. A fresh `npm ci` plus the web gate passes 19
component/accessibility tests, strict typecheck, and production build. Chrome
157 passes at 1440 x 1000 and 390 x 844 with autonomous working revisions,
hidden approval cards/internal IDs, grouped logs, project-list-only scrolling,
working-contract FakeRunner generation, 29 axe rules, zero violations, zero
browser errors, and no horizontal overflow. No GPU, audio generation, or
provider control-plane operation occurred. This evidence makes no native
Vietnamese-speaker or music-quality claim.

Updated machine-readable evidence: `real-chat-results.json` and
`browser-acceptance-results.json`.

## Promoted chat documents and modern activity shell

Accepted ADR-0012 closes the remaining gap between delegated chat composition
and the Documents source of truth. Every configured-chat Brief, Blueprint,
Lyrics, or Generation Plan edit is now promoted immediately after its validated
immutable commit with an exact working-revision fence. The planner still cannot
accept arbitrary revisions or authorize GPU work. A Vietnamese or English
unqualified affirmative now resolves the exact current generation candidate;
legacy document-decision events cannot divert `đồng ý` into an English
multi-revision error. Multiple backend candidates still require an explicit
choice, and generation still creates the checksum-bound approval before one
durable fenced job is queued.

The Conversation workspace now exposes safe activity rather than private model
reasoning. Each user turn has one collapsed Thinking disclosure with a
single-line animated status while active. Allowlisted tool names live inside it,
and each tool's result/diff is a second nested disclosure. Chat sequence numbers
are removed. System identifiers, request references, checksums, paths, and raw
backend names are hidden from chat, Documents, Generate, takes, provenance, and
recovery copy; the browser also sanitizes older durable assistant messages so
legacy revision IDs disappear without rewriting stored history.

The studio shell uses a dark violet/cyan/pink glass palette, a Segoe/system font
stack, and themed scrollbars. Project creation time is available only through a
hover/focus detail card; long titles remain one line with a faded tail. Only the
project list scrolls, and real Chrome forces a long-list overflow check in
Conversation, Documents, and Generate. The prompt remains one line initially,
grows to three, then scrolls, with one inline Send/Stop symbol and Enter-to-send.

The complete gate discovers 409 Python tests: 363 pass and 46 expected
infrastructure tests skip. Ruff and strict mypy pass on 116 source files;
critical scheduler/job-store coverage remains 87%; wheel/sdist and Python/npm
dependency audits pass. Disposable PostgreSQL 17 passes all 46 migration and
adapter contracts. A fresh `npm ci` plus the web gate passes 19
component/accessibility tests, strict typecheck, and production build. Chrome
157 passes at 1440 x 1000 and 390 x 844 with working-contract FakeRunner
generation, one-line live Thinking activity, nested logs, identifier-free legacy
replay, project scrolling in every workspace, 30 axe rules, zero violations,
zero browser errors, and no horizontal overflow. No planner provider, GPU, or
paid operation occurred for this checkpoint.

Updated machine-readable evidence: `browser-acceptance-results.json`.

## Completed-plan deadline recovery

Checkpoint `6478188` repairs a configured-planner failure observed after the
modern activity-shell checkpoint. The authorized turn had already committed
validated Brief, Blueprint, Lyrics, and Generation Plan revisions and completed
the contract-review tool, but the next loop boundary was reached after the
240-second agent deadline. The durable chat therefore ended with the raw
`Agent time limit exceeded` error instead of a useful final response even though
the authoritative creative work was intact.

The bounded deadline is unchanged. The harness now exposes a typed time-limit
failure, and the configured executor tracks only authoritative diff and contract-
review events. If the deadline arrives after those results, it emits a bounded
warning plus a localized English/Vietnamese final response that states what was
saved and that no audio or GPU work started. A deadline before any authoritative
progress remains an error. This recovery does not ask the planner for an extra
call, extend the 300-second durable chat lease, approve generation, or rewrite
stored history.

The complete checkpoint gate discovers 411 Python tests: 365 pass and 46
expected infrastructure tests skip. Ruff and strict mypy pass on 116 source
files; critical scheduler/job-store coverage remains 87%; wheel/sdist build and
dependency audit pass with no known vulnerability. Focused tests cover both the
Vietnamese completed-plan recovery and the unchanged no-progress error path. No
new planner-provider, GPU, audio-generation, or paid operation occurred.
Follow-up checkpoint `507b0c9` keeps the recovery capability-aware: it directs
the user to Generate to inspect actually available backends instead of implying
that an affirmative can always queue audio. The no-progress error path and all
deadline/lease bounds remain unchanged.

## Quiet chat generation actions

Checkpoint `f4a1cef` removes the persistent full-size generation card from the
Conversation timeline. A completed plan with zero verified backend candidates
now adds no generation UI to chat; the agent's normal response remains the only
visible guidance. When one or more candidates are actually available, chat shows
only a compact accessible button group for the exact candidate or existing job.
The redundant plan-complete heading, explanatory paragraph, unsupported-backend
notice, and manual-Generate link are removed from the conversation surface.

The consequential boundary is unchanged: clicking a compact candidate action
still sends the exact deterministic chat command, creates the checksum-bound GPU
approval, and enters the durable job queue. The full Generate workspace remains
available through primary navigation for contract inspection and recovery.

The complete gate discovers 411 Python tests (365 passed, 46 expected
infrastructure skips) with 87% critical scheduler/job-store coverage, strict
mypy on 116 source files, successful builds, and no known audited vulnerability.
The fresh web gate passes 20 component/accessibility tests, production build,
and npm audit. Chrome 157 passes desktop and 390px acceptance with compact chat
generation actions, 30 axe rules, zero violations, zero browser errors, and no
horizontal overflow. No planner, provider, GPU, audio-generation, or paid
operation occurred.

## Five-song Vietnamese client planning exercise

An authorized real-browser exercise created five separate Vietnamese vocal-song
projects through ordinary multi-turn chat. Each conversation covered a scoped
Brief, a duration-balanced Blueprint, complete original Lyrics, a client-style
Lyrics revision, and a two-take Generation Plan. All twenty documents were
validated, committed as immutable revisions, and promoted to the current
project selections. No generation candidate was offered because the default
capability catalog still has no verified Vietnamese-vocal backend, and no GPU
job or audio artifact was created.

The longer run exposed three implementation defects. A planner could reuse a
source document ID while proposing a dependent Blueprint or Lyrics document;
the first direct edit of a document type could likewise accept an ID already
owned by another type; and a planner transport failure could terminate the
durable turn without a localized retry response. The proposal and edit
boundaries now replace only conflicting structural IDs, preserve valid unique
IDs, and cover both collision paths with regression tests. Planner transport
failures retain the durable error event but also publish a bounded English or
Vietnamese retry response without claiming that project state changed.

The Documents UI now removes server-only IDs and checksums from both the
read-only payload and revision diff presentation. The committed browser harness
records only response/content hashes, timings, structural counts, project IDs,
and backend candidate IDs; generated Lyrics and assistant prose remain outside
tracked evidence. The complete gate discovers 414 Python tests (368 passed, 46
expected infrastructure skips) with 87% critical scheduler/job-store coverage,
strict mypy on 116 source files, successful package builds, and no known audited
vulnerability. The fresh web gate passes 20 component/accessibility tests,
typecheck, production build, and high-severity npm audit. This exercise makes no
backend-quality claim and did not use a provider, GPU, or paid operation.
The final read-only Chrome replay traverses all five projects, all twenty
documents, and the zero-job/zero-candidate assertions with no browser error. The
accelerated automation uses the existing configurable development quota at 600
requests per minute; the normal product default remains unchanged.

## Bounded Vietnamese dual-backend attempt 1

Accepted ADR-0013 and checkpoint `2f1a8bb` froze the five promoted song
contracts and bound two experimental Modal T4 jobs to request checksum
`f63dc51116692015ee589e1532feaa0ea888e6be4213b0afe62c75a992609e18`.
The client approved a US$1.00 aggregate ceiling against a calculated US$0.645958
public-list-price maximum. Both jobs were queued before execution and one durable
worker preserved global concurrency one. Automatic retry, provider/model/GPU/
precision/language fallback, LM use, and private reference media were disabled.

Both first attempts failed honestly and produced no published artifact.
HeartMuLa allocated a T4 and reached inference, but the first unsupported-
Vietnamese output failed the required PCM16 duration/silence/clipping contract
after 285.241344 seconds. ACE then received the single slot, allocated a T4,
restored the pinned cache, and failed after 102.526377 seconds because the Modal
function process could not import the ACE package from the pinned source virtual
environment before inference. Each durable job has `attempt_count=1`; neither
was retried or converted to another backend.

Both Modal apps are stopped with zero active tasks. The local follow-up hardens
HeartMuLa diagnostics and conditionally attenuates only an otherwise-valid
clipped PCM16 output, and makes the ACE source virtual environment visible to
the function interpreter. Those changes do not authorize another provider call.
A replacement attempt requires a new explicit cost ceiling and retry decision.
No audio-quality or Vietnamese-quality claim is supported by this result.

Machine-readable evidence: `vietnamese-dual-backend-attempt-1.json`.

## Five-song full-length conversation exercise

The client changed the target from 30-second comparisons to complete Vietnamese
songs and authorized continued real-client testing. Five existing projects were
therefore extended through ordinary browser chat to exactly 180 seconds. Each
conversation added a producer review, duration-balanced Brief and ten-section
Blueprint, complete Lyrics expansion, client-style Lyrics revision, and a
two-take Generation Plan. The final authoritative replay reports 20 promoted
documents, 20--51 lyric lines per song, zero browser errors, and zero GPU jobs.

The longer conversations found three defects. Generic document edit tools did
not expose their nested canonical schemas, so the planner could repeatedly send
malformed Blueprint payloads. The browser also loaded Generate while a turn was
between dependent document commits, causing avoidable 409 responses for a
temporarily inconsistent contract. Finally, one direct Bridge-only Lyrics edit
replaced the complete document with five lines. The full 33-line immutable
revision was restored and accepted, and its Generation Plan was recompiled
against the exact restored revision.

The tool boundary now publishes canonical Brief, Blueprint, and Lyrics payload
schemas. Agent Lyrics edits cannot remove any existing line ID and receive a
bounded correction directing narrow changes through the hydrated rewrite tool.
Generate overview loading waits until the authoritative conversation is idle.
Focused regressions cover both boundaries, and a final clean browser replay
verifies all five recovered full-song contracts without exposing private lyrics.

No paid provider or GPU operation was authorized by this planning checkpoint.
A conservative staged precheck proposes one 180-second pilot per backend before
the remaining eight files. The public-list maximum is US$0.645212 for the two
pilots and US$3.226060 for all ten files. A new exact client ceiling remains
required before any allocation.

Machine-readable evidence: `five-song-full-length-planning.json`.

## Authorized Vietnamese full-song pilots

Accepted ADR-0014 isolates the client-approved phase-one execution from the
exhausted 30-second ADR-0013 attempt. The exact contract freezes one promoted
180-second project and queues two durable concurrency-one Modal T4 jobs: one
HeartMuLa take and one direct ACE float32 take. Automatic retry and all provider,
GPU, model, precision, and language fallbacks remain disabled; LM and private
reference media remain unused.

The calculated aggregate public-list maximum is US$0.645212 under the existing
pinned function limits. The client explicitly approved an exact US$1.00 metered
ceiling. A successful result must survive independent download checksum, PCM16,
duration, finite-sample, silence, and clipping validation before atomic artifact
and experimental Take Library publication. A failed backend receives no retry.

The other four full-song contracts and eight possible renders remain outside
this authorization. Their US$2.580848 incremental maximum requires a separate
post-pilot decision. No full-song provider call had begun when this contract was
recorded.

## Vietnamese full-song pilot attempt 1

The client then executed ADR-0014 attempt 1. Both jobs were queued first and the
single durable worker preserved global concurrency one. HeartMuLa ran once for
137.480922 seconds and failed honestly with a CUDA out-of-memory error while
requesting another 402 MiB with about 217 MiB free. It produced no artifact and
was not retried.

ACE received the slot next and succeeded on its single attempt. The pinned
float32 route reported 13,023,777,280 bytes peak VRAM and 34.642584 seconds model
execution. Its 34,560,078-byte WAV downloaded in 11.209225 seconds and passed an
independent local SHA-256 check plus the complete 180-second PCM16 contract: 48
kHz stereo, finite, non-silent, unclipped, -16.60 dBFS RMS, and 0.8913 absolute
peak. Atomic publication created one immutable experimental Take Library entry.

The final studio verification found and repaired one local publication bug: the
new full-song publication job kind was initially omitted from the shared Take
Library decoder. A regression now covers both experimental publication kinds.
The live API lists the ACE take and serves the complete WAV with its checksum;
both Modal apps are stopped with zero tasks. This result is technical evidence,
not a Vietnamese quality claim, and it does not authorize retrying HeartMuLa or
rendering the remaining eight files.

Machine-readable evidence: `vietnamese-full-song-pilot-attempt-1.json`.

## Project-navigation quota resilience

The full-song client exercise left 724--931 durable chat events in each of the
five main projects. The browser previously replayed those histories in 50-event
pages on every selection, while active text polling ran every 150 milliseconds.
Repeated project navigation could therefore exhaust the normal 120-request
minute and the shell misleadingly rendered the resulting HTTP 429 as a service
outage.

The web client now loads 100 events per page and keeps bounded in-memory caches
for project details, completed chat replay, generation overview, take listings,
and authorized audio blobs. Inactive replay is revalidated after 60 seconds;
active text polling is 750 milliseconds, leaving quota headroom while retaining
visible streaming. Cache deletion follows project deletion, and document edits
refresh the cached selection fence.

A real Chrome run traversed all 11 projects four times, for 44 project changes.
It completed with 97 API responses, zero HTTP 429 responses, 23 requests still
available in the 120-request window, and one WAV download rather than repeated
34.56 MB transfers. The component regression also proves that returning to a
project reuses its authoritative replay and detail snapshot.

Machine-readable evidence: `project-navigation-quota-results.json`.
