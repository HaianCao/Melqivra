import type {
  Approval,
  ApiErrorEnvelope,
  ChatConversation,
  ChatEventPage,
  ChatSubmission,
  DocumentState,
  DocumentType,
  GenerationOverview,
  IterationCandidate,
  IterationReviewInput,
  Job,
  JobEventPage,
  JobPage,
  JsonObject,
  JsonValue,
  Project,
  ProjectDetail,
  ProjectPage,
  ProjectTake,
  Revision,
  RunnerSnapshot,
  Session,
  TakePage,
  TakeEditContext,
  TakeExport,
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

function requestHeaders(init: RequestInit): Headers {
  const headers = new Headers(init.headers);
  const identity = developmentIdentity();
  if (identity !== null) {
    headers.set("X-User-Id", identity);
  }
  const method = (init.method ?? "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method) && csrfToken !== null) {
    headers.set("X-CSRF-Token", csrfToken);
  }
  return headers;
}

async function responseError(response: Response): Promise<ApiError> {
  let envelope: ApiErrorEnvelope | null = null;
  try {
    envelope = (await response.json()) as ApiErrorEnvelope;
  } catch {
    envelope = null;
  }
  const detail = envelope?.error;
  return new ApiError(
    response.status,
    detail?.code ?? "request_failed",
    detail?.message ?? "The studio request failed.",
    detail?.request_id ?? response.headers.get("X-Request-ID"),
    detail?.details ?? null,
  );
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = requestHeaders(init);
  headers.set("Accept", "application/json");
  if (typeof init.body === "string" && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(path, {
    ...init,
    credentials: "same-origin",
    headers,
  });
  if (!response.ok) {
    throw await responseError(response);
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
  generation(projectId: string): Promise<GenerationOverview> {
    return request<GenerationOverview>(
      `/v1/projects/${encodeURIComponent(projectId)}/generation`,
    );
  },
  proposeGenerationApproval(
    projectId: string,
    backendId: string,
    requestChecksum: string,
  ): Promise<Approval> {
    return request<Approval>(
      `/v1/projects/${encodeURIComponent(projectId)}/generation/approvals`,
      {
      method: "POST",
      body: JSON.stringify({
        backend_id: backendId,
        request_checksum: requestChecksum,
      }),
      },
    );
  },
  decideGenerationApproval(
    projectId: string,
    approvalId: string,
    backendId: string,
    requestChecksum: string,
    approved: boolean,
  ): Promise<Approval> {
    return request<Approval>(
      `/v1/projects/${encodeURIComponent(projectId)}/generation/approvals/${encodeURIComponent(approvalId)}/decision`,
      {
        method: "POST",
        body: JSON.stringify({
          backend_id: backendId,
          request_checksum: requestChecksum,
          approved,
        }),
      },
    );
  },
  submitGeneration(
    projectId: string,
    approvalId: string,
    backendId: string,
    requestChecksum: string,
  ): Promise<Job> {
    return request<Job>(`/v1/projects/${encodeURIComponent(projectId)}/generation/jobs`, {
      method: "POST",
      body: JSON.stringify({
        approval_id: approvalId,
        backend_id: backendId,
        request_checksum: requestChecksum,
      }),
    });
  },
  jobs(limit = 20, cursor?: string): Promise<JobPage> {
    const query = new URLSearchParams({ limit: String(limit) });
    if (cursor !== undefined) query.set("cursor", cursor);
    return request<JobPage>(`/v1/gpu/jobs?${query.toString()}`);
  },
  job(jobId: string): Promise<Job> {
    return request<Job>(`/v1/gpu/jobs/${encodeURIComponent(jobId)}`);
  },
  jobEvents(jobId: string, after = "0", limit = 50): Promise<JobEventPage> {
    const query = new URLSearchParams({ after, limit: String(limit) });
    return request<JobEventPage>(
      `/v1/gpu/jobs/${encodeURIComponent(jobId)}/events/replay?${query.toString()}`,
    );
  },
  cancelJob(jobId: string): Promise<Job> {
    return request<Job>(`/v1/gpu/jobs/${encodeURIComponent(jobId)}`, {
      method: "DELETE",
    });
  },
  retryJob(jobId: string): Promise<Job> {
    return request<Job>(`/v1/gpu/jobs/${encodeURIComponent(jobId)}/retry`, {
      method: "POST",
    });
  },
  runner(): Promise<RunnerSnapshot> {
    return request<RunnerSnapshot>("/v1/gpu/runner");
  },
  takes(projectId: string, limit = 20, cursor?: string): Promise<TakePage> {
    const query = new URLSearchParams({ limit: String(limit) });
    if (cursor !== undefined) query.set("cursor", cursor);
    return request<TakePage>(
      `/v1/projects/${encodeURIComponent(projectId)}/takes?${query.toString()}`,
    );
  },
  async allTakes(projectId: string): Promise<ProjectTake[]> {
    const collected: ProjectTake[] = [];
    let cursor: string | undefined;
    do {
      const query = new URLSearchParams({ limit: "20" });
      if (cursor !== undefined) query.set("cursor", cursor);
      const page = await request<TakePage>(
        `/v1/projects/${encodeURIComponent(projectId)}/takes?${query.toString()}`,
      );
      collected.push(...page.items);
      cursor = page.next_cursor ?? undefined;
    } while (cursor !== undefined);
    return collected;
  },
  async artifactBlob(artifactId: string): Promise<Blob> {
    const response = await fetch(`/v1/artifacts/${encodeURIComponent(artifactId)}`, {
      credentials: "same-origin",
      headers: requestHeaders({}),
    });
    if (!response.ok) throw await responseError(response);
    return response.blob();
  },
  takeEditContext(projectId: string, takeId: string): Promise<TakeEditContext> {
    return request<TakeEditContext>(
      `/v1/projects/${encodeURIComponent(projectId)}/takes/${encodeURIComponent(takeId)}/edit-context`,
    );
  },
  reviewIteration(
    projectId: string,
    takeId: string,
    input: IterationReviewInput,
  ): Promise<IterationCandidate> {
    return request<IterationCandidate>(
      `/v1/projects/${encodeURIComponent(projectId)}/takes/${encodeURIComponent(takeId)}/iterations/review`,
      { method: "POST", body: JSON.stringify(input) },
    );
  },
  proposeIterationApproval(
    projectId: string,
    takeId: string,
    input: IterationReviewInput,
    requestChecksum: string,
  ): Promise<Approval> {
    return request<Approval>(
      `/v1/projects/${encodeURIComponent(projectId)}/takes/${encodeURIComponent(takeId)}/iterations/approvals`,
      {
        method: "POST",
        body: JSON.stringify({ ...input, request_checksum: requestChecksum }),
      },
    );
  },
  decideIterationApproval(
    projectId: string,
    takeId: string,
    approvalId: string,
    input: IterationReviewInput,
    requestChecksum: string,
    approved: boolean,
  ): Promise<Approval> {
    return request<Approval>(
      `/v1/projects/${encodeURIComponent(projectId)}/takes/${encodeURIComponent(takeId)}/iterations/approvals/${encodeURIComponent(approvalId)}/decision`,
      {
        method: "POST",
        body: JSON.stringify({
          ...input,
          request_checksum: requestChecksum,
          approved,
        }),
      },
    );
  },
  submitIteration(
    projectId: string,
    takeId: string,
    approvalId: string,
    input: IterationReviewInput,
    requestChecksum: string,
  ): Promise<Job> {
    return request<Job>(
      `/v1/projects/${encodeURIComponent(projectId)}/takes/${encodeURIComponent(takeId)}/iterations/jobs`,
      {
        method: "POST",
        body: JSON.stringify({
          ...input,
          request_checksum: requestChecksum,
          approval_id: approvalId,
        }),
      },
    );
  },
  async exportTake(
    projectId: string,
    takeId: string,
    format: "wav" | "flac" | "mp3" | "manifest" | "lrc" | "vtt",
  ): Promise<TakeExport> {
    const response = await fetch(
      `/v1/projects/${encodeURIComponent(projectId)}/takes/${encodeURIComponent(takeId)}/export?format=${format}`,
      { credentials: "same-origin", headers: requestHeaders({}) },
    );
    if (!response.ok) throw await responseError(response);
    const disposition = response.headers.get("Content-Disposition") ?? "";
    const match = /filename="([^"]+)"/.exec(disposition);
    return {
      blob: await response.blob(),
      checksum: response.headers.get("X-Export-SHA256") ?? "",
      manifestArtifactId: response.headers.get("X-Provenance-Manifest-ID") ?? "",
      filename: match?.[1] ?? `${takeId}.${format === "manifest" ? "json" : format}`,
    };
  },
};
