import type {
  ApiErrorEnvelope,
  Project,
  ProjectDetail,
  ProjectPage,
  Session,
} from "./types";

export class ApiError extends Error {
  readonly code: string;
  readonly requestId: string | null;
  readonly status: number;

  constructor(status: number, code: string, message: string, requestId: string | null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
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
  if (init.body !== undefined && !headers.has("Content-Type")) {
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
    );
  }
  return (await response.json()) as T;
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
};
