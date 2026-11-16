# ADR-0013: Bound unsupported Vietnamese dual-backend experiments

- Status: Accepted
- Date: 2026-11-16
- Owners: maintainers
- Supersedes: none

## Context

Five user-authored Vietnamese vocal-song projects now have promoted immutable
Brief, Blueprint, Lyrics, and Generation Plan revisions. The verified product
catalog correctly returns no compatible backend: HeartMuLa does not declare
Vietnamese support, and ADR-0004 rejects the clean pinned ACE-Step vocal path.

The client explicitly requested a one-time comparison of both exact research
routes and approved an aggregate public-list-price ceiling of US$1.00. Reusing
the earlier private ACE reference is unnecessary and would add a separate
consent and voice-identity boundary.

## Decision

Melqivra may run this comparison only through an isolated, opt-in S10 research
contract. The experiment freezes the five current project contracts and creates
exactly two durable concurrency-one GPU batch jobs:

- HeartMuLa source/model pins remain unchanged, but Vietnamese is labeled an
  unsupported-language experiment.
- The pinned ACE float32 fork is tested as direct Vietnamese text-to-vocal
  generation without reference media, LM use, runtime patching, or fallback.

Each backend produces one take per project. Automatic retry, provider fallback,
GPU fallback, model fallback, precision fallback, language fallback, and private
reference reuse are forbidden. The two calls share one US$1.00 aggregate ceiling
and must pass local authorization, immutable-request checksum, source revision,
Modal 1.6.3, T4, timeout, and price-bound checks before allocation.

Every returned WAV is downloaded, checksummed, decoded, and validated before an
immutable audio artifact and provenance manifest are published. Take Library
exposure is linked to the durable batch job and does not promote either backend
into the default capability catalog.

## Alternatives considered

- Add Vietnamese to the normal backend descriptors: rejected because neither
  route has verified Vietnamese product evidence.
- Reuse the private ACE singing reference: rejected because direct vocal testing
  answers the requested comparison without expanding consent or identity scope.
- Run ten independent provider calls: rejected because it increases the maximum
  cost and repeated model-load risk without improving the comparison.
- Generate two takes per backend to satisfy the ordinary product batch shape:
  rejected because the client approved ten files, not twenty.

## Consequences

The experiment may fail honestly for one or both backends. A failure does not
change default routing, trigger another call, or substitute a different backend.
Successful artifacts remain explicitly experimental in their manifests and UI
provenance. Any later product route requires separate real-GPU evidence and a
new routing decision.

## Validation

- CPU tests cover authorization, aggregate cost, exact backend pins, request
  checksum binding, no-reference enforcement, and one-take-per-project shape.
- Both provider calls are durable jobs with one attempt and concurrency one.
- Evidence records only hashes, technical metrics, backend pins, cost bounds,
  job/artifact references, and validation results; private lyrics stay out of
  tracked files.
