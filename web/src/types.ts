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

export interface ApiErrorEnvelope {
  error: {
    code: string;
    message: string;
    request_id: string;
    details?: Record<string, JsonValue>;
  };
}
