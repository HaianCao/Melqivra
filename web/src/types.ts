export type DocumentType = "brief" | "blueprint" | "lyrics" | "generation_plan";

export type JsonScalar = string | number | boolean | null;
export type JsonValue = JsonScalar | JsonValue[] | { [key: string]: JsonValue };
export type JsonObject = { [key: string]: JsonValue };

export interface Session {
  user_id: string;
  subject: string;
  authentication_method: string;
  csrf_token: string | null;
}

export interface Project {
  id: string;
  title: string;
  created_at: number;
}

export interface ProjectPage {
  items: Project[];
  next_cursor: string | null;
}

export interface RevisionSelection {
  document_type: DocumentType;
  working_revision_id: string | null;
  accepted_revision_id: string | null;
}

export interface ProjectDetail {
  project: Project;
  selections: RevisionSelection[];
}

export interface RevisionSummary {
  id: string;
  parent_revision_id: string | null;
  checksum: string;
  actor: string;
  reason: string;
  created_at: number;
}

export interface Revision extends RevisionSummary {
  document_type: DocumentType;
  payload: JsonObject;
}

export interface DocumentState {
  document_type: DocumentType;
  working_revision_id: string | null;
  accepted_revision_id: string | null;
  working: Revision | null;
  accepted: Revision | null;
  history: RevisionSummary[];
}

export type ChatEventType =
  | "user_message"
  | "text_delta"
  | "text"
  | "proposal"
  | "diff"
  | "approval"
  | "result"
  | "warning"
  | "error"
  | "recovery";

export interface ChatConversation {
  id: string;
  project_id: string;
  active_turn_id: string | null;
  cancel_requested: boolean;
  last_event_sequence: number;
  created_at: number;
  updated_at: number;
}

export interface ChatEvent {
  conversation_id: string;
  sequence: number;
  turn_id: string;
  event_type: ChatEventType;
  payload: JsonObject;
  created_at: number;
}

export interface ChatEventPage {
  conversation: ChatConversation;
  items: ChatEvent[];
  next_cursor: string | null;
}

export interface ChatSubmission {
  conversation: ChatConversation;
  turn_id: string;
  replayed: boolean;
}

export type ApprovalDecision = "pending" | "approved" | "rejected";

export interface Approval {
  approval_id: string;
  action: string;
  risk: string;
  project_id: string;
  decision: ApprovalDecision;
  created_at: number | null;
  decided_at: number | null;
}

export interface GenerationCandidate {
  backend_id: string;
  backend_revision: string;
  release_status: string;
  note: string;
  model_ids: string[];
  license_ids: string[];
  request_checksum: string;
  request: JsonObject;
  approval: Approval | null;
}

export interface GenerationOverview {
  project_id: string;
  contract_checksum: string;
  brief_revision_id: string;
  blueprint_revision_id: string;
  lyrics_revision_id: string | null;
  plan_revision_id: string;
  candidates: GenerationCandidate[];
}

export type JobState =
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "dead_lettered";

export interface Job {
  id: string;
  user_id: string;
  kind: string;
  payload: JsonObject;
  state: JobState;
  created_at: number;
  updated_at: number;
  started_at: number | null;
  finished_at: number | null;
  result: JsonObject | null;
  error: string | null;
  cancel_requested: boolean;
  attempt_count: number;
  max_attempts: number;
  queue_position: number | null;
}

export interface JobPage {
  items: Job[];
  next_cursor: string | null;
}

export interface JobEvent {
  job_id: string;
  sequence: number;
  event_type: string;
  payload: JsonObject;
  job_state: JobState;
  attempt_number: number;
  created_at: number;
}

export interface JobEventPage {
  job: Job;
  items: JobEvent[];
  next_cursor: string | null;
}

export interface RunnerSnapshot {
  state: string;
  session_name: string | null;
  current_job_id: string | null;
  last_activity_at: number | null;
  idle_deadline_at: number | null;
  strategy: string;
  idle_timeout_seconds: number;
  max_concurrency: number;
  worker_mode: string;
}

export interface TakeArtifact {
  id: string;
  media_type: string;
  size_bytes: number;
  sha256: string;
}

export interface ProjectTake {
  id: string;
  source_job_id: string;
  batch_id: string;
  plan_revision_id: string;
  seed: number | null;
  parent_take_id: string | null;
  root_take_id: string;
  lineage_depth: number;
  requested_operation: string;
  executed_operation: string;
  audio_artifact: TakeArtifact;
  manifest_artifact: TakeArtifact;
  manifest: JsonObject;
}

export type AudioEditOperation =
  | "repaint"
  | "extend"
  | "regenerate_section"
  | "reference";

export interface AudioTimelineSection {
  section_id: string;
  name: string;
  start_seconds: number;
  end_seconds: number;
  lyrics: string[];
}

export interface AudioAlignment {
  method: string;
  confidence: number;
  threshold: number;
  eligible: boolean;
  cues: JsonObject[];
}

export interface AudioTimeline {
  duration_seconds: number;
  planned_duration_seconds: number;
  sections: AudioTimelineSection[];
  alignment: AudioAlignment;
}

export interface TakeEditContext {
  take: ProjectTake;
  waveform_peaks: number[];
  timeline: AudioTimeline;
  backend_id: string;
  backend_revision: string;
  supported_operations: AudioEditOperation[];
  local_edit_available: boolean;
  fallback_message: string;
}

export interface IterationReviewInput {
  requested_operation: AudioEditOperation;
  start_seconds: number;
  end_seconds: number;
  section_id: string | null;
  instruction: string;
  seed: number;
  reference_take_id: string | null;
}

export interface IterationPlan {
  requested_operation: AudioEditOperation;
  executed_operation: AudioEditOperation | null;
  execution_mode: "local_edit" | "full_generation_required";
  supported_operations: AudioEditOperation[];
  explanation: string;
}

export interface IterationCandidate {
  source_take_id: string;
  backend_id: string;
  backend_revision: string;
  model_ids: string[];
  license_ids: string[];
  plan: IterationPlan;
  request_checksum: string | null;
  request: JsonObject | null;
  approval: Approval | null;
}

export interface TakeExport {
  blob: Blob;
  checksum: string;
  manifestArtifactId: string;
  filename: string;
}

export interface TakePage {
  items: ProjectTake[];
  next_cursor: string | null;
}

export interface EvaluationBenchmark {
  dataset_id: string;
  version: string;
  title: string;
  checksum: string;
  coverage: JsonObject;
}

export type EvaluationArm =
  | "direct_prompt"
  | "agent_plan"
  | "no_repair"
  | "focused_repair"
  | "regenerate_all";

export interface EvaluationExperiment {
  experiment_id: string;
  dataset_id: string;
  dataset_checksum: string;
  subset: string;
  arms: EvaluationArm[];
  hypothesis: string;
  primary_outcome: string;
  population: string;
  confidence_level: number;
  minimum_native_ratings_per_pair: number;
  random_seed: number;
  created_at: number;
  checksum: string;
  candidate_count: number;
  assignment_count: number;
  rating_count: number;
  report_count: number;
}

export interface EvaluationExperimentPage {
  items: EvaluationExperiment[];
}

export interface EvaluationCandidateRecord {
  candidate_id: string;
  experiment_id: string;
  case_id: string;
  arm: EvaluationArm;
  project_id: string;
  take_id: string;
  audio_sha256: string;
  manifest_sha256: string;
  created_at: number;
}

export interface EvaluationAssignment {
  assignment_id: string;
  experiment_id: string;
  case_id: string;
  samples: string[];
  completed: boolean;
}

export type EvaluationRatingSource = "native_human" | "non_native_human" | "synthetic";
export type EvaluationPreference = "sample_a" | "sample_b" | "tie";

export interface EvaluationRubric {
  intelligibility: number;
  tone: number;
  phrasing: number;
  singability: number;
  structure: number;
}

export interface EvaluationRatingReceipt {
  rating_id: string;
  assignment_id: string;
  source: EvaluationRatingSource;
  submitted_at: number;
  claim_eligible: boolean;
}

export interface EvaluationReport {
  report_id: string;
  experiment_id: string;
  population: string;
  payload: JsonObject;
  markdown: string;
  created_at: number;
  checksum: string;
}

export interface ApiErrorEnvelope {
  error: {
    code: string;
    message: string;
    request_id: string;
    details?: Record<string, JsonValue>;
  };
}
