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
  document_type: "brief" | "blueprint" | "lyrics" | "generation_plan";
  working_revision_id: string | null;
  accepted_revision_id: string | null;
}

export interface ProjectDetail {
  project: Project;
  selections: RevisionSelection[];
}

export interface ApiErrorEnvelope {
  error: {
    code: string;
    message: string;
    request_id: string;
  };
}
