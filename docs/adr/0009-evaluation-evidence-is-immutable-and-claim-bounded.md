# ADR-0009: Evaluation evidence is immutable and claim-bounded

- Status: Accepted
- Date: 2026-11-14
- Owners: maintainers
- Supersedes: none

## Context

S10 must compare direct prompts, agent planning, focused repair, and complete
regeneration while measuring Vietnamese intelligibility, tone, phrasing,
singability, and structure. Technical metrics alone cannot establish perceived
language or music quality, and unlabelled synthetic ratings would turn a
software test into a misleading product claim. Mutable datasets or experiments
defined after results are visible would also make comparisons irreproducible.

Reviewers may reveal locale, native-language status, and subjective judgments.
The product must collect only the minimum data needed for aggregate analysis and
must not mix product telemetry, private creative content, or identity data into
the public benchmark by default.

## Decision

Evaluation is a separate evidence authority. Dataset versions, benchmark cases,
candidate manifests, preregistered comparisons, metric records, blinded review
assignments, submitted ratings, and published reports are immutable after they
are finalized. Every record carries a canonical checksum and provenance link.

Benchmark cases contain project-authored or explicitly permitted prompts and
lyrics only. Each case declares language, region, register, genre, code-switch
coverage, source, license, and permitted use. Dataset versions freeze an ordered
case list before an experiment begins. Candidate audio remains in the existing
tenant-authorized artifact authority; evaluation records store opaque take and
artifact identifiers plus checksums, never storage paths or credentials.

Pairwise review is blinded and order-balanced. A reviewer submits one final
rating per assignment using an opaque reviewer ID. The repository stores only
consent status, self-declared native-language/region categories needed for the
preregistered population, rubric scores, preference, and bounded optional notes.
It does not issue reviewer identity or infer demographic attributes.

Synthetic or maintainer-authored ratings must be marked `synthetic` and are
excluded from native-speaker quality claims, release thresholds, and population
confidence intervals. A report states its population, sample size, exclusions,
effect estimate, interval method, agreement measure, and preregistered decision
threshold. Missing human evidence remains an explicit blocker rather than being
filled by an LLM or technical proxy.

Product telemetry is disabled by default. When enabled by deployment policy it
accepts only allowlisted fixed-cardinality event names and numeric or boolean
measurements. Prompts, lyrics, audio, free text, object identifiers, user IDs,
credentials, and network destinations are rejected. Telemetry is not silently
promoted into benchmark evidence.

## Alternatives considered

- Mutable spreadsheets: easy to start but weak for provenance, concurrency,
  blinded assignment, and reproducible reports.
- LLM-as-judge for Vietnamese quality: useful only as a separately labelled
  research signal and cannot replace native-speaker evidence.
- Technical metrics as the release gate: reproducible but insufficient for
  intelligibility, tone, phrasing, and singability.
- Store reviewer accounts and raw creative content in the evaluation registry:
  rejected because identity issuance and artifact authority already belong to
  other deployment boundaries.

## Consequences

S10 requires typed evaluation contracts, canonical hashes, immutable persistence,
tenant authorization, blinded UI/API behavior, statistical reporting, leakage
tests, and explicit synthetic-versus-human separation. Closing S10 requires an
authorized native-speaker study or an equally valid external evidence source;
engineering completeness alone is not a quality claim.

## Validation

Tests must cover canonical dataset checksums, changed-version rejection,
preregistration before candidate results, blind order balancing, duplicate and
cross-tenant ratings, consent withdrawal before submission, content-minimal
telemetry, synthetic-rating exclusion, confidence intervals, inter-rater
agreement, benchmark coverage, and deterministic report reproduction.
