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
