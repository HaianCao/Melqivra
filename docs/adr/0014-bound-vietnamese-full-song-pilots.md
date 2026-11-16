# ADR-0014: Bound Vietnamese full-song dual-backend pilots

- Status: Accepted
- Date: 2026-11-16
- Owners: maintainers
- Supersedes: none

## Context

ADR-0013 authorized one 30-second five-project comparison and its single
attempt is exhausted. Both backends failed honestly and published no take. The
client subsequently completed five 180-second Vietnamese song contracts and
explicitly requested playable full songs from both HeartMuLa and ACE.

Changing from 30 seconds to a complete song materially changes execution time,
artifact size, validation, and cost. Reusing ADR-0013 would weaken the exact
authorization boundary. Rendering all ten possible outputs before either route
passes a full-song technical contract would also spend more than needed to
learn whether these unsupported research paths can produce usable results.

## Decision

Melqivra may run phase one as exactly two durable Modal T4 jobs against one
frozen promoted project contract:

- one 180-second unsupported-Vietnamese HeartMuLa take; and
- one 180-second direct Vietnamese ACE float32 take.

Both jobs are queued before execution and share the reference deployment's one
GPU slot. They use the existing pinned source/model revisions, one attempt per
job, no automatic retry, no provider/model/GPU/precision/language fallback, no
LM, and no private reference media. The exact aggregate public-list maximum is
US$0.645212 and execution requires the client's exact US$1.00 metered ceiling.

The private prompt and lyrics travel only inside the ignored durable request
and provider payload. Tracked evidence contains hashes, identifiers, technical
metrics, validation outcomes, backend pins, and cost bounds only.

Every successful WAV must be downloaded, checksummed, decoded, and validated as
180-second PCM16 audio before an immutable artifact, provenance manifest, and
experimental Take Library entry are published. A backend failure remains a
failed one-attempt job and cannot authorize a replacement call.

The remaining four projects, eight possible outputs, and their US$2.580848
incremental public-list maximum are outside this decision. They require a new
post-pilot authorization after the client can inspect the technical results.

## Alternatives considered

- Reuse ADR-0013: rejected because its duration, project count, request
  checksum, cost calculation, and one-attempt authorization are exhausted.
- Render all ten full songs immediately: rejected because it multiplies cost
  before either unsupported route passes one full-song contract.
- Split the songs into short segments and stitch them locally: rejected because
  that changes the requested model operation and could conceal discontinuities.
- Use the earlier private ACE singing reference: rejected because direct vocal
  generation answers this comparison without expanding consent or identity
  scope.

## Consequences

Either or both pilots may fail without a playable result. Success is technical
and experimental evidence only; it does not add Vietnamese to the normal
capability catalog or establish a native-speaker quality claim. Expansion is a
separate consequential action even if both pilots succeed.

## Validation

- CPU tests bind project count, duration, source revisions, request checksum,
  provider/version, price estimate, exact ceiling, and disabled retry/fallback.
- Both provider calls are durable jobs with global concurrency one and maximum
  attempt count one.
- Successful transfers are independently size/checksum/audio validated before
  atomic artifact and manifest publication.
- Provider apps are stopped after execution and evidence records no private
  lyrics, prompt, audio path, credential, or model cache path.
