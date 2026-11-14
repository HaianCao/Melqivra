import { FormEvent, useEffect, useId, useRef, useState } from "react";

import { ApiError, studioApi } from "./api";
import type {
  EvaluationArm,
  EvaluationAssignment,
  EvaluationBenchmark,
  EvaluationCandidateRecord,
  EvaluationExperiment,
  EvaluationPreference,
  EvaluationRatingReceipt,
  EvaluationRatingSource,
  EvaluationReport,
  EvaluationRubric,
  Project,
  ProjectTake,
} from "./types";

type EvaluationPanel = "review" | "manage";
type RubricDimension = keyof EvaluationRubric;

const rubricDimensions: { key: RubricDimension; label: string; help: string }[] = [
  { key: "intelligibility", label: "Intelligibility", help: "How clearly are the words understood?" },
  { key: "tone", label: "Vietnamese tone", help: "How naturally are lexical tones preserved?" },
  { key: "phrasing", label: "Phrasing", help: "Do stresses and pauses fit the language?" },
  { key: "singability", label: "Singability", help: "Does the vocal line feel performable?" },
  { key: "structure", label: "Structure", help: "Does the musical form support the text?" },
];

const defaultRubric: EvaluationRubric = {
  intelligibility: 3,
  tone: 3,
  phrasing: 3,
  singability: 3,
  structure: 3,
};

function readableError(error: unknown): string {
  if (error instanceof ApiError) {
    return error.requestId === null ? error.message : `${error.message} Reference ${error.requestId}.`;
  }
  return "The evaluation service could not complete the request.";
}

function opaqueId(prefix: string): string {
  const random = typeof crypto.randomUUID === "function"
    ? crypto.randomUUID().replaceAll("-", "")
    : `${Date.now().toString(36)}${Math.random().toString(36).slice(2)}`;
  return `${prefix}_${random.slice(0, 20)}`;
}

function createBlobUrl(blob: Blob): string {
  return typeof URL.createObjectURL === "function" ? URL.createObjectURL(blob) : "";
}

function revokeBlobUrl(url: string | null): void {
  if (url !== null && url !== "" && typeof URL.revokeObjectURL === "function") {
    URL.revokeObjectURL(url);
  }
}

function payloadNumber(report: EvaluationReport | null, key: string): number {
  const value = report?.payload[key];
  return typeof value === "number" ? value : 0;
}

function payloadBoolean(report: EvaluationReport | null, key: string): boolean {
  return report?.payload[key] === true;
}

function RubricEditor({
  legend,
  value,
  onChange,
}: {
  legend: string;
  value: EvaluationRubric;
  onChange: (value: EvaluationRubric) => void;
}) {
  return (
    <fieldset className="rubric-card">
      <legend>{legend}</legend>
      {rubricDimensions.map((dimension) => (
        <label key={dimension.key}>
          <span>
            <strong>{dimension.label}</strong>
            <small>{dimension.help}</small>
          </span>
          <select
            aria-label={`${legend} ${dimension.label}`}
            value={value[dimension.key]}
            onChange={(event) =>
              onChange({ ...value, [dimension.key]: Number(event.target.value) })
            }
          >
            {[1, 2, 3, 4, 5].map((score) => (
              <option key={score} value={score}>{score}</option>
            ))}
          </select>
        </label>
      ))}
    </fieldset>
  );
}

export function EvaluationStudio({
  project,
  announce,
}: {
  project: Project;
  announce: (message: string) => void;
}) {
  const experimentSelectId = useId();
  const [panel, setPanel] = useState<EvaluationPanel>("review");
  const [benchmark, setBenchmark] = useState<EvaluationBenchmark | null>(null);
  const [experiments, setExperiments] = useState<EvaluationExperiment[]>([]);
  const [experimentId, setExperimentId] = useState("");
  const [candidates, setCandidates] = useState<EvaluationCandidateRecord[]>([]);
  const [reports, setReports] = useState<EvaluationReport[]>([]);
  const [takes, setTakes] = useState<ProjectTake[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const loadSequence = useRef(0);

  const [newExperimentId, setNewExperimentId] = useState(() => opaqueId("exp_s10"));
  const [hypothesis, setHypothesis] = useState(
    "Focused repair improves Vietnamese quality while preserving surrounding audio.",
  );
  const [population, setPopulation] = useState(
    "consenting adult native Vietnamese speakers",
  );
  const [minimumRatings, setMinimumRatings] = useState(3);

  const [candidateId, setCandidateId] = useState(() => opaqueId("candidate"));
  const [candidateCaseId, setCandidateCaseId] = useState("s10_vi_097");
  const [candidateArm, setCandidateArm] = useState<EvaluationArm>("focused_repair");
  const [candidateTakeId, setCandidateTakeId] = useState("");

  const [assignmentId, setAssignmentId] = useState("");
  const [pairId, setPairId] = useState(() => opaqueId("pair"));
  const [reviewerId, setReviewerId] = useState("");
  const [firstCandidateId, setFirstCandidateId] = useState("");
  const [secondCandidateId, setSecondCandidateId] = useState("");
  const [assignment, setAssignment] = useState<EvaluationAssignment | null>(null);
  const [sampleAUrl, setSampleAUrl] = useState<string | null>(null);
  const [sampleBUrl, setSampleBUrl] = useState<string | null>(null);
  const [source, setSource] = useState<EvaluationRatingSource>("native_human");
  const [region, setRegion] = useState("undisclosed");
  const [consented, setConsented] = useState(false);
  const [preference, setPreference] = useState<EvaluationPreference>("tie");
  const [sampleAScores, setSampleAScores] = useState<EvaluationRubric>(defaultRubric);
  const [sampleBScores, setSampleBScores] = useState<EvaluationRubric>(defaultRubric);
  const [note, setNote] = useState("");
  const [receipt, setReceipt] = useState<EvaluationRatingReceipt | null>(null);

  async function refreshBase(preferredExperimentId?: string): Promise<void> {
    const sequence = loadSequence.current + 1;
    loadSequence.current = sequence;
    try {
      const [nextBenchmark, experimentPage, nextTakes] = await Promise.all([
        studioApi.evaluationBenchmark(),
        studioApi.evaluationExperiments(),
        studioApi.allTakes(project.id),
      ]);
      if (loadSequence.current !== sequence) return;
      const selected =
        experimentPage.items.find((item) => item.experiment_id === preferredExperimentId)
        ?? experimentPage.items.find((item) => item.experiment_id === experimentId)
        ?? experimentPage.items[0]
        ?? null;
      setBenchmark(nextBenchmark);
      setExperiments(experimentPage.items);
      setTakes(nextTakes);
      setExperimentId(selected?.experiment_id ?? "");
      setCandidateTakeId((current) => current || nextTakes[0]?.id || "");
      setError(null);
    } catch (nextError) {
      const message = readableError(nextError);
      setError(message);
      announce(message);
    } finally {
      if (loadSequence.current === sequence) setLoading(false);
    }
  }

  async function refreshExperiment(selectedExperimentId = experimentId): Promise<void> {
    if (selectedExperimentId === "") {
      setCandidates([]);
      setReports([]);
      return;
    }
    try {
      const [nextCandidates, nextReports, detail] = await Promise.all([
        studioApi.evaluationCandidates(selectedExperimentId),
        studioApi.evaluationReports(selectedExperimentId),
        studioApi.evaluationExperiment(selectedExperimentId),
      ]);
      setCandidates(nextCandidates);
      setReports(nextReports);
      setExperiments((current) =>
        current.map((item) => item.experiment_id === detail.experiment_id ? detail : item),
      );
      setFirstCandidateId((current) => current || nextCandidates[0]?.candidate_id || "");
      setSecondCandidateId((current) => current || nextCandidates[1]?.candidate_id || "");
    } catch (nextError) {
      const message = readableError(nextError);
      setError(message);
      announce(message);
    }
  }

  useEffect(() => {
    setLoading(true);
    void refreshBase();
    return () => {
      loadSequence.current += 1;
    };
  }, [project.id]);

  useEffect(() => () => {
    revokeBlobUrl(sampleAUrl);
    revokeBlobUrl(sampleBUrl);
  }, [sampleAUrl, sampleBUrl]);

  useEffect(() => {
    if (panel === "manage") void refreshExperiment();
  }, [panel, experimentId]);

  async function preregister(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (benchmark === null) return;
    setBusy(true);
    try {
      const created = await studioApi.createEvaluationExperiment({
        experiment_id: newExperimentId.trim(),
        dataset_id: benchmark.dataset_id,
        dataset_checksum: benchmark.checksum,
        subset: "evaluation",
        arms: ["focused_repair", "regenerate_all"],
        hypothesis: hypothesis.trim(),
        primary_outcome: "overall_preference",
        population: population.trim(),
        confidence_level: 0.95,
        minimum_native_ratings_per_pair: minimumRatings,
        random_seed: 10,
      });
      setExperimentId(created.experiment_id);
      setNewExperimentId(opaqueId("exp_s10"));
      announce("Evaluation comparison preregistered before candidate results.");
      await refreshBase(created.experiment_id);
      await refreshExperiment(created.experiment_id);
    } catch (nextError) {
      const message = readableError(nextError);
      setError(message);
      announce(message);
    } finally {
      setBusy(false);
    }
  }

  async function registerCandidate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (experimentId === "" || candidateTakeId === "") return;
    setBusy(true);
    try {
      await studioApi.registerEvaluationCandidate(experimentId, {
        candidate_id: candidateId.trim(),
        case_id: candidateCaseId.trim(),
        arm: candidateArm,
        project_id: project.id,
        take_id: candidateTakeId,
      });
      setCandidateId(opaqueId("candidate"));
      announce("Existing authorized take registered as immutable evaluation evidence.");
      await refreshExperiment();
    } catch (nextError) {
      const message = readableError(nextError);
      setError(message);
      announce(message);
    } finally {
      setBusy(false);
    }
  }

  async function createAssignment(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (experimentId === "") return;
    setBusy(true);
    try {
      const created = await studioApi.createEvaluationAssignment(experimentId, {
        assignment_id: assignmentId.trim() || opaqueId("assignment"),
        pair_id: pairId.trim(),
        case_id: candidateCaseId.trim(),
        reviewer_id: reviewerId.trim(),
        first_candidate_id: firstCandidateId,
        second_candidate_id: secondCandidateId,
      });
      setAssignmentId(created.assignment_id);
      setAssignment(null);
      setReceipt(null);
      setPanel("review");
      announce("Order-balanced blind assignment created. Load it through the blinded reviewer route.");
      await refreshBase(experimentId);
    } catch (nextError) {
      const message = readableError(nextError);
      setError(message);
      announce(message);
    } finally {
      setBusy(false);
    }
  }

  async function loadBlindAssignment(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    if (assignmentId.trim() === "" || reviewerId.trim() === "") return;
    setBusy(true);
    try {
      const [nextAssignment, sampleA, sampleB] = await Promise.all([
        studioApi.evaluationAssignment(assignmentId.trim(), reviewerId.trim()),
        studioApi.evaluationSample(assignmentId.trim(), "sample_a", reviewerId.trim()),
        studioApi.evaluationSample(assignmentId.trim(), "sample_b", reviewerId.trim()),
      ]);
      revokeBlobUrl(sampleAUrl);
      revokeBlobUrl(sampleBUrl);
      setSampleAUrl(createBlobUrl(sampleA));
      setSampleBUrl(createBlobUrl(sampleB));
      setAssignment(nextAssignment);
      setReceipt(null);
      setError(null);
      announce(nextAssignment.completed ? "Completed blind assignment loaded." : "Blind samples ready for review.");
    } catch (nextError) {
      const message = readableError(nextError);
      setError(message);
      announce(message);
    } finally {
      setBusy(false);
    }
  }

  async function submitRating(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (assignment === null) return;
    setBusy(true);
    try {
      const submitted = await studioApi.submitEvaluationRating(assignment.assignment_id, {
        rating_id: opaqueId("rating"),
        reviewer_id: reviewerId.trim(),
        source,
        reviewer_region: source === "synthetic" ? null : region,
        consented,
        preference,
        sample_a_scores: sampleAScores,
        sample_b_scores: sampleBScores,
        note: note.trim() === "" ? null : note.trim(),
      });
      setReceipt(submitted);
      setAssignment({ ...assignment, completed: true });
      announce(
        submitted.claim_eligible
          ? "Native-speaker rating stored as immutable claim-eligible evidence."
          : "Rating stored with a non-native or synthetic claim boundary.",
      );
      await refreshBase(assignment.experiment_id);
    } catch (nextError) {
      const message = readableError(nextError);
      setError(message);
      announce(message);
    } finally {
      setBusy(false);
    }
  }

  async function publishReport() {
    if (experimentId === "") return;
    setBusy(true);
    try {
      await studioApi.createEvaluationReport(experimentId, opaqueId("report"));
      announce("Reproducible claim-bounded evaluation report published.");
      await refreshExperiment();
      await refreshBase(experimentId);
    } catch (nextError) {
      const message = readableError(nextError);
      setError(message);
      announce(message);
    } finally {
      setBusy(false);
    }
  }

  const selectedExperiment =
    experiments.find((item) => item.experiment_id === experimentId) ?? null;
  const latestReport = reports.at(-1) ?? null;
  const benchmarkCases = benchmark?.coverage.case_count;

  return (
    <>
      <main className="conversation evaluation-workspace" aria-labelledby="evaluation-heading">
        <div className="panel-heading conversation-heading">
          <div>
            <p className="eyebrow">Claim-bounded evidence</p>
            <h2 id="evaluation-heading">{project.title} · Evaluation</h2>
          </div>
          <span className="status-chip">{panel === "review" ? "Blind review" : "Study setup"}</span>
        </div>

        <div className="evaluation-scroll">
          {loading ? <p className="editor-message">Loading frozen evaluation registry…</p> : null}
          {error !== null ? <p className="inline-error" role="alert">{error}</p> : null}

          {panel === "review" ? (
            <>
              <section className="evaluation-boundary-card" aria-labelledby="blind-boundary-heading">
                <p className="eyebrow">Candidate identities withheld</p>
                <h3 id="blind-boundary-heading">Review only Sample A and Sample B</h3>
                <p>
                  The reviewer route exposes neither backend, take, arm, nor candidate ID. Synthetic
                  and non-native ratings are stored, but never counted as native-speaker evidence.
                </p>
              </section>
              <form className="evaluation-access-form" onSubmit={(event) => void loadBlindAssignment(event)}>
                <label>
                  Assignment ID
                  <input
                    value={assignmentId}
                    onChange={(event) => setAssignmentId(event.target.value)}
                    required
                    autoComplete="off"
                  />
                </label>
                <label>
                  Opaque reviewer ID
                  <input
                    value={reviewerId}
                    onChange={(event) => setReviewerId(event.target.value)}
                    required
                    autoComplete="off"
                  />
                </label>
                <button type="submit" disabled={busy}>Load blind pair</button>
              </form>

              {assignment !== null ? (
                <form className="rating-form" onSubmit={(event) => void submitRating(event)}>
                  <div className="blind-sample-grid">
                    <section className="blind-sample-card" aria-labelledby="sample-a-heading">
                      <p className="eyebrow">Hidden candidate</p>
                      <h3 id="sample-a-heading">Sample A</h3>
                      <audio controls preload="metadata" src={sampleAUrl ?? undefined}>
                        Your browser does not support audio playback.
                      </audio>
                    </section>
                    <section className="blind-sample-card" aria-labelledby="sample-b-heading">
                      <p className="eyebrow">Hidden candidate</p>
                      <h3 id="sample-b-heading">Sample B</h3>
                      <audio controls preload="metadata" src={sampleBUrl ?? undefined}>
                        Your browser does not support audio playback.
                      </audio>
                    </section>
                  </div>

                  <section className="reviewer-declaration" aria-labelledby="reviewer-declaration-heading">
                    <h3 id="reviewer-declaration-heading">Reviewer declaration</h3>
                    <div className="evaluation-form-grid">
                      <label>
                        Evidence source
                        <select
                          value={source}
                          onChange={(event) => {
                            const nextSource = event.target.value as EvaluationRatingSource;
                            setSource(nextSource);
                            if (nextSource === "synthetic") setRegion("undisclosed");
                          }}
                        >
                          <option value="native_human">Native Vietnamese speaker</option>
                          <option value="non_native_human">Non-native human reviewer</option>
                          <option value="synthetic">Synthetic acceptance only</option>
                        </select>
                      </label>
                      {source === "synthetic" ? null : (
                        <label>
                          Self-declared region
                          <select value={region} onChange={(event) => setRegion(event.target.value)}>
                            <option value="north">North</option>
                            <option value="central">Central</option>
                            <option value="south">South</option>
                            <option value="mixed">Mixed</option>
                            <option value="diaspora">Diaspora</option>
                            <option value="undisclosed">Prefer not to say</option>
                          </select>
                        </label>
                      )}
                    </div>
                    <label className="consent-check">
                      <input
                        type="checkbox"
                        checked={consented}
                        onChange={(event) => setConsented(event.target.checked)}
                      />
                      <span>I consent to this final rating being stored as immutable aggregate evaluation evidence.</span>
                    </label>
                  </section>

                  <div className="rubric-grid">
                    <RubricEditor legend="Sample A rubric" value={sampleAScores} onChange={setSampleAScores} />
                    <RubricEditor legend="Sample B rubric" value={sampleBScores} onChange={setSampleBScores} />
                  </div>

                  <fieldset className="preference-fieldset">
                    <legend>Overall preference</legend>
                    {(["sample_a", "sample_b", "tie"] as EvaluationPreference[]).map((value) => (
                      <label key={value}>
                        <input
                          type="radio"
                          name="evaluation-preference"
                          value={value}
                          checked={preference === value}
                          onChange={() => setPreference(value)}
                        />
                        {value === "sample_a" ? "Sample A" : value === "sample_b" ? "Sample B" : "Tie"}
                      </label>
                    ))}
                  </fieldset>
                  <label>
                    Optional bounded note
                    <textarea maxLength={500} value={note} onChange={(event) => setNote(event.target.value)} />
                  </label>
                  <button
                    type="submit"
                    disabled={busy || !consented || assignment.completed}
                  >
                    {assignment.completed ? "Rating already final" : "Submit final blind rating"}
                  </button>
                  {receipt !== null ? (
                    <p className={receipt.claim_eligible ? "claim-receipt eligible" : "claim-receipt excluded"} role="status">
                      {receipt.claim_eligible
                        ? "Stored in the preregistered native-speaker population."
                        : "Stored but excluded from native-speaker claims and release thresholds."}
                    </p>
                  ) : null}
                </form>
              ) : null}
            </>
          ) : (
            <>
              <section className="benchmark-card" aria-labelledby="benchmark-heading">
                <p className="eyebrow">Frozen before results</p>
                <h3 id="benchmark-heading">{benchmark?.title ?? "Vietnamese benchmark"}</h3>
                <dl className="evaluation-facts">
                  <div><dt>Cases</dt><dd>{typeof benchmarkCases === "number" ? benchmarkCases : "—"}</dd></div>
                  <div><dt>Version</dt><dd>{benchmark?.version ?? "—"}</dd></div>
                  <div><dt>Dataset</dt><dd><code>{benchmark?.dataset_id ?? "—"}</code></dd></div>
                  <div><dt>Checksum</dt><dd><code>{benchmark?.checksum.slice(0, 16) ?? "—"}…</code></dd></div>
                </dl>
              </section>

              <form className="evaluation-admin-card" onSubmit={(event) => void preregister(event)}>
                <div className="section-heading"><div><p className="eyebrow">Step 1</p><h3>Preregister comparison</h3></div></div>
                <div className="evaluation-form-grid">
                  <label>Experiment ID<input value={newExperimentId} onChange={(event) => setNewExperimentId(event.target.value)} required /></label>
                  <label>Minimum native ratings per pair<input type="number" min={2} max={100} value={minimumRatings} onChange={(event) => setMinimumRatings(Number(event.target.value))} /></label>
                </div>
                <label>Hypothesis<textarea value={hypothesis} onChange={(event) => setHypothesis(event.target.value)} required /></label>
                <label>Preregistered population<input value={population} onChange={(event) => setPopulation(event.target.value)} required /></label>
                <p className="form-hint">Arms are fixed to focused repair versus regenerate all; primary outcome is overall blind preference at 95% confidence.</p>
                <button type="submit" disabled={busy || benchmark === null}>Preregister immutable experiment</button>
              </form>

              <section className="evaluation-admin-card" aria-labelledby="candidate-heading">
                <div className="section-heading"><div><p className="eyebrow">Step 2</p><h3 id="candidate-heading">Register existing takes</h3></div></div>
                <label htmlFor={experimentSelectId}>Experiment</label>
                <select id={experimentSelectId} value={experimentId} onChange={(event) => setExperimentId(event.target.value)}>
                  <option value="">Select an experiment</option>
                  {experiments.map((item) => <option key={item.experiment_id} value={item.experiment_id}>{item.experiment_id}</option>)}
                </select>
                <form className="nested-admin-form" onSubmit={(event) => void registerCandidate(event)}>
                  <div className="evaluation-form-grid">
                    <label>Candidate ID<input value={candidateId} onChange={(event) => setCandidateId(event.target.value)} required /></label>
                    <label>Benchmark case<input value={candidateCaseId} onChange={(event) => setCandidateCaseId(event.target.value)} required /></label>
                    <label>Preregistered arm<select value={candidateArm} onChange={(event) => setCandidateArm(event.target.value as EvaluationArm)}><option value="focused_repair">Focused repair</option><option value="regenerate_all">Regenerate all</option></select></label>
                    <label>Authorized take<select value={candidateTakeId} onChange={(event) => setCandidateTakeId(event.target.value)} required><option value="">Select a take</option>{takes.map((take) => <option key={take.id} value={take.id}>{take.id}</option>)}</select></label>
                  </div>
                  <button type="submit" disabled={busy || experimentId === "" || takes.length === 0}>Register candidate</button>
                </form>
                <ol className="candidate-registry">
                  {candidates.map((candidate) => (
                    <li key={candidate.candidate_id}><span>{candidate.arm.replaceAll("_", " ")}</span><code>{candidate.candidate_id}</code><small>{candidate.take_id}</small></li>
                  ))}
                </ol>
              </section>

              <form className="evaluation-admin-card" onSubmit={(event) => void createAssignment(event)}>
                <div className="section-heading"><div><p className="eyebrow">Step 3</p><h3>Create order-balanced blind assignment</h3></div></div>
                <div className="evaluation-form-grid">
                  <label>Assignment ID<input value={assignmentId} onChange={(event) => setAssignmentId(event.target.value)} placeholder="Generated if empty" /></label>
                  <label>Pair ID<input value={pairId} onChange={(event) => setPairId(event.target.value)} required /></label>
                  <label>Opaque reviewer ID<input value={reviewerId} onChange={(event) => setReviewerId(event.target.value)} required /></label>
                  <label>First candidate<select value={firstCandidateId} onChange={(event) => setFirstCandidateId(event.target.value)} required><option value="">Select</option>{candidates.map((candidate) => <option key={candidate.candidate_id} value={candidate.candidate_id}>{candidate.arm} · {candidate.candidate_id}</option>)}</select></label>
                  <label>Second candidate<select value={secondCandidateId} onChange={(event) => setSecondCandidateId(event.target.value)} required><option value="">Select</option>{candidates.map((candidate) => <option key={candidate.candidate_id} value={candidate.candidate_id}>{candidate.arm} · {candidate.candidate_id}</option>)}</select></label>
                </div>
                <button type="submit" disabled={busy || candidates.length < 2 || firstCandidateId === secondCandidateId}>Create blind assignment</button>
              </form>

              <section className="evaluation-admin-card" aria-labelledby="report-heading">
                <div className="section-heading"><div><p className="eyebrow">Step 4</p><h3 id="report-heading">Publish reproducible report</h3></div></div>
                <button type="button" disabled={busy || experimentId === ""} onClick={() => void publishReport()}>Build report from immutable evidence</button>
                {latestReport !== null ? (
                  <div className="report-summary">
                    <strong>{payloadBoolean(latestReport, "claim_eligible") ? "Claim threshold met" : "Not claim eligible"}</strong>
                    <span>{payloadNumber(latestReport, "eligible_native_rating_count")} eligible native ratings</span>
                    <span>{payloadNumber(latestReport, "excluded_rating_count")} excluded ratings</span>
                    <code>{latestReport.checksum.slice(0, 16)}…</code>
                  </div>
                ) : <p className="form-hint">No published report for this experiment.</p>}
              </section>
            </>
          )}
        </div>
      </main>

      <aside className="inspector evaluation-inspector" aria-labelledby="evaluation-status-heading">
        <div className="panel-heading">
          <div><p className="eyebrow">Evaluation authority</p><h2 id="evaluation-status-heading">Evidence status</h2></div>
          <span className="status-chip">{experiments.length} studies</span>
        </div>
        <div className="evaluation-mode-switch" role="group" aria-label="Evaluation mode">
          <button type="button" className={panel === "review" ? "selected" : ""} aria-pressed={panel === "review"} onClick={() => setPanel("review")}>Blind review</button>
          <button type="button" className={panel === "manage" ? "selected" : ""} aria-pressed={panel === "manage"} onClick={() => setPanel("manage")}>Study setup</button>
        </div>
        <section className="claim-boundary" aria-labelledby="claim-boundary-heading">
          <h3 id="claim-boundary-heading">Native claim boundary</h3>
          <p>Only consented ratings explicitly declared as native Vietnamese can enter population intervals or S13 thresholds.</p>
          <ul>
            <li>Synthetic acceptance proves workflow reproducibility only.</li>
            <li>Technical metrics cannot establish perceived language quality.</li>
            <li>Final ratings are immutable and cannot be edited or deleted.</li>
          </ul>
        </section>
        {selectedExperiment !== null ? (
          <section className="experiment-progress" aria-labelledby="experiment-progress-heading">
            <h3 id="experiment-progress-heading">Selected study</h3>
            <code>{selectedExperiment.experiment_id}</code>
            <dl>
              <div><dt>Candidates</dt><dd>{selectedExperiment.candidate_count}</dd></div>
              <div><dt>Assignments</dt><dd>{selectedExperiment.assignment_count}</dd></div>
              <div><dt>Ratings</dt><dd>{selectedExperiment.rating_count}</dd></div>
              <div><dt>Reports</dt><dd>{selectedExperiment.report_count}</dd></div>
            </dl>
          </section>
        ) : null}
      </aside>
    </>
  );
}
