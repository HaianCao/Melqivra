CREATE TABLE IF NOT EXISTS evaluation_experiments (
    experiment_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    dataset_checksum TEXT NOT NULL CHECK (dataset_checksum ~ '^[0-9a-f]{64}$'),
    subset TEXT NOT NULL CHECK (subset IN ('calibration', 'development', 'evaluation')),
    payload_json JSONB NOT NULL,
    checksum TEXT NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
    created_at DOUBLE PRECISION NOT NULL CHECK (created_at >= 0)
);

CREATE INDEX IF NOT EXISTS ix_evaluation_experiments_owner
ON evaluation_experiments(owner_id, created_at, experiment_id);

CREATE TABLE IF NOT EXISTS evaluation_candidates (
    candidate_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL REFERENCES evaluation_experiments(experiment_id),
    experiment_checksum TEXT NOT NULL CHECK (experiment_checksum ~ '^[0-9a-f]{64}$'),
    case_id TEXT NOT NULL,
    arm TEXT NOT NULL CHECK (
        arm IN ('direct_prompt', 'agent_plan', 'no_repair', 'focused_repair', 'regenerate_all')
    ),
    project_id TEXT NOT NULL REFERENCES projects(id),
    take_id TEXT NOT NULL,
    audio_artifact_id TEXT NOT NULL,
    audio_sha256 TEXT NOT NULL CHECK (audio_sha256 ~ '^[0-9a-f]{64}$'),
    manifest_sha256 TEXT NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    created_at DOUBLE PRECISION NOT NULL CHECK (created_at >= 0),
    checksum TEXT NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
    UNIQUE(owner_id, experiment_id, case_id, arm)
);

CREATE INDEX IF NOT EXISTS ix_evaluation_candidates_experiment
ON evaluation_candidates(owner_id, experiment_id, case_id, arm);

CREATE TABLE IF NOT EXISTS evaluation_assignments (
    assignment_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL REFERENCES evaluation_experiments(experiment_id),
    pair_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    reviewer_id TEXT NOT NULL,
    sample_a_candidate_id TEXT NOT NULL REFERENCES evaluation_candidates(candidate_id),
    sample_b_candidate_id TEXT NOT NULL REFERENCES evaluation_candidates(candidate_id),
    created_at DOUBLE PRECISION NOT NULL CHECK (created_at >= 0),
    checksum TEXT NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
    UNIQUE(owner_id, experiment_id, pair_id, reviewer_id),
    CHECK(sample_a_candidate_id <> sample_b_candidate_id)
);

CREATE TABLE IF NOT EXISTS evaluation_ratings (
    rating_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    assignment_id TEXT NOT NULL UNIQUE REFERENCES evaluation_assignments(assignment_id),
    reviewer_id TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('native_human', 'non_native_human', 'synthetic')),
    reviewer_region TEXT,
    consented BOOLEAN NOT NULL CHECK (consented),
    preference TEXT NOT NULL CHECK (preference IN ('sample_a', 'sample_b', 'tie')),
    sample_a_scores_json JSONB NOT NULL,
    sample_b_scores_json JSONB NOT NULL,
    note TEXT CHECK (note IS NULL OR LENGTH(note) BETWEEN 1 AND 500),
    submitted_at DOUBLE PRECISION NOT NULL CHECK (submitted_at >= 0),
    checksum TEXT NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$')
);

CREATE TABLE IF NOT EXISTS evaluation_metrics (
    metric_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL REFERENCES evaluation_experiments(experiment_id),
    candidate_id TEXT NOT NULL REFERENCES evaluation_candidates(candidate_id),
    metric_type TEXT NOT NULL CHECK (
        metric_type IN ('technical_audio', 'prosody_critic', 'repair_observation')
    ),
    payload_json JSONB NOT NULL,
    created_at DOUBLE PRECISION NOT NULL CHECK (created_at >= 0),
    checksum TEXT NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
    UNIQUE(owner_id, candidate_id, metric_type)
);

CREATE TABLE IF NOT EXISTS evaluation_reports (
    report_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL REFERENCES evaluation_experiments(experiment_id),
    population TEXT NOT NULL CHECK (LENGTH(TRIM(population)) BETWEEN 1 AND 256),
    payload_json JSONB NOT NULL,
    markdown TEXT NOT NULL CHECK (LENGTH(TRIM(markdown)) > 0),
    created_at DOUBLE PRECISION NOT NULL CHECK (created_at >= 0),
    checksum TEXT NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$')
);

CREATE TABLE IF NOT EXISTS evaluation_telemetry_events (
    event_sequence BIGSERIAL PRIMARY KEY,
    event_name TEXT NOT NULL CHECK (
        event_name IN (
            'assignment_presented',
            'rating_submitted',
            'report_generated',
            'repair_completed'
        )
    ),
    measurements_json JSONB NOT NULL,
    occurred_at DOUBLE PRECISION NOT NULL CHECK (occurred_at >= 0)
);

CREATE OR REPLACE FUNCTION reject_evaluation_evidence_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'evaluation evidence is immutable';
END;
$$;

CREATE TRIGGER evaluation_experiments_no_update
BEFORE UPDATE ON evaluation_experiments
FOR EACH ROW EXECUTE FUNCTION reject_evaluation_evidence_mutation();
CREATE TRIGGER evaluation_experiments_no_delete
BEFORE DELETE ON evaluation_experiments
FOR EACH ROW EXECUTE FUNCTION reject_evaluation_evidence_mutation();

CREATE TRIGGER evaluation_candidates_no_update
BEFORE UPDATE ON evaluation_candidates
FOR EACH ROW EXECUTE FUNCTION reject_evaluation_evidence_mutation();
CREATE TRIGGER evaluation_candidates_no_delete
BEFORE DELETE ON evaluation_candidates
FOR EACH ROW EXECUTE FUNCTION reject_evaluation_evidence_mutation();

CREATE TRIGGER evaluation_assignments_no_update
BEFORE UPDATE ON evaluation_assignments
FOR EACH ROW EXECUTE FUNCTION reject_evaluation_evidence_mutation();
CREATE TRIGGER evaluation_assignments_no_delete
BEFORE DELETE ON evaluation_assignments
FOR EACH ROW EXECUTE FUNCTION reject_evaluation_evidence_mutation();

CREATE TRIGGER evaluation_ratings_no_update
BEFORE UPDATE ON evaluation_ratings
FOR EACH ROW EXECUTE FUNCTION reject_evaluation_evidence_mutation();
CREATE TRIGGER evaluation_ratings_no_delete
BEFORE DELETE ON evaluation_ratings
FOR EACH ROW EXECUTE FUNCTION reject_evaluation_evidence_mutation();

CREATE TRIGGER evaluation_metrics_no_update
BEFORE UPDATE ON evaluation_metrics
FOR EACH ROW EXECUTE FUNCTION reject_evaluation_evidence_mutation();
CREATE TRIGGER evaluation_metrics_no_delete
BEFORE DELETE ON evaluation_metrics
FOR EACH ROW EXECUTE FUNCTION reject_evaluation_evidence_mutation();

CREATE TRIGGER evaluation_reports_no_update
BEFORE UPDATE ON evaluation_reports
FOR EACH ROW EXECUTE FUNCTION reject_evaluation_evidence_mutation();
CREATE TRIGGER evaluation_reports_no_delete
BEFORE DELETE ON evaluation_reports
FOR EACH ROW EXECUTE FUNCTION reject_evaluation_evidence_mutation();
