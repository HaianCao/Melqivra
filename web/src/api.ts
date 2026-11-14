import type {
  ApiErrorEnvelope,
  ChatConversation,
  ChatEventPage,
  ChatSubmission,
  DocumentState,
  DocumentType,
  JsonObject,
  JsonValue,
  Project,
  ProjectDetail,
  ProjectPage,
  Revision,
  Session,
} from "./types";

export class ApiError extends Error {
  readonly code: string;
  readonly details: Record<string, JsonValue> | null;
  readonly requestId: string | null;
  readonly status: number;

  constructor(
    status: number,
    code: string,
    message: string,
    requestId: string | null,
    details: Record<string, JsonValue> | null = null,
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.details = details;
  }
}

let csrfToken: string | null = null;

function developmentIdentity(): string | null {
  if (!import.meta.env.DEV) {
    return null;
  }
  return import.meta.env.VITE_DEV_USER_ID || "usr_local";
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  const identity = developmentIdentity();
  if (identity !== null) {
    headers.set("X-User-Id", identity);
  }
  if (typeof init.body === "string" && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const method = (init.method ?? "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method) && csrfToken !== null) {
    headers.set("X-CSRF-Token", csrfToken);
  }
  const response = await fetch(path, {
    ...init,
    credentials: "same-origin",
    headers,
  });
  if (!response.ok) {
    let envelope: ApiErrorEnvelope | null = null;
    try {
      envelope = (await response.json()) as ApiErrorEnvelope;
    } catch {
      envelope = null;
    }
    const detail = envelope?.error;
    throw new ApiError(
      response.status,
      detail?.code ?? "request_failed",
      detail?.message ?? "The studio request failed.",
      detail?.request_id ?? response.headers.get("X-Request-ID"),
      detail?.details ?? null,
    );
  }
  return (await response.json()) as T;
}

function documentPath(projectId: string, documentType: DocumentType): string {
  return `/v1/projects/${encodeURIComponent(projectId)}/documents/${documentType}`;
}

export const studioApi = {
  session(): Promise<Session> {
    csrfToken = null;
    return request<Session>("/v1/session").then((session) => {
      csrfToken = session.csrf_token;
      return session;
    });
  },
  projects(limit = 20, cursor?: string): Promise<ProjectPage> {
    const query = new URLSearchParams({ limit: String(limit) });
    if (cursor !== undefined) {
      query.set("cursor", cursor);
    }
    return request<ProjectPage>(`/v1/projects?${query.toString()}`);
  },
  project(projectId: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/v1/projects/${encodeURIComponent(projectId)}`);
  },
  createProject(title: string): Promise<Project> {
    return request<Project>("/v1/projects", {
      method: "POST",
      body: JSON.stringify({ title }),
    });
  },
  importProject(archive: File): Promise<ProjectDetail> {
    return request<ProjectDetail>("/v1/projects/import", {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: archive,
    });
  },
  document(projectId: string, documentType: DocumentType): Promise<DocumentState> {
    return request<DocumentState>(documentPath(projectId, documentType));
  },
  revision(
    projectId: string,
    documentType: DocumentType,
    revisionId: string,
  ): Promise<Revision> {
    return request<Revision>(
      `${documentPath(projectId, documentType)}/revisions/${encodeURIComponent(revisionId)}`,
    );
  },
  saveRevision(
    projectId: string,
    documentType: DocumentType,
    payload: JsonObject,
    expectedWorkingRevisionId: string | null,
    reason: string,
  ): Promise<DocumentState> {
    return request<DocumentState>(`${documentPath(projectId, documentType)}/revisions`, {
      method: "POST",
      body: JSON.stringify({
        payload,
        expected_working_revision_id: expectedWorkingRevisionId,
        reason,
      }),
    });
  },
  acceptRevision(
    projectId: string,
    documentType: DocumentType,
    revisionId: string,
    expectedWorkingRevisionId: string,
  ): Promise<DocumentState> {
    return request<DocumentState>(`${documentPath(projectId, documentType)}/accept`, {
      method: "POST",
      body: JSON.stringify({
        revision_id: revisionId,
        expected_working_revision_id: expectedWorkingRevisionId,
      }),
    });
  },
  restoreRevision(
    projectId: string,
    documentType: DocumentType,
    revisionId: string,
    expectedWorkingRevisionId: string | null,
  ): Promise<DocumentState> {
    return request<DocumentState>(`${documentPath(projectId, documentType)}/restore`, {
      method: "POST",
      body: JSON.stringify({
        revision_id: revisionId,
        expected_working_revision_id: expectedWorkingRevisionId,
        reason: `restore revision ${revisionId}`,
      }),
    });
  },
  chat(projectId: string): Promise<ChatConversation> {
    return request<ChatConversation>(
      `/v1/projects/${encodeURIComponent(projectId)}/chat`,
    );
  },
  chatEvents(projectId: string, after = "0", limit = 50): Promise<ChatEventPage> {
    const query = new URLSearchParams({ after, limit: String(limit) });
    return request<ChatEventPage>(
      `/v1/projects/${encodeURIComponent(projectId)}/chat/events?${query.toString()}`,
    );
  },
  sendChatMessage(
    projectId: string,
    content: string,
    clientMessageId: string,
  ): Promise<ChatSubmission> {
    return request<ChatSubmission>(
      `/v1/projects/${encodeURIComponent(projectId)}/chat/messages`,
      {
        method: "POST",
        body: JSON.stringify({
          content,
          client_message_id: clientMessageId,
        }),
      },
    );
  },
  cancelChatTurn(projectId: string, turnId: string): Promise<ChatConversation> {
    return request<ChatConversation>(
      `/v1/projects/${encodeURIComponent(projectId)}/chat/turns/${encodeURIComponent(turnId)}`,
      { method: "DELETE" },
    );
  },
};
