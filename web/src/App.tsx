import {
  ChangeEvent,
  FormEvent,
  KeyboardEvent,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { ApiError, studioApi } from "./api";
import { diffJson } from "./diff";
import {
  defaultDocumentPayload,
  DocumentPayloadEditor,
  safeDocumentPresentation,
} from "./documentEditors";
import { EvaluationStudio } from "./EvaluationStudio";
import type {
  ChatConversation,
  ChatEvent,
  DocumentState,
  DocumentType,
  GenerationCandidate,
  GenerationOverview,
  AudioEditOperation,
  IterationCandidate,
  IterationReviewInput,
  Job,
  JobEvent,
  JsonObject,
  Project,
  ProjectDetail,
  RevisionSelection,
  ProjectTake,
  Revision,
  RunnerSnapshot,
  Session,
  TakeEditContext,
} from "./types";

type LoadState = "loading" | "ready" | "error";
type DocumentLoadState = "loading" | "ready" | "error";
type WorkspaceMode = "chat" | "documents" | "generation" | "iterate" | "evaluation";

const documentTypes: DocumentType[] = ["brief", "blueprint", "lyrics", "generation_plan"];
const documentNames: Record<DocumentType, string> = {
  brief: "Brief",
  blueprint: "Blueprint",
  lyrics: "Lyrics",
  generation_plan: "Generation plan",
};
const chatMessageLimit = 8000;

interface StoredDraft {
  base_revision_id: string | null;
  payload: JsonObject;
}

interface RevisionReviewTarget {
  documentType: DocumentType;
  revisionId: string;
}

interface ChatReplaySnapshot {
  conversation: ChatConversation;
  events: ChatEvent[];
  cursor: number;
  cachedAt: number;
}

function readableError(error: unknown): string {
  if (error instanceof ApiError) {
    if (/missing (?:accepted|working )?.*revision/i.test(error.message)) {
      return "The current song plan is incomplete. Ask the agent to finish the creative documents first.";
    }
    return error.message.replace(
      /\b(?:rev|prj|req|job|turn|call|cnv|artifact|take|approval)_[a-z0-9_-]+\b/gi,
      "the current item",
    );
  }
  return "The studio could not connect to the service. Try again.";
}

function backendDisplayName(backendId: string): string {
  const known: Record<string, string> = {
    ace_step: "ACE-Step",
    fake_studio: "Studio Preview",
    heartmula_3b: "HeartMuLa Vocal",
  };
  return known[backendId] ?? backendId
    .split(/[._-]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

function formattedDate(timestamp: number): string {
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(timestamp * 1000));
}

function isDocumentType(value: string | null): value is DocumentType {
  return documentTypes.some((item) => item === value);
}

function isRevisionId(value: string | null): value is string {
  return value !== null && /^rev_[a-z0-9_-]{1,124}$/.test(value);
}

function selectedDocumentFromUrl(): DocumentType {
  const value = new URLSearchParams(window.location.search).get("document");
  return isDocumentType(value) ? value : "brief";
}

function selectedRevisionReviewFromUrl(): RevisionReviewTarget | null {
  const parameters = new URLSearchParams(window.location.search);
  const documentType = parameters.get("document");
  const revisionId = parameters.get("revision");
  if (!isDocumentType(documentType) || !isRevisionId(revisionId)) return null;
  return { documentType, revisionId };
}

function selectedViewFromUrl(): WorkspaceMode {
  const view = new URLSearchParams(window.location.search).get("view");
  if (
    view === "documents"
    || view === "generation"
    || view === "iterate"
    || view === "evaluation"
  ) return view;
  return "chat";
}

function updateStudioUrl(
  projectId: string,
  documentType: DocumentType,
  view: WorkspaceMode = selectedViewFromUrl(),
  revisionId?: string | null,
): void {
  const url = new URL(window.location.href);
  url.searchParams.set("project", projectId);
  url.searchParams.set("document", documentType);
  url.searchParams.set("view", view);
  if (revisionId === null) url.searchParams.delete("revision");
  else if (revisionId !== undefined) url.searchParams.set("revision", revisionId);
  window.history.replaceState({}, "", url);
}

function clearStudioProjectUrl(): void {
  const url = new URL(window.location.href);
  url.searchParams.delete("project");
  url.searchParams.delete("revision");
  window.history.replaceState({}, "", url);
}

function draftKey(projectId: string, documentType: DocumentType): string {
  return `melqivra:draft:${projectId}:${documentType}`;
}

function readDraft(projectId: string, documentType: DocumentType): StoredDraft | null {
  try {
    const raw = window.sessionStorage.getItem(draftKey(projectId, documentType));
    if (raw === null) return null;
    const value = JSON.parse(raw) as Partial<StoredDraft>;
    if (
      (value.base_revision_id === null || typeof value.base_revision_id === "string") &&
      typeof value.payload === "object" &&
      value.payload !== null &&
      !Array.isArray(value.payload)
    ) {
      return value as StoredDraft;
    }
  } catch {
    return null;
  }
  return null;
}

function writeDraft(
  projectId: string,
  documentType: DocumentType,
  draft: StoredDraft | null,
): void {
  try {
    const key = draftKey(projectId, documentType);
    if (draft === null) {
      window.sessionStorage.removeItem(key);
    } else {
      window.sessionStorage.setItem(key, JSON.stringify(draft));
    }
  } catch {
    // Session draft recovery is best-effort; the service remains authoritative.
  }
}

function payloadEqual(left: JsonObject | null, right: JsonObject | null): boolean {
  return JSON.stringify(left) === JSON.stringify(right);
}

function ProjectNavigation({
  projects,
  selectedId,
  expanded,
  onToggle,
  onSelect,
  onCreate,
  onImport,
  onRename,
  onDelete,
}: {
  projects: Project[];
  selectedId: string | null;
  expanded: boolean;
  onToggle: () => void;
  onSelect: (project: Project) => void;
  onCreate: (title: string) => Promise<void>;
  onImport: (archive: File) => Promise<void>;
  onRename: (project: Project, title: string) => Promise<void>;
  onDelete: (project: Project) => Promise<void>;
}) {
  const titleId = useId();
  const archiveId = useId();
  const [title, setTitle] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [importing, setImporting] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [renameTitle, setRenameTitle] = useState("");
  const [renaming, setRenaming] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [actionMenuId, setActionMenuId] = useState<string | null>(null);
  const toggleButtonRef = useRef<HTMLButtonElement>(null);
  const restoreToggleFocus = useRef(false);

  useEffect(() => {
    if (!restoreToggleFocus.current) return;
    restoreToggleFocus.current = false;
    toggleButtonRef.current?.focus();
  }, [expanded]);

  function togglePanel() {
    restoreToggleFocus.current = true;
    if (expanded) setActionMenuId(null);
    onToggle();
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const normalized = title.trim();
    if (normalized.length === 0) return;
    setSubmitting(true);
    try {
      await onCreate(normalized);
      setTitle("");
    } catch {
      // The parent owns the safe error announcement; retain the user's title.
    } finally {
      setSubmitting(false);
    }
  }

  async function importArchive(event: ChangeEvent<HTMLInputElement>) {
    const input = event.currentTarget;
    const archive = input.files?.[0];
    if (archive === undefined) return;
    setImporting(true);
    try {
      await onImport(archive);
      input.value = "";
    } catch {
      // Retain the selected file so the user can retry after reviewing the error.
    } finally {
      setImporting(false);
    }
  }

  function beginRename(project: Project) {
    setActionMenuId(null);
    setConfirmDeleteId(null);
    setEditingId(project.id);
    setRenameTitle(project.title);
  }

  async function submitRename(event: FormEvent<HTMLFormElement>, project: Project) {
    event.preventDefault();
    const normalized = renameTitle.trim();
    if (normalized.length === 0 || normalized === project.title) return;
    setRenaming(true);
    try {
      await onRename(project, normalized);
      setEditingId(null);
      setRenameTitle("");
    } catch {
      // The parent announces the safe service error; preserve the proposed title.
    } finally {
      setRenaming(false);
    }
  }

  async function confirmDelete(project: Project) {
    setDeleting(true);
    try {
      await onDelete(project);
      setConfirmDeleteId(null);
      if (editingId === project.id) setEditingId(null);
    } catch {
      // The parent announces why deletion was refused; keep confirmation visible.
    } finally {
      setDeleting(false);
    }
  }

  if (!expanded) {
    return (
      <aside className="project-navigation collapsed" aria-label="Project workspace">
        <button
          ref={toggleButtonRef}
          type="button"
          className="panel-rail-toggle"
          aria-label="Open project workspace"
          aria-expanded="false"
          onClick={togglePanel}
        >
          <span className="panel-toggle-icon" aria-hidden="true">&rsaquo;</span>
          <span className="panel-rail-label">Projects</span>
          <span className="count" aria-label={`${projects.length} projects`}>
            {projects.length}
          </span>
        </button>
      </aside>
    );
  }

  return (
    <aside className="project-navigation" aria-labelledby="projects-heading">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">Workspace</p>
          <h2 id="projects-heading">Projects</h2>
        </div>
        <div className="panel-heading-actions">
          <span className="count" aria-label={`${projects.length} projects`}>
            {projects.length}
          </span>
          <button
            ref={toggleButtonRef}
            type="button"
            className="panel-toggle"
            aria-label="Collapse project workspace"
            aria-expanded="true"
            onClick={togglePanel}
          >
            <span aria-hidden="true">&lsaquo;</span>
          </button>
        </div>
      </div>

      <form className="new-project" onSubmit={submit}>
        <label htmlFor={titleId}>New project title</label>
        <div className="field-row">
          <input
            id={titleId}
            value={title}
            maxLength={200}
            placeholder="A song worth keeping"
            onChange={(event) => setTitle(event.target.value)}
          />
          <button type="submit" disabled={submitting || title.trim().length === 0}>
            {submitting ? "Creating…" : "Create"}
          </button>
        </div>
      </form>

      <div className="archive-import">
        <label className="secondary-button file-button" htmlFor={archiveId}>
          {importing ? "Importing…" : "Import project archive"}
        </label>
        <input
          id={archiveId}
          className="file-input"
          type="file"
          disabled={importing}
          accept=".melqivra,.zip,application/zip,application/octet-stream"
          onChange={(event) => void importArchive(event)}
        />
        <p>Validated completely before any project data is committed.</p>
      </div>

      {projects.length === 0 ? (
        <div className="empty-state compact">
          <p>No projects yet.</p>
          <span>Create or import one to begin a revision-safe song workspace.</span>
        </div>
      ) : (
        <ul className="project-list">
          {projects.map((project) => {
            const editing = editingId === project.id;
            const confirmingDelete = confirmDeleteId === project.id;
            return (
              <li className="project-list-item" key={project.id}>
                <div className="project-entry">
                  <button
                    className={
                      project.id === selectedId ? "project-card selected" : "project-card"
                    }
                    type="button"
                    aria-current={project.id === selectedId ? "page" : undefined}
                    title={`${project.title} — Created ${formattedDate(project.created_at)}`}
                    onClick={() => {
                      setActionMenuId(null);
                      onSelect(project);
                    }}
                  >
                    <span className="project-title">{project.title}</span>
                  </button>
                  <span className="project-hover-card" role="tooltip">
                    <strong>{project.title}</strong>
                    <span>Created {formattedDate(project.created_at)}</span>
                    <span>{project.id === selectedId ? "Current workspace" : "Open project"}</span>
                  </span>
                  <button
                    type="button"
                    className="project-menu-trigger"
                    aria-label={`Project actions for ${project.title}`}
                    aria-expanded={actionMenuId === project.id}
                    aria-controls={`project-actions-${project.id}`}
                    disabled={renaming || deleting}
                    onClick={() =>
                      setActionMenuId((current) =>
                        current === project.id ? null : project.id,
                      )
                    }
                  >
                    <span aria-hidden="true">&#8942;</span>
                  </button>
                  {actionMenuId === project.id ? (
                    <div
                      className="project-actions"
                      id={`project-actions-${project.id}`}
                      role="group"
                      aria-label={`${project.title} actions`}
                      onKeyDown={(event) => {
                        if (event.key === "Escape") setActionMenuId(null);
                      }}
                    >
                      <button
                        type="button"
                        className="quiet-button"
                        aria-label={`Rename ${project.title}`}
                        disabled={renaming || deleting}
                        onClick={() => beginRename(project)}
                      >
                        Rename
                      </button>
                      <button
                        type="button"
                        className="danger-button"
                        aria-label={`Delete ${project.title}`}
                        disabled={renaming || deleting}
                        onClick={() => {
                          setActionMenuId(null);
                          setEditingId(null);
                          setConfirmDeleteId(project.id);
                        }}
                      >
                        Delete
                      </button>
                    </div>
                  ) : null}
                </div>
                {editing ? (
                  <form
                    className="project-inline-form"
                    aria-label={`Rename project ${project.title}`}
                    onSubmit={(event) => void submitRename(event, project)}
                  >
                    <label htmlFor={`rename-${project.id}`}>Project title</label>
                    <input
                      id={`rename-${project.id}`}
                      autoFocus
                      maxLength={200}
                      value={renameTitle}
                      onChange={(event) => setRenameTitle(event.target.value)}
                    />
                    <div className="button-row">
                      <button
                        type="button"
                        className="quiet-button"
                        onClick={() => setEditingId(null)}
                      >
                        Cancel
                      </button>
                      <button
                        type="submit"
                        disabled={
                          renaming
                          || renameTitle.trim().length === 0
                          || renameTitle.trim() === project.title
                        }
                      >
                        {renaming ? "Saving..." : "Save name"}
                      </button>
                    </div>
                  </form>
                ) : null}
                {confirmingDelete ? (
                  <div className="project-delete-confirm" role="group" aria-label="Delete project">
                    <p>
                      Delete <strong>{project.title}</strong> from the active studio? This cannot
                      be undone here. Stop any active response or generation first.
                    </p>
                    <div className="button-row">
                      <button
                        type="button"
                        className="quiet-button"
                        onClick={() => setConfirmDeleteId(null)}
                      >
                        Keep project
                      </button>
                      <button
                        type="button"
                        className="danger-button"
                        disabled={deleting}
                        onClick={() => void confirmDelete(project)}
                      >
                        {deleting ? "Deleting..." : "Delete project"}
                      </button>
                    </div>
                  </div>
                ) : null}
              </li>
            );
          })}
        </ul>
      )}
    </aside>
  );
}

function RevisionInspector({
  state,
  draft,
  dirty,
  selectedRevision,
  busy,
  onSelectRevision,
  onAccept,
  onRestore,
}: {
  state: DocumentState | null;
  draft: JsonObject | null;
  dirty: boolean;
  selectedRevision: Revision | null;
  busy: boolean;
  onSelectRevision: (revisionId: string) => Promise<void>;
  onAccept: (revisionId: string) => Promise<void>;
  onRestore: (revisionId: string) => Promise<void>;
}) {
  const comparisonTarget = draft ?? state?.working?.payload ?? null;
  const diff =
    selectedRevision != null && comparisonTarget !== null
      ? diffJson(
        safeDocumentPresentation(selectedRevision.payload),
        safeDocumentPresentation(comparisonTarget),
      )
      : [];
  return (
    <aside className="inspector" aria-labelledby="inspector-heading">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">Source of truth</p>
          <h2 id="inspector-heading">History & diff</h2>
        </div>
      </div>
      {state === null || state.history.length === 0 ? (
        <div className="empty-state">
          <p>No revisions yet.</p>
          <span>Save the first structured document to begin immutable history.</span>
        </div>
      ) : (
        <>
          <ol className="history-list">
            {state.history.map((revision) => (
              <li key={revision.id}>
                <button
                  type="button"
                  className={
                    selectedRevision?.id === revision.id
                      ? "history-button selected"
                      : "history-button"
                  }
                  onClick={() => void onSelectRevision(revision.id)}
                >
                  <span>{revision.reason}</span>
                  <small>
                    {revision.actor} · {formattedDate(revision.created_at)}
                  </small>
                </button>
              </li>
            ))}
          </ol>
          {selectedRevision !== null ? (
            <section className="revision-actions" aria-label="Selected revision actions">
              <p>
                Comparing this history entry with {dirty ? "your draft" : "the current version"}.
              </p>
              <div className="button-row">
                <button
                  type="button"
                  className="secondary-button"
                  disabled={
                    busy ||
                    state.working_revision_id === null ||
                    state.accepted_revision_id === selectedRevision.id
                  }
                  onClick={() => void onAccept(selectedRevision.id)}
                >
                  {state.accepted_revision_id === selectedRevision.id
                    ? "Current choice"
                    : "Use this version"}
                </button>
                <button
                  type="button"
                  className="secondary-button"
                  disabled={
                    busy || dirty || state.working_revision_id === selectedRevision.id
                  }
                  onClick={() => void onRestore(selectedRevision.id)}
                >
                  Restore as new
                </button>
              </div>
              {dirty ? (
                <p className="field-note">Discard or save the draft before restoring history.</p>
              ) : null}
            </section>
          ) : null}
          <div className="diff-view" aria-label="Revision diff">
            {diff.length === 0 ? (
              <p>Select a revision to inspect its structured diff.</p>
            ) : (
              diff.map((line) => (
                <div className={`diff-line ${line.kind}`} key={line.key}>
                  <span aria-hidden="true">
                    {line.kind === "added" ? "+" : line.kind === "removed" ? "−" : " "}
                  </span>
                  <code>{line.text}</code>
                </div>
              ))
            )}
          </div>
        </>
      )}
      <section className="guardrail" aria-labelledby="guardrail-heading">
        <p className="eyebrow">Authority</p>
        <h3 id="guardrail-heading">The service owns every revision.</h3>
        <p>
          Browser drafts stay local to this tab until the server validates and commits them.
          Every saved version remains private to this workspace and can be restored safely.
        </p>
      </section>
    </aside>
  );
}

function chatValue(event: ChatEvent, key: string, fallback = "Unavailable"): string {
  const value = event.payload[key];
  return typeof value === "string" || typeof value === "number"
    ? String(value)
    : fallback;
}

const assistantInternalReferenceSource = String.raw`\b(?:(?:rev|prj|req|approval|job|turn|call|cnv|artifact|take)_[a-z0-9][a-z0-9_-]{2,}|call-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\b`;
const assistantInternalReference = new RegExp(assistantInternalReferenceSource, "gi");
const assistantParentheticalReference = new RegExp(
  String.raw`\s*\((?:\x60)?${assistantInternalReferenceSource}(?:\x60)?\)`,
  "gi",
);
const assistantReferenceLabelSource =
  "revision|brief|blueprint|lyrics|generation plan|project|request|approval|job|turn|tool call|call|conversation|artifact|take";
const assistantLabeledParentheticalReference = new RegExp(
  String.raw`\s*\(\s*(?:${assistantReferenceLabelSource})(?:\s+id)?\s*(?::|#)?\s*(?:\x60)?${assistantInternalReferenceSource}(?:\x60)?\s*\)`,
  "gi",
);
const assistantLabeledReference = new RegExp(
  String.raw`\b(${assistantReferenceLabelSource})(?:\s+id)?\s*(?::|#)?\s*(?:\x60)?${assistantInternalReferenceSource}(?:\x60)?`,
  "gi",
);
const assistantChecksumReference = /\b[0-9a-f]{64}\b/gi;

function assistantReferenceLabel(identifier: string): string {
  const kind = identifier.split(identifier.includes("_") ? "_" : "-", 1)[0]?.toLowerCase();
  const labels: Record<string, string> = {
    rev: "the saved version",
    prj: "this project",
    req: "the request",
    approval: "the approval",
    job: "the queued job",
    turn: "the conversation step",
    call: "the tool action",
    cnv: "the conversation",
    artifact: "the generated artifact",
    take: "the generated take",
  };
  return labels[kind ?? ""] ?? "the saved item";
}

function sanitizeAssistantText(text: string): string {
  const withoutParentheticals = text
    .replace(assistantLabeledParentheticalReference, "")
    .replace(assistantParentheticalReference, "");
  const withoutLabeledReferences = withoutParentheticals.replace(
    assistantLabeledReference,
    (_match, label: string) => label,
  );
  return withoutLabeledReferences
    .replace(assistantInternalReference, (identifier) => assistantReferenceLabel(identifier))
    .replace(assistantChecksumReference, "the request checksum");
}

function chatString(event: ChatEvent, key: string): string | null {
  const value = event.payload[key];
  return typeof value === "string" && value.length > 0 ? value : null;
}

function chatStreamId(event: ChatEvent): string | null {
  const streamId = event.payload.stream_id;
  if (typeof streamId === "string") return streamId;
  return event.event_type === "text_delta" ? event.turn_id : null;
}

function coalesceChatEvents(events: ChatEvent[]): ChatEvent[] {
  const completedStreams = new Set(
    events
      .filter((event) => event.event_type === "text")
      .map(chatStreamId)
      .filter((streamId): streamId is string => streamId !== null),
  );
  const visible: ChatEvent[] = [];
  const streamingIndexes = new Map<string, number>();
  for (const event of events) {
    if (event.event_type !== "text_delta") {
      visible.push(event);
      continue;
    }
    const streamId = chatStreamId(event);
    if (streamId === null || completedStreams.has(streamId)) continue;
    const chunk = chatValue(event, "text", "");
    const existingIndex = streamingIndexes.get(streamId);
    if (existingIndex === undefined) {
      streamingIndexes.set(streamId, visible.length);
      visible.push(event);
      continue;
    }
    const existing = visible[existingIndex];
    visible[existingIndex] = {
      ...existing,
      payload: {
        ...existing.payload,
        text: `${chatValue(existing, "text", "")}${chunk}`,
      },
    };
  }
  return visible;
}

function ChatMessageCard({ event }: { event: ChatEvent }) {
  if (
    event.event_type === "user_message"
    || event.event_type === "text"
    || event.event_type === "text_delta"
  ) {
    const speaker = event.event_type === "user_message" ? "You" : "Melqivra";
    const streaming = event.event_type === "text_delta";
    const visibleText = event.event_type === "user_message"
      ? chatValue(event, "text", "No text was returned.")
      : sanitizeAssistantText(chatValue(event, "text", "No text was returned."));
    return (
      <article
        className={`chat-message ${event.event_type}`}
        aria-label={streaming ? "Melqivra streaming message" : `${speaker} message`}
        aria-live={streaming ? "polite" : undefined}
      >
        <div className="chat-message-meta">
          <strong>{speaker}</strong>
          {streaming ? <span>Streaming…</span> : null}
        </div>
        {event.event_type === "text" || streaming ? (
          <div className="chat-markdown">
            <Markdown remarkPlugins={[remarkGfm]} skipHtml>
              {visibleText}
            </Markdown>
          </div>
        ) : (
          <p className="chat-plain-text">{visibleText}</p>
        )}
      </article>
    );
  }
  return null;
}

interface ChatTimelineMessage {
  kind: "message";
  event: ChatEvent;
}

interface ChatTimelineThinking {
  kind: "thinking";
  key: string;
  events: ChatEvent[];
  active: boolean;
}

type ChatTimelineItem = ChatTimelineMessage | ChatTimelineThinking;

function isChatMessageEvent(event: ChatEvent): boolean {
  return event.event_type === "user_message"
    || event.event_type === "text"
    || event.event_type === "text_delta";
}

function chatSystemGroupKey(event: ChatEvent): string | null {
  const toolName = chatString(event, "tool_name");
  if (toolName === "revision.accept") return null;
  if (toolName !== null) return `${event.turn_id}:tool:${toolName}`;
  const action = chatString(event, "action");
  if (action === "revision.accept") return null;
  const callId = chatString(event, "tool_call_id");
  return callId === null ? `event-${event.sequence}` : `${event.turn_id}:call:${callId}`;
}

function chatTimeline(events: ChatEvent[], activeTurnId: string | null): ChatTimelineItem[] {
  const systemByTurn = new Map<string, ChatEvent[]>();
  for (const event of events) {
    if (isChatMessageEvent(event) || chatSystemGroupKey(event) === null) continue;
    systemByTurn.set(event.turn_id, [...(systemByTurn.get(event.turn_id) ?? []), event]);
  }
  const items: ChatTimelineItem[] = [];
  for (const event of events) {
    if (isChatMessageEvent(event)) {
      items.push({ kind: "message", event });
      if (event.event_type === "user_message") {
        const thinkingEvents = systemByTurn.get(event.turn_id) ?? [];
        const turnActive = event.turn_id === activeTurnId;
        if (thinkingEvents.length > 0 || turnActive) {
          items.push({
            kind: "thinking",
            key: `${event.turn_id}:thinking`,
            events: thinkingEvents,
            active: turnActive,
          });
        }
      }
      continue;
    }
  }
  return items;
}

const hiddenSystemKey = /(?:^|_)(?:id|ids|checksum|sha256|path|token|reference)(?:$|_)/i;

function safeSystemValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(safeSystemValue);
  if (typeof value === "object" && value !== null) {
    return Object.fromEntries(
      Object.entries(value)
        .filter(([key]) => !hiddenSystemKey.test(key) && key !== "tool_name")
        .map(([key, item]) => [key, safeSystemValue(item)]),
    );
  }
  if (typeof value === "string") {
    return value.replace(
      /\b(?:rev|prj|req|job|turn|call|cnv|artifact|take|approval)_[a-z0-9_-]+\b/gi,
      "saved item",
    );
  }
  return value;
}

function cleanSystemText(value: string): string {
  return value
    .replace(
      /\b(?:rev|prj|req|job|turn|call|cnv|artifact|take|approval)_[a-z0-9_-]+\b/gi,
      "the current item",
    )
    .replace(/\s*Reference\s+the current item\.?/gi, "")
    .trim();
}

function thinkingStatus(events: ChatEvent[], active: boolean): string {
  const latestTool = [...events]
    .reverse()
    .map((event) => chatString(event, "tool_name"))
    .find((value): value is string => value !== null);
  const known: Record<string, string> = {
    "project.read": "Reviewing the current project",
    "creative.brief.propose": "Shaping the song brief",
    "brief.edit": "Saving the song brief",
    "creative.blueprint.propose": "Designing the song structure",
    "blueprint.edit": "Saving the song structure",
    "creative.lyrics.propose": "Writing the lyrics",
    "creative.lyrics.continue": "Completing the lyrics",
    "creative.lyrics.rewrite": "Refining the lyrics",
    "lyrics.edit": "Saving the lyrics",
    "creative.plan.compile": "Preparing the generation plan",
    "generation_plan.edit": "Saving the generation plan",
    "music.generate": "Queuing audio generation",
  };
  const status = latestTool === undefined
    ? "Planning the next studio step"
    : known[latestTool]
      ?? (latestTool.endsWith(".read")
        ? "Reading the current creative state"
        : latestTool.endsWith(".edit")
          ? "Saving a validated creative change"
          : "Working through the studio plan");
  return active ? `${status}…` : `${status} complete`;
}

function ThinkingPanel({ events, active }: { events: ChatEvent[]; active: boolean }) {
  const grouped = new Map<string, ChatEvent[]>();
  for (const event of events) {
    const groupKey = chatSystemGroupKey(event);
    if (groupKey === null) continue;
    grouped.set(groupKey, [...(grouped.get(groupKey) ?? []), event]);
  }
  const status = thinkingStatus(events, active);
  return (
    <details className={active ? "thinking-panel active" : "thinking-panel"}>
      <summary>
        <span className="thinking-label">
          <span className="thinking-orb" aria-hidden="true" />
          Thinking
        </span>
        <span className="thinking-ticker" aria-live={active ? "polite" : undefined}>
          <span key={status}>{status}</span>
        </span>
      </summary>
      <div className="thinking-details">
        {grouped.size === 0 ? (
          <p>The studio is preparing the first safe action.</p>
        ) : (
          [...grouped.entries()].map(([key, groupedEvents]) => (
            <SystemLog key={key} events={groupedEvents} />
          ))
        )}
      </div>
    </details>
  );
}

function SystemLog({ events }: { events: ChatEvent[] }) {
  const toolName = events.map((event) => chatString(event, "tool_name")).find(Boolean);
  const resultEvents = events.filter(
    (event) => event.event_type === "result" || event.event_type === "diff",
  );
  const notices = events.filter(
    (event) => event.event_type !== "proposal"
      && event.event_type !== "result"
      && event.event_type !== "diff",
  );
  return (
    <details className="system-log">
      <summary>
        <code>{toolName ?? events[0]?.event_type.replaceAll("_", " ") ?? "event"}</code>
      </summary>
      <div className="system-log-body">
        {notices.map((event) => (
          <p key={event.sequence} className={`system-notice ${event.event_type}`}>
            {cleanSystemText(
              chatValue(event, "message", chatValue(event, "error", event.event_type)),
            )}
          </p>
        ))}
        {resultEvents.length > 0 ? (
          <details className="system-result">
            <summary>Result</summary>
            {resultEvents.map((event) => (
              <pre className="event-payload" key={event.sequence}>
                {JSON.stringify(safeSystemValue(event.payload), null, 2)}
              </pre>
            ))}
          </details>
        ) : null}
      </div>
    </details>
  );
}

function GenerationChatActions({
  overview,
  jobs,
  busyBackend,
  disabled,
  onGenerate,
  onOpenGeneration,
}: {
  overview: GenerationOverview;
  jobs: ReadonlyMap<string, string>;
  busyBackend: string | null;
  disabled: boolean;
  onGenerate: (candidate: GenerationCandidate) => void;
  onOpenGeneration: () => void;
}) {
  if (overview.candidates.length === 0) return null;
  return (
    <div className="generation-chat-actions" role="group" aria-label="Available generation actions">
      {overview.candidates.map((candidate) => {
        const jobId = jobs.get(candidate.backend_id);
        return jobId === undefined ? (
          <button
            type="button"
            key={candidate.backend_id}
            disabled={disabled || busyBackend !== null}
            onClick={() => onGenerate(candidate)}
          >
            {busyBackend === candidate.backend_id
              ? "Queuing…"
              : `Generate with ${backendDisplayName(candidate.backend_id)}`}
          </button>
        ) : (
          <button type="button" key={candidate.backend_id} onClick={onOpenGeneration}>
            View generation progress
          </button>
        );
      })}
    </div>
  );
}

function resizeChatComposer(textarea: HTMLTextAreaElement): void {
  textarea.style.height = "auto";
  const style = window.getComputedStyle(textarea);
  const lineHeight = Number.parseFloat(style.lineHeight) || 24;
  const verticalChrome =
    (Number.parseFloat(style.paddingTop) || 0)
    + (Number.parseFloat(style.paddingBottom) || 0)
    + (Number.parseFloat(style.borderTopWidth) || 0)
    + (Number.parseFloat(style.borderBottomWidth) || 0);
  const minimumHeight = lineHeight + verticalChrome;
  const maximumHeight = lineHeight * 3 + verticalChrome;
  const contentHeight = textarea.scrollHeight;
  textarea.style.height = `${Math.ceil(
    Math.min(Math.max(contentHeight, minimumHeight), maximumHeight),
  )}px`;
  textarea.style.overflowY = contentHeight > maximumHeight + 1 ? "auto" : "hidden";
}

export function chatReplayPollMilliseconds(
  activeTurnId: string | null,
  events: readonly ChatEvent[],
): number | null {
  if (activeTurnId === null) return null;
  const receivingText = events.some(
    (event) => event.turn_id === activeTurnId && event.event_type === "text_delta",
  );
  return receivingText ? 750 : 1000;
}

export function generationOverviewCanLoad(
  generationReady: boolean,
  activeTurnId: string | null,
): boolean {
  return generationReady && activeTurnId === null;
}

function ChatStudio({
  project,
  selections,
  replayCache,
  generationCache,
  announce,
  onOpenGeneration,
}: {
  project: Project;
  selections: RevisionSelection[];
  replayCache: Map<string, ChatReplaySnapshot>;
  generationCache: Map<string, GenerationOverview | null>;
  announce: (message: string) => void;
  onOpenGeneration: () => void;
}) {
  const [loadState, setLoadState] = useState<LoadState>("loading");
  const [conversation, setConversation] = useState<ChatConversation | null>(null);
  const [events, setEvents] = useState<ChatEvent[]>([]);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [generationOverview, setGenerationOverview] = useState<GenerationOverview | null>(null);
  const [generationBusyBackend, setGenerationBusyBackend] = useState<string | null>(null);
  const [generationJobs, setGenerationJobs] = useState<Map<string, string>>(new Map());
  const cursor = useRef(0);
  const eventsRef = useRef<ChatEvent[]>([]);
  const polling = useRef(false);
  const endMarker = useRef<HTMLDivElement | null>(null);
  const composer = useRef<HTMLTextAreaElement | null>(null);

  useLayoutEffect(() => {
    if (composer.current !== null) resizeChatComposer(composer.current);
  }, [draft]);

  useEffect(() => {
    const textarea = composer.current;
    if (textarea === null || typeof ResizeObserver !== "function") return;
    let observedWidth = textarea.clientWidth;
    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? textarea.clientWidth;
      if (Math.abs(width - observedWidth) < 1) return;
      observedWidth = width;
      resizeChatComposer(textarea);
    });
    observer.observe(textarea);
    return () => observer.disconnect();
  }, []);

  async function replay(after: number, replace = false): Promise<void> {
    if (polling.current) return;
    polling.current = true;
    try {
      let nextAfter = after;
      const received: ChatEvent[] = [];
      let latestConversation: ChatConversation | null = null;
      while (true) {
        const page = await studioApi.chatEvents(project.id, String(nextAfter), 100);
        received.push(...page.items);
        latestConversation = page.conversation;
        const last = page.items.at(-1);
        if (last !== undefined) nextAfter = last.sequence;
        if (page.next_cursor === null) break;
        nextAfter = Number(page.next_cursor);
      }
      cursor.current = nextAfter;
      const source = replace ? received : [...eventsRef.current, ...received];
      const merged = [...new Map(source.map((event) => [event.sequence, event])).values()].sort(
        (left, right) => left.sequence - right.sequence,
      );
      eventsRef.current = merged;
      setEvents(merged);
      setConversation(latestConversation);
      if (latestConversation !== null) {
        replayCache.set(project.id, {
          conversation: latestConversation,
          events: merged,
          cursor: nextAfter,
          cachedAt: Date.now(),
        });
      }
      setLoadError(null);
    } catch (error) {
      const message = readableError(error);
      setLoadError(message);
      announce(message);
      throw error;
    } finally {
      polling.current = false;
    }
  }

  useEffect(() => {
    let active = true;
    const cached = replayCache.get(project.id);
    if (cached !== undefined) {
      cursor.current = cached.cursor;
      eventsRef.current = cached.events;
      setConversation(cached.conversation);
      setEvents(cached.events);
      setLoadState("ready");
      if (Date.now() - cached.cachedAt >= 60_000) {
        void replay(cached.cursor).catch(() => undefined);
      }
      return () => {
        active = false;
      };
    }
    setLoadState("loading");
    cursor.current = 0;
    eventsRef.current = [];
    replay(0, true)
      .then(() => {
        if (active) setLoadState("ready");
      })
      .catch(() => {
        if (active) setLoadState("error");
      });
    return () => {
      active = false;
    };
  }, [project.id]);

  useEffect(() => {
    const pollMilliseconds = chatReplayPollMilliseconds(
      conversation?.active_turn_id ?? null,
      events,
    );
    if (pollMilliseconds === null) return;
    const timer = window.setInterval(() => {
      void replay(cursor.current).catch(() => undefined);
    }, pollMilliseconds);
    return () => window.clearInterval(timer);
  }, [conversation?.active_turn_id, events, project.id]);

  useEffect(() => {
    if (typeof endMarker.current?.scrollIntoView === "function") {
      endMarker.current.scrollIntoView({ block: "end" });
    }
  }, [events.length]);

  const workingByDocument = new Map<DocumentType, string>();
  for (const selection of selections) {
    if (selection.working_revision_id !== null) {
      workingByDocument.set(selection.document_type, selection.working_revision_id);
    }
  }
  for (const event of events) {
    if (event.event_type !== "diff") continue;
    const documentType = chatString(event, "document_type");
    const revisionId = chatString(event, "revision_id");
    if (isDocumentType(documentType) && revisionId !== null) {
      workingByDocument.set(documentType, revisionId);
    }
  }
  const generationReady =
    workingByDocument.has("brief")
    && workingByDocument.has("blueprint")
    && workingByDocument.has("generation_plan");
  const generationContractKey = [...workingByDocument.entries()]
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([documentType, revisionId]) => `${documentType}:${revisionId}`)
    .join(":");
  const activeTurnId = conversation?.active_turn_id ?? null;
  const active = activeTurnId !== null;

  useEffect(() => {
    let current = true;
    if (loadState !== "ready" || !generationOverviewCanLoad(generationReady, activeTurnId)) {
      setGenerationOverview(null);
      return () => {
        current = false;
      };
    }
    const cacheKey = `${project.id}:${generationContractKey}`;
    if (generationCache.has(cacheKey)) {
      setGenerationOverview(generationCache.get(cacheKey) ?? null);
      return () => {
        current = false;
      };
    }
    studioApi
      .generation(project.id)
      .then((overview) => {
        generationCache.set(cacheKey, overview);
        if (current) setGenerationOverview(overview);
      })
      .catch((error: unknown) => {
        if (!current) return;
        setGenerationOverview(null);
        if (error instanceof ApiError && error.code === "generation_contract_incomplete") {
          generationCache.set(cacheKey, null);
        } else {
          announce(readableError(error));
        }
      });
    return () => {
      current = false;
    };
  }, [activeTurnId, generationContractKey, generationReady, loadState, project.id]);

  useEffect(() => {
    const durableJobs = new Map<string, string>();
    for (const event of events) {
      if (event.event_type !== "result") continue;
      if (chatString(event, "tool_name") !== "music.generate") continue;
      const backendId = chatString(event, "backend_id");
      const jobId = chatString(event, "job_id");
      if (backendId !== null && jobId !== null) durableJobs.set(backendId, jobId);
    }
    if (durableJobs.size === 0) return;
    setGenerationJobs((current) => new Map([...current, ...durableJobs]));
  }, [events]);

  async function sendContent(content: string, clearDraft: boolean): Promise<boolean> {
    if (content.length === 0 || conversation?.active_turn_id !== null) return false;
    setSending(true);
    try {
      const random =
        typeof crypto.randomUUID === "function"
          ? crypto.randomUUID().replaceAll("-", "")
          : `${Date.now()}_${Math.random().toString(16).slice(2)}`;
      const accepted = await studioApi.sendChatMessage(project.id, content, `msg_${random}`);
      setConversation(accepted.conversation);
      if (clearDraft) setDraft("");
      announce(accepted.replayed ? "Message replayed safely." : "Message accepted durably.");
      await replay(cursor.current);
      return true;
    } catch (error) {
      announce(readableError(error));
      return false;
    } finally {
      setSending(false);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const content = draft.trim();
    if (content.length === 0 || draft.length >= chatMessageLimit) return;
    await sendContent(content, true);
  }

  async function cancel() {
    const turnId = conversation?.active_turn_id;
    if (turnId === null || turnId === undefined) return;
    try {
      setConversation(await studioApi.cancelChatTurn(project.id, turnId));
      announce("Cancellation requested for the active response.");
    } catch (error) {
      announce(readableError(error));
    }
  }

  async function approveAndGenerate(candidate: GenerationCandidate) {
    setGenerationBusyBackend(candidate.backend_id);
    const command = `generate with ${candidate.backend_id}`;
    if (!(await sendContent(command, false))) setGenerationBusyBackend(null);
  }

  function composerShortcut(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    event.currentTarget.form?.requestSubmit();
  }

  useEffect(() => {
    if (conversation !== null && !active) {
      setGenerationBusyBackend(null);
    }
  }, [active, conversation]);
  const visibleEvents = coalesceChatEvents(events);
  const timeline = chatTimeline(visibleEvents, activeTurnId);
  const activeThinkingVisible = timeline.some(
    (item) => item.kind === "thinking" && item.active,
  );
  const atMessageLimit = draft.length >= chatMessageLimit;
  return (
    <main className="conversation chat-workspace" aria-label="Conversation">
        <div className="chat-scroll" aria-busy={active}>
          {loadState === "loading" ? (
            <div className="editor-message">Loading durable conversation history…</div>
          ) : loadState === "error" ? (
            <div className="editor-message error-card" role="alert">
              <p>{loadError}</p>
              <button type="button" onClick={() => void replay(0, true)}>
                Retry replay
              </button>
            </div>
          ) : events.length === 0 && !sending && !active ? (
            <div className="conversation-canvas chat-empty">
              <div className="welcome-mark" aria-hidden="true">
                M
              </div>
              <p className="welcome-kicker">Start with the song, not the settings</p>
              <h3>What do you want to make?</h3>
              <p>
                Describe an idea, paste lyrics you have rights to use, or ask for a revision.
                Every consequential change still lands in immutable project history.
              </p>
            </div>
          ) : (
            <div className="chat-events">
              {timeline.map((item) => {
                if (item.kind === "message") {
                  return (
                    <ChatMessageCard
                      key={`${item.event.conversation_id}-${item.event.sequence}`}
                      event={item.event}
                    />
                  );
                }
                return (
                  <ThinkingPanel key={item.key} events={item.events} active={item.active} />
                );
              })}
              {(sending || active) && !activeThinkingVisible ? (
                <ThinkingPanel events={[]} active />
              ) : null}
              {generationOverview === null ? null : (
                <GenerationChatActions
                  overview={generationOverview}
                  jobs={generationJobs}
                  busyBackend={generationBusyBackend}
                  disabled={active || sending}
                  onGenerate={(candidate) => void approveAndGenerate(candidate)}
                  onOpenGeneration={onOpenGeneration}
                />
              )}
              <div ref={endMarker} />
            </div>
          )}
        </div>
        <form className="chat-composer" onSubmit={submit}>
          <label htmlFor={`composer-${project.id}`}>Message the studio agent</label>
          <div className="chat-composer-shell">
            <textarea
              ref={composer}
              id={`composer-${project.id}`}
              value={draft}
              maxLength={chatMessageLimit}
              rows={1}
              placeholder="Write a wistful Vietnamese duet with a brighter final chorus…"
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={composerShortcut}
            />
            {sending || active ? (
              <button
                type="button"
                className="composer-action stop"
                aria-label="Stop response"
                title="Stop response"
                disabled={sending || conversation?.cancel_requested === true}
                onClick={() => void cancel()}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <rect x="7" y="7" width="10" height="10" rx="1" />
                </svg>
              </button>
            ) : (
              <button
                type="submit"
                className="composer-action send"
                aria-label="Send message"
                title="Send message"
                disabled={sending || atMessageLimit || draft.trim().length === 0}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M5 12h13M13 6l6 6-6 6" />
                </svg>
              </button>
            )}
          </div>
          <div className="composer-footer">
            {atMessageLimit ? (
              <span className="composer-limit" role="alert">
                Maximum 8,000 characters reached. Shorten the message to send.
              </span>
            ) : (
              <span>Enter to send · Shift+Enter for a new line</span>
            )}
          </div>
        </form>
    </main>
  );
}

const activeJobStates = new Set(["queued", "running"]);
const retryableJobStates = new Set(["failed", "cancelled", "dead_lettered"]);

function generationRequestProject(job: Job): string | null {
  const request = job.payload.generation_request;
  if (typeof request !== "object" || request === null || Array.isArray(request)) return null;
  return typeof request.project_id === "string" ? request.project_id : null;
}

function requestText(candidate: GenerationCandidate, key: string): string {
  const value = candidate.request[key];
  return typeof value === "string" || typeof value === "number" ? String(value) : "Unavailable";
}

function candidateTakes(candidate: GenerationCandidate): JsonObject[] {
  const value = candidate.request.takes;
  if (!Array.isArray(value)) return [];
  return value.filter(
    (item): item is JsonObject => typeof item === "object" && item !== null && !Array.isArray(item),
  );
}

function eventSummary(event: JobEvent): string {
  const stage = event.payload.stage;
  const progress = event.payload.progress;
  if (typeof stage === "string" && typeof progress === "number") {
    return `${stage.replaceAll("_", " ")} · ${Math.round(progress * 100)}%`;
  }
  if (typeof stage === "string") return stage.replaceAll("_", " ");
  return event.event_type.replaceAll(".", " · ");
}

function jobStateLabel(job: Job): string {
  if (job.cancel_requested && job.state === "running") return "Cancelling";
  return job.state.replaceAll("_", " ");
}

function GenerationStudio({
  project,
  announce,
  onOpenDocuments,
}: {
  project: Project;
  announce: (message: string) => void;
  onOpenDocuments: () => void;
}) {
  const [loadState, setLoadState] = useState<LoadState>("loading");
  const [overview, setOverview] = useState<GenerationOverview | null>(null);
  const [candidateId, setCandidateId] = useState<string | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [events, setEvents] = useState<JobEvent[]>([]);
  const [runner, setRunner] = useState<RunnerSnapshot | null>(null);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const loadSequence = useRef(0);

  async function allJobs(): Promise<Job[]> {
    const collected: Job[] = [];
    let cursor: string | undefined;
    do {
      const page = await studioApi.jobs(20, cursor);
      collected.push(...page.items);
      cursor = page.next_cursor ?? undefined;
    } while (cursor !== undefined);
    return collected.filter(
      (job) => job.kind === "music.generate" && generationRequestProject(job) === project.id,
    );
  }

  async function replayJob(jobId: string): Promise<{ job: Job; events: JobEvent[] }> {
    const received: JobEvent[] = [];
    let after = "0";
    let job: Job | null = null;
    while (true) {
      const page = await studioApi.jobEvents(jobId, after, 50);
      job = page.job;
      received.push(...page.items);
      if (page.next_cursor === null) break;
      after = page.next_cursor;
    }
    if (job === null) throw new Error("Job replay returned no snapshot");
    return { job, events: received };
  }

  async function load(preferredJobId: string | null = selectedJobId): Promise<void> {
    const sequence = loadSequence.current + 1;
    loadSequence.current = sequence;
    try {
      const [nextOverview, nextJobs, nextRunner] = await Promise.all([
        studioApi.generation(project.id),
        allJobs(),
        studioApi.runner(),
      ]);
      if (loadSequence.current !== sequence) return;
      const nextCandidateId =
        nextOverview.candidates.find((item) => item.backend_id === candidateId)?.backend_id ??
        nextOverview.candidates[0]?.backend_id ??
        null;
      const selected =
        nextJobs.find((job) => job.id === preferredJobId) ?? nextJobs.at(-1) ?? null;
      let nextEvents: JobEvent[] = [];
      let selectedSnapshot = selected;
      if (selected !== null) {
        const replayed = await replayJob(selected.id);
        if (loadSequence.current !== sequence) return;
        selectedSnapshot = replayed.job;
        nextEvents = replayed.events;
      }
      setOverview(nextOverview);
      setCandidateId(nextCandidateId);
      setJobs(
        nextJobs.map((job) => (job.id === selectedSnapshot?.id ? selectedSnapshot : job)),
      );
      setSelectedJobId(selectedSnapshot?.id ?? null);
      setEvents(nextEvents);
      setRunner(nextRunner);
      setLoadError(null);
      setLoadState("ready");
    } catch (error) {
      if (loadSequence.current !== sequence) return;
      const message = readableError(error);
      setLoadError(message);
      setLoadState("error");
      announce(message);
    }
  }

  useEffect(() => {
    setLoadState("loading");
    setOverview(null);
    setJobs([]);
    setEvents([]);
    setSelectedJobId(null);
    void load(null);
    return () => {
      loadSequence.current += 1;
    };
  }, [project.id]);

  const hasActiveWork = jobs.some((job) => activeJobStates.has(job.state));
  useEffect(() => {
    if (!hasActiveWork) return;
    const timer = window.setInterval(() => {
      void load(selectedJobId);
    }, 800);
    return () => window.clearInterval(timer);
  }, [hasActiveWork, project.id, selectedJobId]);

  const candidate =
    overview?.candidates.find((item) => item.backend_id === candidateId) ?? null;
  const selectedJob = jobs.find((job) => job.id === selectedJobId) ?? null;
  const approvalJob =
    candidate?.approval === null || candidate?.approval === undefined
      ? null
      : jobs.find((job) => job.payload.approval_id === candidate.approval?.approval_id) ?? null;

  async function mutate(action: () => Promise<unknown>, success: string) {
    setBusy(true);
    try {
      await action();
      announce(success);
      await load(selectedJobId);
    } catch (error) {
      announce(readableError(error));
    } finally {
      setBusy(false);
    }
  }

  function proposeApproval() {
    if (candidate === null) return;
    void mutate(
      () =>
        studioApi.proposeGenerationApproval(
          project.id,
          candidate.backend_id,
          candidate.request_checksum,
        ),
      "Exact generation approval created for review.",
    );
  }

  function decideApproval(approved: boolean) {
    if (candidate?.approval === null || candidate?.approval === undefined) return;
    void mutate(
      () =>
        studioApi.decideGenerationApproval(
          project.id,
          candidate.approval!.approval_id,
          candidate.backend_id,
          candidate.request_checksum,
          approved,
        ),
      approved ? "Exact generation contract approved." : "Generation contract rejected.",
    );
  }

  function submitGeneration() {
    if (candidate?.approval?.decision !== "approved") return;
    setBusy(true);
    studioApi
      .submitGeneration(
        project.id,
        candidate.approval.approval_id,
        candidate.backend_id,
        candidate.request_checksum,
      )
      .then(async (job) => {
        setSelectedJobId(job.id);
        announce("Generation entered the durable GPU queue.");
        await load(job.id);
      })
      .catch((error: unknown) => announce(readableError(error)))
      .finally(() => setBusy(false));
  }

  function cancelSelectedJob() {
    if (selectedJob === null) return;
    void mutate(
      () => studioApi.cancelJob(selectedJob.id),
      "Cancellation requested for the selected generation job.",
    );
  }

  function retrySelectedJob() {
    if (selectedJob === null) return;
    setBusy(true);
    studioApi
      .retryJob(selectedJob.id)
      .then(async (job) => {
        setSelectedJobId(job.id);
        announce("A single idempotent retry entered the durable queue.");
        await load(job.id);
      })
      .catch((error: unknown) => announce(readableError(error)))
      .finally(() => setBusy(false));
  }

  if (loadState === "loading") {
    return (
      <>
        <main className="conversation generation-workspace" aria-labelledby="generation-heading">
          <div className="editor-message">Loading current generation contract…</div>
        </main>
        <aside className="inspector generation-queue" aria-label="Generation queue" />
      </>
    );
  }

  if (loadState === "error") {
    return (
      <>
        <main className="conversation generation-workspace" aria-labelledby="generation-heading">
          <div className="editor-message error-card" role="alert">
            <p>{loadError}</p>
            <button type="button" onClick={() => void load(null)}>
              Retry generation review
            </button>
          </div>
        </main>
        <aside className="inspector generation-queue" aria-label="Generation queue" />
      </>
    );
  }

  return (
    <>
      <main className="conversation generation-workspace" aria-labelledby="generation-heading">
        <div className="panel-heading conversation-heading">
          <div>
            <p className="eyebrow">Exact contract review</p>
            <h2 id="generation-heading">{project.title} · Generate</h2>
          </div>
          <span className="status-chip">
            {candidate?.approval?.decision === "approved"
              ? "Approved"
              : candidate?.approval?.decision === "pending"
                ? "Needs your decision"
                : candidate?.approval?.decision === "rejected"
                  ? "Declined"
                  : "Ready to review"}
          </span>
        </div>
        <div className="generation-scroll">
          {overview === null ? null : (
            <section className="contract-card" aria-labelledby="contract-heading">
              <div className="contract-heading">
                <div>
                  <p className="eyebrow">Current song plan</p>
                  <h3 id="contract-heading">Immutable generation contract</h3>
                </div>
                <button type="button" className="secondary-button" onClick={onOpenDocuments}>
                  Review documents
                </button>
              </div>
              <p>
                The current Brief, Blueprint, Lyrics, and Generation Plan are frozen together
                when you generate.
              </p>
              <p className="field-note">
                The service verifies every saved source and rejects stale changes automatically.
              </p>
            </section>
          )}

          {overview?.candidates.length === 0 ? (
            <section className="notice-card error-card" role="alert">
              <span>No verified backend supports this language, duration, and vocal mode.</span>
            </section>
          ) : (
            <section aria-labelledby="backend-heading">
              <div className="section-heading">
                <div>
                  <p className="eyebrow">No silent fallback</p>
                  <h3 id="backend-heading">Choose the exact backend pin</h3>
                </div>
              </div>
              <div className="backend-options">
                {overview?.candidates.map((item) => (
                  <button
                    key={item.backend_id}
                    type="button"
                    className={item.backend_id === candidateId ? "backend-card selected" : "backend-card"}
                    aria-pressed={item.backend_id === candidateId}
                    onClick={() => setCandidateId(item.backend_id)}
                  >
                    <span>{backendDisplayName(item.backend_id)}</span>
                    <small>{item.release_status.replaceAll("_", " ")}</small>
                    <p>{item.note}</p>
                  </button>
                ))}
              </div>
            </section>
          )}

          {candidate !== null ? (
            <section className="request-review" aria-labelledby="request-heading">
              <div className="section-heading">
                <div>
                  <p className="eyebrow">What will run</p>
                  <h3 id="request-heading">Request, settings, and seeds</h3>
                </div>
              </div>
              <dl className="request-facts">
                <div><dt>Operation</dt><dd>{requestText(candidate, "operation")}</dd></div>
                <div><dt>Language</dt><dd>{requestText(candidate, "language")}</dd></div>
                <div><dt>Mode</dt><dd>{requestText(candidate, "vocal_mode")}</dd></div>
                <div><dt>Duration</dt><dd>{requestText(candidate, "duration_seconds")} seconds</dd></div>
                <div><dt>Engine</dt><dd>{backendDisplayName(candidate.backend_id)}</dd></div>
                <div><dt>Safety</dt><dd>Version, license, and sources verified</dd></div>
              </dl>
              <ol className="take-plan">
                {candidateTakes(candidate).map((take, index) => (
                  <li key={String(take.take_id ?? index)}>
                    <span>{String(take.label ?? `Take ${index + 1}`)}</span>
                    <code>seed {String(take.seed ?? "unavailable")}</code>
                  </li>
                ))}
              </ol>
              <section className={`approval-panel ${candidate.approval?.decision ?? "unrequested"}`} aria-labelledby="approval-heading">
                <div>
                  <p className="eyebrow">Explicit GPU authority</p>
                  <h4 id="approval-heading">
                    {candidate.approval === null
                      ? "Prepare this generation"
                      : candidate.approval.decision === "approved"
                        ? "Ready to enter the queue"
                        : candidate.approval.decision === "pending"
                          ? "Waiting for your decision"
                          : "Generation declined"}
                  </h4>
                  <p>
                    An explicit chat generate command or this exact control may authorize the
                    action. The service binds your decision to the current engine, sources,
                    settings, and seeds, then rejects it if anything changes.
                  </p>
                </div>
                <div className="button-row">
                  {candidate.approval === null || candidate.approval.decision === "rejected" ? (
                    <button type="button" disabled={busy} onClick={proposeApproval}>
                      {candidate.approval?.decision === "rejected" ? "Prepare again" : "Prepare generation"}
                    </button>
                  ) : null}
                  {candidate.approval?.decision === "pending" ? (
                    <>
                      <button type="button" disabled={busy} onClick={() => decideApproval(true)}>
                        Approve and continue
                      </button>
                      <button type="button" className="secondary-button" disabled={busy} onClick={() => decideApproval(false)}>
                        Reject
                      </button>
                    </>
                  ) : null}
                  {candidate.approval?.decision === "approved" ? (
                    <button type="button" disabled={busy || approvalJob !== null} onClick={submitGeneration}>
                      {approvalJob === null ? "Submit generation" : "Generation submitted"}
                    </button>
                  ) : null}
                </div>
              </section>
            </section>
          ) : null}
        </div>
      </main>

      <aside className="inspector generation-queue" aria-labelledby="queue-heading">
        <div className="panel-heading">
          <div>
            <p className="eyebrow">Durable execution</p>
            <h2 id="queue-heading">Queue & runner</h2>
          </div>
          <span className="status-chip">{runner?.state ?? "Unknown"}</span>
        </div>
        <dl className="runner-facts">
          <div><dt>Execution</dt><dd>Managed studio runner</dd></div>
          <div><dt>Worker</dt><dd>{runner?.worker_mode === "disabled" ? "Paused" : "Available"}</dd></div>
          <div><dt>Concurrency</dt><dd>{runner?.max_concurrency ?? 1}</dd></div>
        </dl>
        {jobs.length === 0 ? (
          <div className="empty-state compact">
            <p>No generation jobs yet.</p>
            <span>Approved work will appear here and survive refresh.</span>
          </div>
        ) : (
          <ol className="job-list">
            {jobs.map((job) => (
              <li key={job.id}>
                <button
                  type="button"
                  className={job.id === selectedJobId ? "job-button selected" : "job-button"}
                  aria-current={job.id === selectedJobId ? "true" : undefined}
                  onClick={() => {
                    setSelectedJobId(job.id);
                    void load(job.id);
                  }}
                >
                  <span>{jobStateLabel(job)}</span>
                  <small>
                    {job.queue_position === null ? `attempt ${job.attempt_count}` : `queue #${job.queue_position}`}
                  </small>
                </button>
              </li>
            ))}
          </ol>
        )}
        {selectedJob !== null ? (
          <section className="job-detail" aria-labelledby="job-detail-heading">
            <h3 id="job-detail-heading">Selected job</h3>
            <dl className="job-facts">
              <div><dt>State</dt><dd>{jobStateLabel(selectedJob)}</dd></div>
              <div><dt>Attempts</dt><dd>{selectedJob.attempt_count} / {selectedJob.max_attempts}</dd></div>
              <div><dt>Queue</dt><dd>{selectedJob.queue_position ?? "Not queued"}</dd></div>
            </dl>
            {selectedJob.error !== null ? <p className="job-error" role="alert">{selectedJob.error}</p> : null}
            <div className="button-row">
              <button
                type="button"
                className="secondary-button"
                disabled={busy || !activeJobStates.has(selectedJob.state) || selectedJob.cancel_requested}
                onClick={cancelSelectedJob}
              >
                {selectedJob.cancel_requested ? "Cancellation requested" : "Cancel job"}
              </button>
              <button
                type="button"
                disabled={busy || !retryableJobStates.has(selectedJob.state)}
                onClick={retrySelectedJob}
              >
                Retry once
              </button>
            </div>
            <h4>Durable progress</h4>
            <ol className="event-timeline" aria-live="polite">
              {events.map((event) => (
                <li key={event.sequence}>
                  <span>{eventSummary(event)}</span>
                  <small>attempt {event.attempt_number}</small>
                </li>
              ))}
            </ol>
          </section>
        ) : null}
      </aside>
    </>
  );
}

const editOperations: { value: AudioEditOperation; label: string }[] = [
  { value: "regenerate_section", label: "Regenerate selected section" },
  { value: "repaint", label: "Repaint selected range" },
  { value: "extend", label: "Extend from the source boundary" },
  { value: "reference", label: "Guide selected range from another take" },
];

function iterationRequestProject(job: Job): string | null {
  const request = job.payload.iteration_request;
  if (typeof request !== "object" || request === null || Array.isArray(request)) return null;
  return typeof request.project_id === "string" ? request.project_id : null;
}

function manifestRms(take: ProjectTake | null): number | null {
  const audio = take?.manifest.audio;
  if (typeof audio !== "object" || audio === null || Array.isArray(audio)) return null;
  return typeof audio.rms_dbfs === "number" ? audio.rms_dbfs : null;
}

function takeDisplayName(takes: readonly ProjectTake[], takeId: string | null): string {
  const index = takes.findIndex((take) => take.id === takeId);
  return index < 0 ? "Take" : `Take ${index + 1}`;
}

function IterationStudio({
  project,
  announce,
  onOpenGeneration,
}: {
  project: Project;
  announce: (message: string) => void;
  onOpenGeneration: () => void;
}) {
  const [loadState, setLoadState] = useState<LoadState>("loading");
  const [takes, setTakes] = useState<ProjectTake[]>([]);
  const [sourceTakeId, setSourceTakeId] = useState<string | null>(null);
  const [referenceTakeId, setReferenceTakeId] = useState<string | null>(null);
  const [context, setContext] = useState<TakeEditContext | null>(null);
  const [operation, setOperation] = useState<AudioEditOperation>("regenerate_section");
  const [startSeconds, setStartSeconds] = useState(0);
  const [endSeconds, setEndSeconds] = useState(1);
  const [sectionId, setSectionId] = useState<string | null>(null);
  const [instruction, setInstruction] = useState("Make this section brighter and more energetic.");
  const [seed, setSeed] = useState(90210);
  const [candidate, setCandidate] = useState<IterationCandidate | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [events, setEvents] = useState<JobEvent[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const loadSequence = useRef(0);

  function input(): IterationReviewInput {
    return {
      requested_operation: operation,
      start_seconds: startSeconds,
      end_seconds: endSeconds,
      section_id: sectionId,
      instruction,
      seed,
      reference_take_id: operation === "reference" ? referenceTakeId : null,
    };
  }

  async function iterationJobs(): Promise<Job[]> {
    const collected: Job[] = [];
    let cursor: string | undefined;
    do {
      const page = await studioApi.jobs(20, cursor);
      collected.push(...page.items);
      cursor = page.next_cursor ?? undefined;
    } while (cursor !== undefined);
    return collected.filter(
      (job) => job.kind === "music.iterate" && iterationRequestProject(job) === project.id,
    );
  }

  async function replay(jobId: string): Promise<{ job: Job; events: JobEvent[] }> {
    const received: JobEvent[] = [];
    let after = "0";
    let snapshot: Job | null = null;
    while (true) {
      const page = await studioApi.jobEvents(jobId, after, 50);
      snapshot = page.job;
      received.push(...page.items);
      if (page.next_cursor === null) break;
      after = page.next_cursor;
    }
    if (snapshot === null) throw new Error("Iteration replay returned no snapshot");
    return { job: snapshot, events: received };
  }

  async function load(preferredJobId: string | null = selectedJobId): Promise<void> {
    const sequence = loadSequence.current + 1;
    loadSequence.current = sequence;
    try {
      const [nextTakes, nextJobs] = await Promise.all([
        studioApi.allTakes(project.id),
        iterationJobs(),
      ]);
      if (sequence !== loadSequence.current) return;
      const sourceId = nextTakes.some((take) => take.id === sourceTakeId)
        ? sourceTakeId
        : nextTakes.find((take) => take.parent_take_id === null)?.id ?? nextTakes[0]?.id ?? null;
      const selected =
        nextJobs.find((job) => job.id === preferredJobId) ?? nextJobs.at(-1) ?? null;
      let selectedSnapshot = selected;
      let nextEvents: JobEvent[] = [];
      if (selected !== null) {
        const replayed = await replay(selected.id);
        selectedSnapshot = replayed.job;
        nextEvents = replayed.events;
      }
      setTakes(nextTakes);
      setSourceTakeId(sourceId);
      setReferenceTakeId((current) =>
        nextTakes.some((take) => take.id === current && take.id !== sourceId)
          ? current
          : nextTakes.find((take) => take.id !== sourceId)?.id ?? null,
      );
      setJobs(nextJobs.map((job) => (job.id === selectedSnapshot?.id ? selectedSnapshot : job)));
      setSelectedJobId(selectedSnapshot?.id ?? null);
      setEvents(nextEvents);
      setError(null);
      setLoadState("ready");
    } catch (failure) {
      const message = readableError(failure);
      setError(message);
      setLoadState("error");
      announce(message);
    }
  }

  useEffect(() => {
    setLoadState("loading");
    setTakes([]);
    setCandidate(null);
    setContext(null);
    void load(null);
    return () => {
      loadSequence.current += 1;
    };
  }, [project.id]);

  useEffect(() => {
    if (sourceTakeId === null) {
      setContext(null);
      return;
    }
    let active = true;
    studioApi
      .takeEditContext(project.id, sourceTakeId)
      .then((next) => {
        if (!active) return;
        setContext(next);
        const preferred =
          next.timeline.sections.find((section) => section.name.toLowerCase().includes("chorus")) ??
          next.timeline.sections[0];
        if (preferred !== undefined) {
          setStartSeconds(preferred.start_seconds);
          setEndSeconds(preferred.end_seconds);
          setSectionId(preferred.section_id);
        }
        setCandidate(null);
      })
      .catch((failure: unknown) => {
        if (!active) return;
        const message = readableError(failure);
        setError(message);
        announce(message);
      });
    return () => {
      active = false;
    };
  }, [project.id, sourceTakeId]);

  const hasActiveWork = jobs.some((job) => activeJobStates.has(job.state));
  useEffect(() => {
    if (!hasActiveWork) return;
    const timer = window.setInterval(() => void load(selectedJobId), 800);
    return () => window.clearInterval(timer);
  }, [hasActiveWork, project.id, selectedJobId]);

  const selectedJob = jobs.find((job) => job.id === selectedJobId) ?? null;
  const sourceTake = takes.find((take) => take.id === sourceTakeId) ?? null;
  const derivedTakes = sourceTakeId === null
    ? []
    : takes.filter((take) => take.root_take_id === (sourceTake?.root_take_id ?? sourceTakeId));

  async function review() {
    if (sourceTakeId === null) return;
    setBusy(true);
    try {
      const next = await studioApi.reviewIteration(project.id, sourceTakeId, input());
      setCandidate(next);
      setError(null);
      announce(
        next.plan.execution_mode === "local_edit"
          ? `Focused ${next.plan.executed_operation?.replaceAll("_", " ")} review ready.`
          : "This backend requires a separately reviewed whole-song generation.",
      );
    } catch (failure) {
      const message = readableError(failure);
      setError(message);
      announce(message);
    } finally {
      setBusy(false);
    }
  }

  async function mutate(action: () => Promise<unknown>, success: string) {
    setBusy(true);
    try {
      await action();
      announce(success);
      await review();
    } catch (failure) {
      const message = readableError(failure);
      setError(message);
      announce(message);
      setBusy(false);
    }
  }

  function requestApproval() {
    if (sourceTakeId === null || candidate?.request_checksum === null || candidate === null) return;
    void mutate(
      () =>
        studioApi.proposeIterationApproval(
          project.id,
          sourceTakeId,
          input(),
          candidate.request_checksum!,
        ),
      "Exact focused-edit approval created.",
    );
  }

  function decideApproval(approved: boolean) {
    if (
      sourceTakeId === null ||
      candidate?.request_checksum === null ||
      candidate?.approval === null ||
      candidate === null
    ) return;
    void mutate(
      () =>
        studioApi.decideIterationApproval(
          project.id,
          sourceTakeId,
          candidate.approval!.approval_id,
          input(),
          candidate.request_checksum!,
          approved,
        ),
      approved ? "Focused edit approved." : "Focused edit rejected.",
    );
  }

  async function submit() {
    if (
      sourceTakeId === null ||
      candidate?.request_checksum === null ||
      candidate?.approval?.decision !== "approved"
    ) return;
    setBusy(true);
    try {
      const job = await studioApi.submitIteration(
        project.id,
        sourceTakeId,
        candidate.approval.approval_id,
        input(),
        candidate.request_checksum,
      );
      setSelectedJobId(job.id);
      announce("Focused edit entered the durable queue.");
      await load(job.id);
    } catch (failure) {
      announce(readableError(failure));
    } finally {
      setBusy(false);
    }
  }

  async function exportItem(
    takeId: string,
    format: "wav" | "flac" | "mp3" | "manifest" | "lrc" | "vtt",
  ) {
    try {
      const exported = await studioApi.exportTake(project.id, takeId, format);
      const url = URL.createObjectURL(exported.blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = exported.filename;
      anchor.click();
      URL.revokeObjectURL(url);
      announce(`${exported.filename} exported and verified.`);
    } catch (failure) {
      announce(readableError(failure));
    }
  }

  if (loadState === "loading") {
    return <><main className="conversation iteration-workspace"><div className="editor-message">Loading immutable take lineage…</div></main><aside className="inspector" /></>;
  }

  return (
    <>
      <main className="conversation iteration-workspace" aria-labelledby="iteration-heading">
        <div className="panel-heading conversation-heading">
          <div>
            <p className="eyebrow">Non-destructive repair</p>
            <h2 id="iteration-heading">{project.title} · Iterate</h2>
          </div>
          <span className="status-chip">
            {context === null ? "No source" : backendDisplayName(context.backend_id)}
          </span>
        </div>
        <div className="iteration-scroll">
          {error !== null ? <p className="inline-error" role="alert">{error}</p> : null}
          {takes.length === 0 ? (
            <section className="empty-state">
              <h3>Generate a source take first</h3>
              <p>Focused repair always begins from an immutable published take.</p>
              <button type="button" onClick={onOpenGeneration}>Open Generate</button>
            </section>
          ) : (
            <>
              <section className="iteration-source-card" aria-labelledby="source-heading">
                <div className="section-heading"><div><p className="eyebrow">Immutable source</p><h3 id="source-heading">Choose the take to preserve</h3></div></div>
                <label>Source take
                  <select value={sourceTakeId ?? ""} onChange={(event) => setSourceTakeId(event.target.value)}>
                    {takes.map((take) => <option key={take.id} value={take.id}>{takeDisplayName(takes, take.id)} · version {take.lineage_depth + 1}</option>)}
                  </select>
                </label>
                <dl className="request-facts compact-facts">
                  <div><dt>Source</dt><dd>{takeDisplayName(takes, sourceTakeId)}</dd></div>
                  <div><dt>Version</dt><dd>{(sourceTake?.lineage_depth ?? 0) + 1}</dd></div>
                  <div><dt>Engine</dt><dd>{context === null ? "Loading" : backendDisplayName(context.backend_id)}</dd></div>
                </dl>
              </section>

              {context !== null ? (
                <section className="timeline-card" aria-labelledby="timeline-heading">
                  <div className="section-heading"><div><p className="eyebrow">Waveform & source revisions</p><h3 id="timeline-heading">Select the smallest range</h3></div></div>
                  <div className="waveform" role="img" aria-label={`Waveform for ${takeDisplayName(takes, sourceTakeId)}`}>
                    {context.waveform_peaks.map((peak, index) => (
                      <span key={index} style={{ height: `${Math.max(8, peak * 100)}%` }} />
                    ))}
                  </div>
                  <div className="section-range-buttons" aria-label="Timeline sections">
                    {context.timeline.sections.map((section) => (
                      <button
                        key={section.section_id}
                        type="button"
                        aria-pressed={sectionId === section.section_id}
                        onClick={() => {
                          setSectionId(section.section_id);
                          setStartSeconds(section.start_seconds);
                          setEndSeconds(section.end_seconds);
                          setCandidate(null);
                        }}
                      >
                        <span>{section.name}</span>
                        <small>{section.start_seconds.toFixed(1)}–{section.end_seconds.toFixed(1)}s</small>
                      </button>
                    ))}
                  </div>
                  <div className="range-inputs">
                    <label>Start seconds<input type="number" min={0} max={context.timeline.duration_seconds} step="0.1" value={startSeconds} onChange={(event) => { setStartSeconds(Number(event.target.value)); setSectionId(null); setCandidate(null); }} /></label>
                    <label>End seconds<input type="number" min={0.1} max={operation === "extend" ? context.timeline.duration_seconds + 30 : context.timeline.duration_seconds} step="0.1" value={endSeconds} onChange={(event) => { setEndSeconds(Number(event.target.value)); setSectionId(null); setCandidate(null); }} /></label>
                  </div>
                </section>
              ) : null}

              <section className="iteration-contract-card" aria-labelledby="repair-heading">
                <div className="section-heading"><div><p className="eyebrow">Capability negotiation</p><h3 id="repair-heading">Review the repair route</h3></div></div>
                <label>Requested operation
                  <select value={operation} onChange={(event) => { const next = event.target.value as AudioEditOperation; setOperation(next); if (next === "extend" && context !== null) { setStartSeconds(context.timeline.duration_seconds); setEndSeconds(context.timeline.duration_seconds + 4); setSectionId(null); } setCandidate(null); }}>
                    {editOperations.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                  </select>
                </label>
                {operation === "reference" ? (
                  <label>Reference take
                    <select value={referenceTakeId ?? ""} onChange={(event) => { setReferenceTakeId(event.target.value); setCandidate(null); }}>
                      {takes.filter((take) => take.id !== sourceTakeId).map((take) => <option key={take.id} value={take.id}>{takeDisplayName(takes, take.id)}</option>)}
                    </select>
                  </label>
                ) : null}
                <label>Edit instruction<textarea rows={3} maxLength={2000} value={instruction} onChange={(event) => { setInstruction(event.target.value); setCandidate(null); }} /></label>
                <label>Seed<input type="number" min={0} value={seed} onChange={(event) => { setSeed(Number(event.target.value)); setCandidate(null); }} /></label>
                <div className="guardrail iteration-disclosure">
                  <strong>{context?.local_edit_available ? "Capabilities declared" : "Whole-song generation required"}</strong>
                  <p>{context?.fallback_message}</p>
                </div>
                <button type="button" disabled={busy || instruction.trim().length === 0} onClick={() => void review()}>Review exact edit</button>
              </section>

              {candidate !== null ? (
                <section className={`iteration-review ${candidate.plan.execution_mode}`} aria-labelledby="iteration-review-heading">
                  <div><p className="eyebrow">Smallest-operation planner</p><h3 id="iteration-review-heading">{candidate.plan.executed_operation?.replaceAll("_", " ") ?? "Whole-song generation required"}</h3><p>{candidate.plan.explanation}</p></div>
                  {candidate.plan.execution_mode === "full_generation_required" ? <button type="button" onClick={onOpenGeneration}>Review whole-song generation</button> : (
                    <div className="button-row">
                      {candidate.approval === null || candidate.approval.decision === "rejected" ? <button type="button" disabled={busy} onClick={requestApproval}>Request exact approval</button> : null}
                      {candidate.approval?.decision === "pending" ? <><button type="button" disabled={busy} onClick={() => decideApproval(true)}>Approve focused edit</button><button type="button" className="secondary-button" disabled={busy} onClick={() => decideApproval(false)}>Reject</button></> : null}
                      {candidate.approval?.decision === "approved" ? <button type="button" disabled={busy || jobs.some((job) => job.payload.approval_id === candidate.approval?.approval_id)} onClick={() => void submit()}>Submit focused edit</button> : null}
                    </div>
                  )}
                </section>
              ) : null}

              <section className="lineage-card" aria-labelledby="lineage-heading">
                <div className="section-heading"><div><p className="eyebrow">Immutable history</p><h3 id="lineage-heading">Take lineage & exports</h3></div><button type="button" className="secondary-button" onClick={() => void load(selectedJobId)}>Refresh lineage</button></div>
                <ol className="lineage-list">
                  {derivedTakes.sort((a, b) => a.lineage_depth - b.lineage_depth).map((take) => (
                    <li key={take.id} style={{ marginInlineStart: `${take.lineage_depth * 1.25}rem` }}>
                      <div><strong>{takeDisplayName(takes, take.id)}</strong><span>{take.parent_take_id === null ? "Source" : `${take.requested_operation} → ${take.executed_operation}`}</span></div>
                      <div className="export-buttons" aria-label={`Exports for ${takeDisplayName(takes, take.id)}`}>
                        {(["wav", "flac", "mp3", "manifest"] as const).map((format) => <button key={format} type="button" className="text-button" onClick={() => void exportItem(take.id, format)}>{format.toUpperCase()}</button>)}
                        {context?.timeline.alignment.eligible ? (["lrc", "vtt"] as const).map((format) => <button key={format} type="button" className="text-button" onClick={() => void exportItem(take.id, format)}>{format.toUpperCase()}</button>) : null}
                      </div>
                    </li>
                  ))}
                </ol>
                {!context?.timeline.alignment.eligible ? <p className="field-note">LRC/VTT stay hidden because alignment confidence is below {context?.timeline.alignment.threshold ?? 0.92}.</p> : null}
              </section>
            </>
          )}
        </div>
      </main>
      <aside className="inspector iteration-queue" aria-labelledby="iteration-queue-heading">
        <div className="panel-heading"><div><p className="eyebrow">Durable execution</p><h2 id="iteration-queue-heading">Repair queue</h2></div><span className="status-chip">{selectedJob?.state ?? "Idle"}</span></div>
        {jobs.length === 0 ? <p>No focused-edit jobs yet.</p> : <ol className="job-list">{jobs.map((job) => <li key={job.id}><button type="button" className={job.id === selectedJobId ? "job-button selected" : "job-button"} onClick={() => { setSelectedJobId(job.id); void load(job.id); }}><span>{jobStateLabel(job)}</span><small>attempt {job.attempt_count}</small></button></li>)}</ol>}
        {selectedJob !== null ? <section className="job-detail"><dl className="job-facts"><div><dt>State</dt><dd>{jobStateLabel(selectedJob)}</dd></div><div><dt>Attempts</dt><dd>{selectedJob.attempt_count}</dd></div></dl><div className="button-row"><button type="button" className="secondary-button" disabled={!activeJobStates.has(selectedJob.state)} onClick={() => void studioApi.cancelJob(selectedJob.id).then(() => load(selectedJob.id))}>Cancel</button><button type="button" disabled={!retryableJobStates.has(selectedJob.state)} onClick={() => void studioApi.retryJob(selectedJob.id).then((job) => load(job.id))}>Retry</button></div><h3>Durable progress</h3><ol className="event-timeline">{events.map((event) => <li key={event.sequence}><span>{eventSummary(event)}</span></li>)}</ol></section> : null}
      </aside>
    </>
  );
}

function DocumentStudio({
  project,
  announce,
  reviewTarget,
  onDocumentStateChange,
}: {
  project: Project;
  announce: (message: string) => void;
  reviewTarget: RevisionReviewTarget | null;
  onDocumentStateChange: (state: DocumentState) => void;
}) {
  const [documentType, setDocumentType] = useState<DocumentType>(
    () => reviewTarget?.documentType ?? selectedDocumentFromUrl(),
  );
  const [loadState, setLoadState] = useState<DocumentLoadState>("loading");
  const [state, setState] = useState<DocumentState | null>(null);
  const [draft, setDraft] = useState<JsonObject | null>(null);
  const [baseRevisionId, setBaseRevisionId] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [recovered, setRecovered] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [reviewingConflict, setReviewingConflict] = useState(false);
  const [selectedRevision, setSelectedRevision] = useState<Revision | null>(null);
  const [reason, setReason] = useState("edit in web studio");
  const [busy, setBusy] = useState(false);
  const [reloadNonce, setReloadNonce] = useState(0);
  const loadSequence = useRef(0);

  useEffect(() => {
    const sequence = loadSequence.current + 1;
    loadSequence.current = sequence;
    setLoadState("loading");
    setState(null);
    setDraft(null);
    setSelectedRevision(null);
    setConflict(false);
    setReviewingConflict(false);
    const requestedRevisionId =
      reviewTarget?.documentType === documentType ? reviewTarget.revisionId : null;
    updateStudioUrl(project.id, documentType, "documents", requestedRevisionId);
    studioApi
      .document(project.id, documentType)
      .then((nextState) => {
        if (loadSequence.current !== sequence) return;
        const authoritative =
          nextState.working?.payload ?? defaultDocumentPayload(documentType);
        const stored = readDraft(project.id, documentType);
        setState(nextState);
        onDocumentStateChange(nextState);
        setBaseRevisionId(stored?.base_revision_id ?? nextState.working_revision_id);
        setDraft(stored?.payload ?? authoritative);
        const hasRecoveredDraft =
          stored !== null &&
          (!payloadEqual(stored.payload, authoritative) ||
            stored.base_revision_id !== nextState.working_revision_id);
        setDirty(hasRecoveredDraft);
        setRecovered(hasRecoveredDraft);
        setLoadState("ready");
        if (nextState.accepted !== null) {
          setSelectedRevision(nextState.accepted);
        } else if (nextState.working !== null) {
          setSelectedRevision(nextState.working);
        }
      })
      .catch((error: unknown) => {
        if (loadSequence.current !== sequence) return;
        setLoadState("error");
        announce(readableError(error));
      });
    return () => {
      loadSequence.current += 1;
    };
  }, [project.id, documentType, reloadNonce]);

  useEffect(() => {
    if (
      loadState !== "ready"
      || state === null
      || reviewTarget?.documentType !== documentType
    ) return;
    const revisionId = reviewTarget.revisionId;
    if (state.working?.id === revisionId) {
      setSelectedRevision(state.working);
      return;
    }
    if (state.accepted?.id === revisionId) {
      setSelectedRevision(state.accepted);
      return;
    }
    if (!state.history.some((revision) => revision.id === revisionId)) {
      announce("The requested revision is no longer available in this document.");
      return;
    }
    const sequence = loadSequence.current;
    setBusy(true);
    studioApi
      .revision(project.id, documentType, revisionId)
      .then((revision) => {
        if (loadSequence.current === sequence) setSelectedRevision(revision);
      })
      .catch((error: unknown) => {
        if (loadSequence.current === sequence) announce(readableError(error));
      })
      .finally(() => {
        if (loadSequence.current === sequence) setBusy(false);
      });
  }, [announce, documentType, loadState, project.id, reviewTarget, state]);

  useEffect(() => {
    if (loadState !== "ready") return;
    if (dirty && draft !== null) {
      writeDraft(project.id, documentType, {
        base_revision_id: baseRevisionId,
        payload: draft,
      });
    } else {
      writeDraft(project.id, documentType, null);
    }
  }, [baseRevisionId, dirty, documentType, draft, loadState, project.id]);

  function chooseDocument(nextType: DocumentType) {
    if (nextType === documentType) return;
    setDocumentType(nextType);
  }

  function changeDraft(next: JsonObject) {
    setDraft(next);
    setDirty(true);
    setRecovered(false);
  }

  function useAuthoritative(nextState = state) {
    if (nextState === null) return;
    setDraft(nextState.working?.payload ?? defaultDocumentPayload(documentType));
    setBaseRevisionId(nextState.working_revision_id);
    setDirty(false);
    setRecovered(false);
    setConflict(false);
    setReviewingConflict(false);
    writeDraft(project.id, documentType, null);
    announce(`${documentNames[documentType]} draft reset to the working revision.`);
  }

  async function save() {
    if (draft === null || documentType === "generation_plan") return;
    setBusy(true);
    try {
      const nextState = await studioApi.saveRevision(
        project.id,
        documentType,
        draft,
        baseRevisionId,
        reason.trim() || "edit in web studio",
      );
      setState(nextState);
      onDocumentStateChange(nextState);
      setDraft(nextState.working?.payload ?? draft);
      setBaseRevisionId(nextState.working_revision_id);
      setDirty(false);
      setRecovered(false);
      setConflict(false);
      setReviewingConflict(false);
      setSelectedRevision(nextState.working);
      writeDraft(project.id, documentType, null);
      announce(`${documentNames[documentType]} saved as a new revision.`);
    } catch (error) {
      if (error instanceof ApiError && error.code === "revision_conflict") {
        setConflict(true);
        announce("A newer working revision exists. Your draft is preserved for comparison.");
      } else {
        announce(readableError(error));
      }
    } finally {
      setBusy(false);
    }
  }

  async function compareLatest() {
    setBusy(true);
    try {
      const nextState = await studioApi.document(project.id, documentType);
      setState(nextState);
      onDocumentStateChange(nextState);
      setSelectedRevision(nextState.working);
      setConflict(false);
      setReviewingConflict(true);
      announce("Latest working revision loaded beside your preserved draft.");
    } catch (error) {
      announce(readableError(error));
    } finally {
      setBusy(false);
    }
  }

  function rebaseDraft() {
    if (state === null) return;
    setBaseRevisionId(state.working_revision_id);
    setReviewingConflict(false);
    setDirty(true);
    announce("Preserved draft is ready to save on top of the reviewed revision.");
  }

  async function selectRevision(revisionId: string) {
    if (state?.working?.id === revisionId) {
      setSelectedRevision(state.working);
      return;
    }
    if (state?.accepted?.id === revisionId) {
      setSelectedRevision(state.accepted);
      return;
    }
    setBusy(true);
    try {
      setSelectedRevision(await studioApi.revision(project.id, documentType, revisionId));
    } catch (error) {
      announce(readableError(error));
    } finally {
      setBusy(false);
    }
  }

  async function acceptRevision(revisionId: string) {
    if (state?.working_revision_id === null || state === null) return;
    setBusy(true);
    try {
      const nextState = await studioApi.acceptRevision(
        project.id,
        documentType,
        revisionId,
        state.working_revision_id,
      );
      setState(nextState);
      onDocumentStateChange(nextState);
      announce(`${documentNames[documentType]} revision accepted.`);
    } catch (error) {
      if (error instanceof ApiError && error.code === "revision_conflict") {
        setConflict(true);
      }
      announce(readableError(error));
    } finally {
      setBusy(false);
    }
  }

  async function restoreRevision(revisionId: string) {
    if (state === null || dirty) return;
    setBusy(true);
    try {
      const nextState = await studioApi.restoreRevision(
        project.id,
        documentType,
        revisionId,
        state.working_revision_id,
      );
      setState(nextState);
      onDocumentStateChange(nextState);
      setDraft(nextState.working?.payload ?? null);
      setBaseRevisionId(nextState.working_revision_id);
      setSelectedRevision(nextState.working);
      setDirty(false);
      announce(`${documentNames[documentType]} restored as a new revision.`);
    } catch (error) {
      if (error instanceof ApiError && error.code === "revision_conflict") {
        setConflict(true);
      }
      announce(readableError(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <main className="conversation document-workspace" aria-labelledby="document-heading">
        <div className="panel-heading conversation-heading">
          <div>
            <p className="eyebrow">Structured studio</p>
            <h2 id="document-heading">
              {project.title} · {documentNames[documentType]}
            </h2>
          </div>
          <span className="status-chip">
            {dirty ? "Unsaved draft" : state?.working_revision_id ? "Revision safe" : "New document"}
          </span>
        </div>
        <nav className="document-tabs" aria-label="Project documents">
          {documentTypes.map((item) => (
            <button
              key={item}
              type="button"
              aria-current={item === documentType ? "page" : undefined}
              className={item === documentType ? "selected" : ""}
              onClick={() => chooseDocument(item)}
            >
              {documentNames[item]}
            </button>
          ))}
        </nav>
        <div className="editor-scroll">
          {loadState === "loading" ? (
            <div className="editor-message">
              <p>Loading authoritative document history…</p>
            </div>
          ) : loadState === "error" ? (
            <div className="editor-message error-card">
              <p>The document could not be loaded.</p>
              <button type="button" onClick={() => setReloadNonce((value) => value + 1)}>
                Retry
              </button>
            </div>
          ) : draft === null ? (
            <div className="editor-message">
              <p>No generation plan has been compiled yet.</p>
              <span>The agent workflow will place its validated read-only plan here.</span>
            </div>
          ) : (
            <>
              <div className="document-meta">
                <span>{state?.working_revision_id === null ? "New document" : "Saved safely"}</span>
                <span>
                  {state?.working_revision_id !== null
                    && state?.working_revision_id === state?.accepted_revision_id
                    ? "Current version selected"
                    : "Working version available"}
                </span>
              </div>
              {recovered ? (
                <div className="notice-card">
                  <strong>Recovered this tab’s unsaved draft.</strong>
                  <span>It has not been written to the project service.</span>
                </div>
              ) : null}
              {conflict ? (
                <div className="notice-card conflict-card" role="alert">
                  <strong>A newer working revision exists.</strong>
                  <span>Your draft remains intact in this tab.</span>
                  <button type="button" disabled={busy} onClick={() => void compareLatest()}>
                    Compare with latest
                  </button>
                </div>
              ) : null}
              {reviewingConflict ? (
                <div className="notice-card conflict-card">
                  <strong>Review the latest revision against your preserved draft.</strong>
                  <span>Choose explicitly before another save attempt.</span>
                  <div className="button-row">
                    <button type="button" onClick={rebaseDraft}>
                      Keep my draft
                    </button>
                    <button
                      className="secondary-button"
                      type="button"
                      onClick={() => useAuthoritative()}
                    >
                      Use latest
                    </button>
                  </div>
                </div>
              ) : null}
              <DocumentPayloadEditor
                documentType={documentType}
                payload={draft}
                basePayload={state?.working?.payload ?? null}
                onChange={changeDraft}
              />
            </>
          )}
        </div>
        <div className="editor-actions">
          <label>
            Revision reason
            <input
              value={reason}
              maxLength={500}
              disabled={documentType === "generation_plan"}
              onChange={(event) => setReason(event.target.value)}
            />
          </label>
          <div className="button-row">
            <button
              type="button"
              disabled={
                busy ||
                !dirty ||
                draft === null ||
                conflict ||
                reviewingConflict ||
                documentType === "generation_plan"
              }
              onClick={() => void save()}
            >
              {busy ? "Working…" : "Save revision"}
            </button>
            <button
              className="secondary-button"
              type="button"
              disabled={busy || !dirty}
              onClick={() => useAuthoritative()}
            >
              Discard draft
            </button>
          </div>
        </div>
      </main>
      <RevisionInspector
        state={state}
        draft={draft}
        dirty={dirty}
        selectedRevision={selectedRevision}
        busy={busy}
        onSelectRevision={selectRevision}
        onAccept={acceptRevision}
        onRestore={restoreRevision}
      />
    </>
  );
}

function EmptyStudio() {
  return (
    <>
      <main className="conversation" aria-labelledby="conversation-heading">
        <div className="conversation-canvas">
          <div className="welcome-mark" aria-hidden="true">
            M
          </div>
          <p className="welcome-kicker">Agentic music, with receipts</p>
          <h2 id="conversation-heading">Create or import a project.</h2>
          <p>
            Structured briefs, blueprints, lyrics, locks, diffs, and approvals will stay
            attached to immutable service history.
          </p>
        </div>
      </main>
      <aside className="inspector">
        <div className="empty-state">
          <p>No project selected.</p>
          <span>The revision inspector will open with a project.</span>
        </div>
      </aside>
    </>
  );
}

function takeManifestText(take: ProjectTake, key: string, fallback = "Unavailable"): string {
  const value = take.manifest[key];
  if (typeof value === "string" || typeof value === "number") return String(value);
  if (Array.isArray(value) && value.every((item) => typeof item === "string")) {
    return value.join(", ");
  }
  return fallback;
}

function takeNestedText(
  take: ProjectTake,
  objectKey: string,
  key: string,
  fallback = "Unavailable",
): string {
  const nested = take.manifest[objectKey];
  if (typeof nested !== "object" || nested === null || Array.isArray(nested)) return fallback;
  const value = nested[key];
  return typeof value === "string" || typeof value === "number" || typeof value === "boolean"
    ? String(value)
    : fallback;
}

function AudioTake({
  take,
  label,
  audioBlobCache,
  matchedVolume = 1,
}: {
  take: ProjectTake;
  label: string;
  audioBlobCache: Map<string, Promise<Blob>>;
  matchedVolume?: number;
}) {
  const [audioUrl, setAudioUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement>(null);
  const headingId = useId();

  useEffect(() => {
    let active = true;
    let objectUrl: string | null = null;
    let audio = audioBlobCache.get(take.audio_artifact.id);
    if (audio === undefined) {
      audio = studioApi.artifactBlob(take.audio_artifact.id);
      audioBlobCache.set(take.audio_artifact.id, audio);
    }
    audio
      .then((blob) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        setAudioUrl(objectUrl);
        setError(null);
      })
      .catch((failure: unknown) => {
        if (audioBlobCache.get(take.audio_artifact.id) === audio) {
          audioBlobCache.delete(take.audio_artifact.id);
        }
        if (active) setError(readableError(failure));
      });
    return () => {
      active = false;
      if (objectUrl !== null) URL.revokeObjectURL(objectUrl);
    };
  }, [take.audio_artifact.id]);

  useEffect(() => {
    if (audioRef.current !== null) audioRef.current.volume = matchedVolume;
  }, [audioUrl, matchedVolume]);

  return (
    <article className="take-comparison-card" aria-labelledby={headingId}>
      <div className="take-card-heading">
        <div>
          <span className="comparison-label">{label}</span>
          <h3 id={headingId}>{take.parent_take_id === null ? "Original take" : "Derived take"}</h3>
        </div>
        <span className="status-chip">Seed {take.seed ?? "n/a"}</span>
      </div>
      {error !== null ? (
        <p className="inline-error" role="alert">
          {error}
        </p>
      ) : audioUrl === null ? (
        <p className="field-note">Preparing authorized audio…</p>
      ) : (
        <audio ref={audioRef} controls preload="metadata" src={audioUrl} aria-label={`${label} audio`} />
      )}
      <p className="field-note">Loudness match: {Math.round(matchedVolume * 100)}% · audition never mutates a take.</p>
      <dl className="take-manifest-grid">
        <div><dt>Engine</dt><dd>{backendDisplayName(takeManifestText(take, "backend"))}</dd></div>
        <div><dt>Licenses</dt><dd>{takeManifestText(take, "license_provenance")}</dd></div>
        <div><dt>Duration</dt><dd>{takeNestedText(take, "audio", "duration_seconds")} s</dd></div>
        <div><dt>Format</dt><dd>{takeNestedText(take, "audio", "sample_rate_hz")} Hz · {takeNestedText(take, "audio", "channels")} ch</dd></div>
        <div><dt>Provider</dt><dd>{takeNestedText(take, "environment", "provider")}</dd></div>
        <div><dt>Lineage</dt><dd>{take.parent_take_id === null ? "Root source" : "Derived safely"}</dd></div>
        <div><dt>Lineage depth</dt><dd>{take.lineage_depth}</dd></div>
      </dl>
      <details>
        <summary>Provenance details</summary>
        <pre className="event-payload">{JSON.stringify(safeSystemValue(take.manifest), null, 2)}</pre>
      </details>
    </article>
  );
}

function PlaybackDock({
  project,
  takeCache,
  audioBlobCache,
  announce,
  expanded,
  onToggle,
}: {
  project: Project | null;
  takeCache: Map<string, ProjectTake[]>;
  audioBlobCache: Map<string, Promise<Blob>>;
  announce: (message: string) => void;
  expanded: boolean;
  onToggle: () => void;
}) {
  const [takes, setTakes] = useState<ProjectTake[]>([]);
  const [loadState, setLoadState] = useState<LoadState>("loading");
  const [error, setError] = useState<string | null>(null);
  const [slotA, setSlotA] = useState<string | null>(null);
  const [slotB, setSlotB] = useState<string | null>(null);
  const toggleButtonRef = useRef<HTMLButtonElement>(null);
  const restoreToggleFocus = useRef(false);

  useEffect(() => {
    if (!restoreToggleFocus.current) return;
    restoreToggleFocus.current = false;
    toggleButtonRef.current?.focus();
  }, [expanded]);

  function togglePanel() {
    restoreToggleFocus.current = true;
    onToggle();
  }

  function applyTakes(next: ProjectTake[]) {
    setTakes(next);
    setSlotA((current) =>
      next.some((take) => take.id === current) ? current : next[0]?.id ?? null,
    );
    setSlotB((current) =>
      next.some((take) => take.id === current)
        ? current
        : next[1]?.id ?? next[0]?.id ?? null,
    );
    setError(null);
    setLoadState("ready");
  }

  async function load() {
    if (project === null) return;
    try {
      const next = await studioApi.allTakes(project.id);
      takeCache.set(project.id, next);
      applyTakes(next);
    } catch (failure) {
      const message = readableError(failure);
      setError(message);
      setLoadState("error");
      announce(message);
    }
  }

  useEffect(() => {
    setTakes([]);
    setSlotA(null);
    setSlotB(null);
    if (project === null) {
      setLoadState("ready");
      return;
    }
    const cached = takeCache.get(project.id);
    if (cached !== undefined) {
      applyTakes(cached);
      return;
    }
    setLoadState("loading");
    void load();
  }, [project?.id]);

  const first = takes.find((take) => take.id === slotA) ?? null;
  const second = takes.find((take) => take.id === slotB) ?? null;
  const firstRms = manifestRms(first);
  const secondRms = manifestRms(second);
  const targetRms = firstRms === null || secondRms === null ? null : Math.min(firstRms, secondRms);
  const firstVolume = targetRms === null || firstRms === null
    ? 1
    : Math.min(1, 10 ** ((targetRms - firstRms) / 20));
  const secondVolume = targetRms === null || secondRms === null
    ? 1
    : Math.min(1, 10 ** ((targetRms - secondRms) / 20));

  if (!expanded) {
    return (
      <section className="playback-dock collapsed" aria-label="Take library">
        <button
          ref={toggleButtonRef}
          type="button"
          className="panel-rail-toggle"
          aria-label="Open take library"
          aria-expanded="false"
          onClick={togglePanel}
        >
          <span className="panel-toggle-icon" aria-hidden="true">&lsaquo;</span>
          <span className="panel-rail-label">Takes</span>
          <span className="count" aria-label={`${takes.length} audio takes`}>
            {takes.length}
          </span>
        </button>
      </section>
    );
  }

  return (
    <section className="playback-dock" aria-labelledby="takes-heading">
      <div className="take-library-heading">
        <div>
          <p className="eyebrow">Take library</p>
          <h2 id="takes-heading">
            {takes.length === 0 ? "No audio takes yet" : `${takes.length} playable takes`}
          </h2>
        </div>
        <div className="panel-heading-actions">
          <button
            type="button"
            className="secondary-button"
            onClick={() => void load()}
            disabled={project === null}
          >
            Refresh takes
          </button>
          <button
            ref={toggleButtonRef}
            type="button"
            className="panel-toggle"
            aria-label="Collapse take library"
            aria-expanded="true"
            onClick={togglePanel}
          >
            <span aria-hidden="true">&rsaquo;</span>
          </button>
        </div>
      </div>
      {loadState === "loading" ? <p>Loading durable takes…</p> : null}
      {error !== null ? <p className="inline-error" role="alert">{error}</p> : null}
      {loadState === "ready" && takes.length === 0 ? (
        <p>Approved generation results will appear here with audio and provenance manifests.</p>
      ) : null}
      {takes.length > 0 ? (
        <>
          <div className="comparison-controls" aria-label="Take comparison selection">
            <label>
              Compare A
              <select value={slotA ?? ""} onChange={(event) => setSlotA(event.target.value)}>
                {takes.map((take) => <option key={`a-${take.id}`} value={take.id}>{takeDisplayName(takes, take.id)}</option>)}
              </select>
            </label>
            <label>
              Compare B
              <select value={slotB ?? ""} onChange={(event) => setSlotB(event.target.value)}>
                {takes.map((take) => <option key={`b-${take.id}`} value={take.id}>{takeDisplayName(takes, take.id)}</option>)}
              </select>
            </label>
          </div>
          <div className="take-comparison-grid">
            {first !== null ? (
              <AudioTake
                key={`a-${first.id}`}
                take={first}
                label="Take A"
                audioBlobCache={audioBlobCache}
                matchedVolume={firstVolume}
              />
            ) : null}
            {second !== null ? (
              <AudioTake
                key={`b-${second.id}`}
                take={second}
                label="Take B"
                audioBlobCache={audioBlobCache}
                matchedVolume={secondVolume}
              />
            ) : null}
          </div>
        </>
      ) : null}
    </section>
  );
}

export default function App() {
  const [loadState, setLoadState] = useState<LoadState>("loading");
  const [session, setSession] = useState<Session | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [selected, setSelected] = useState<Project | null>(null);
  const [selectedSelections, setSelectedSelections] = useState<RevisionSelection[]>([]);
  const [workspaceMode, setWorkspaceMode] = useState<WorkspaceMode>(selectedViewFromUrl);
  const [revisionReviewTarget, setRevisionReviewTarget] = useState<RevisionReviewTarget | null>(
    selectedRevisionReviewFromUrl,
  );
  const [projectWorkspaceOpen, setProjectWorkspaceOpen] = useState(true);
  const [takeLibraryOpen, setTakeLibraryOpen] = useState(true);
  const [narrowViewport, setNarrowViewport] = useState(false);
  const [announcement, setAnnouncement] = useState("Loading studio…");
  const selectionSequence = useRef(0);
  const projectDetailCache = useRef<Map<string, ProjectDetail>>(new Map());
  const chatReplayCache = useRef<Map<string, ChatReplaySnapshot>>(new Map());
  const generationOverviewCache = useRef<Map<string, GenerationOverview | null>>(new Map());
  const takeCache = useRef<Map<string, ProjectTake[]>>(new Map());
  const audioBlobCache = useRef<Map<string, Promise<Blob>>>(new Map());

  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const query = window.matchMedia("(max-width: 680px)");
    const update = (matches: boolean) => setNarrowViewport(matches);
    update(query.matches);
    const onChange = (event: MediaQueryListEvent) => update(event.matches);
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);

  useEffect(() => {
    if (!narrowViewport || workspaceMode !== "chat") return;
    setProjectWorkspaceOpen(false);
    setTakeLibraryOpen(false);
  }, [narrowViewport, workspaceMode]);

  async function selectProject(project: Project) {
    const sequence = selectionSequence.current + 1;
    selectionSequence.current = sequence;
    try {
      const cached = projectDetailCache.current.get(project.id);
      const detail = cached ?? await studioApi.project(project.id);
      if (selectionSequence.current !== sequence) return;
      projectDetailCache.current.set(project.id, detail);
      const requestedProjectId = new URLSearchParams(window.location.search).get("project");
      const preservedReviewTarget =
        requestedProjectId === detail.project.id && workspaceMode === "documents"
          ? revisionReviewTarget
          : null;
      setSelected(detail.project);
      setSelectedSelections(detail.selections);
      setRevisionReviewTarget(preservedReviewTarget);
      updateStudioUrl(
        detail.project.id,
        preservedReviewTarget?.documentType ?? selectedDocumentFromUrl(),
        workspaceMode,
        preservedReviewTarget?.revisionId ?? null,
      );
      setAnnouncement(`${detail.project.title} selected.`);
    } catch (error) {
      if (selectionSequence.current !== sequence) return;
      setAnnouncement(readableError(error));
    }
  }

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const [nextSession, page] = await Promise.all([studioApi.session(), studioApi.projects()]);
        if (!active) return;
        setSession(nextSession);
        setProjects(page.items);
        setLoadState("ready");
        setAnnouncement("Studio ready.");
        const requestedId = new URLSearchParams(window.location.search).get("project");
        const initial =
          page.items.find((project) => project.id === requestedId) ?? page.items[0] ?? null;
        if (initial !== null) {
          await selectProject(initial);
        }
      } catch (error) {
        if (!active) return;
        setLoadState("error");
        setAnnouncement(readableError(error));
      }
    }
    void load();
    return () => {
      active = false;
      selectionSequence.current += 1;
    };
  }, []);

  async function createProject(title: string) {
    try {
      const project = await studioApi.createProject(title);
      setProjects((current) => [...current, project]);
      await selectProject(project);
      setAnnouncement(`${project.title} created.`);
    } catch (error) {
      setAnnouncement(readableError(error));
      throw error;
    }
  }

  async function importProject(archive: File) {
    try {
      const detail = await studioApi.importProject(archive);
      setProjects((current) => [...current, detail.project]);
      projectDetailCache.current.set(detail.project.id, detail);
      setSelected(detail.project);
      setSelectedSelections(detail.selections);
      setRevisionReviewTarget(null);
      updateStudioUrl(detail.project.id, "brief", workspaceMode, null);
      setAnnouncement(`${detail.project.title} imported atomically.`);
    } catch (error) {
      setAnnouncement(readableError(error));
      throw error;
    }
  }

  async function renameProject(project: Project, title: string) {
    try {
      const renamed = await studioApi.renameProject(project.id, title);
      setProjects((current) =>
        current.map((item) => (item.id === renamed.id ? renamed : item)),
      );
      const cached = projectDetailCache.current.get(renamed.id);
      if (cached !== undefined) {
        projectDetailCache.current.set(renamed.id, { ...cached, project: renamed });
      }
      if (selected?.id === renamed.id) setSelected(renamed);
      setAnnouncement(`${project.title} renamed to ${renamed.title}.`);
    } catch (error) {
      setAnnouncement(readableError(error));
      throw error;
    }
  }

  async function deleteProject(project: Project) {
    try {
      await studioApi.deleteProject(project.id);
      projectDetailCache.current.delete(project.id);
      chatReplayCache.current.delete(project.id);
      const cachedTakes = takeCache.current.get(project.id) ?? [];
      for (const take of cachedTakes) audioBlobCache.current.delete(take.audio_artifact.id);
      takeCache.current.delete(project.id);
      for (const key of generationOverviewCache.current.keys()) {
        if (key.startsWith(`${project.id}:`)) generationOverviewCache.current.delete(key);
      }
      const remaining = projects.filter((item) => item.id !== project.id);
      setProjects(remaining);
      if (selected?.id === project.id) {
        selectionSequence.current += 1;
        setSelected(null);
        setSelectedSelections([]);
        setRevisionReviewTarget(null);
        const fallback = remaining[0] ?? null;
        if (fallback === null) {
          clearStudioProjectUrl();
        } else {
          await selectProject(fallback);
        }
      }
      setAnnouncement(`${project.title} deleted from the active studio.`);
    } catch (error) {
      setAnnouncement(readableError(error));
      throw error;
    }
  }

  function changeWorkspaceMode(mode: WorkspaceMode) {
    setWorkspaceMode(mode);
    setRevisionReviewTarget(null);
    if (selected !== null) {
      updateStudioUrl(selected.id, selectedDocumentFromUrl(), mode, null);
    }
    setAnnouncement(
      mode === "chat"
        ? "Conversation opened."
        : mode === "documents"
          ? "Project documents opened."
          : mode === "generation"
            ? "Generation review opened."
            : mode === "iterate"
              ? "Non-destructive iteration opened."
              : "Evaluation evidence opened.",
    );
  }

  function applyDocumentState(state: DocumentState) {
    setSelectedSelections((current) => {
      const next = [
        ...current.filter((selection) => selection.document_type !== state.document_type),
        {
          document_type: state.document_type,
          working_revision_id: state.working_revision_id,
          accepted_revision_id: state.accepted_revision_id,
        },
      ];
      if (selected !== null) {
        const cached = projectDetailCache.current.get(selected.id);
        if (cached !== undefined) {
          projectDetailCache.current.set(selected.id, { ...cached, selections: next });
        }
      }
      return next;
    });
  }

  function openDocuments(target: RevisionReviewTarget | null) {
    setWorkspaceMode("documents");
    setRevisionReviewTarget(target);
    if (selected !== null) {
      updateStudioUrl(
        selected.id,
        target?.documentType ?? selectedDocumentFromUrl(),
        "documents",
        target?.revisionId ?? null,
      );
    }
    setAnnouncement(
      target === null
        ? "Project documents opened."
        : `${documentNames[target.documentType]} revision opened for review.`,
    );
  }

  function toggleProjectWorkspace() {
    setProjectWorkspaceOpen((current) => {
      const next = !current;
      if (next && narrowViewport) setTakeLibraryOpen(false);
      return next;
    });
  }

  function toggleTakeLibrary() {
    setTakeLibraryOpen((current) => {
      const next = !current;
      if (next && narrowViewport) setProjectWorkspaceOpen(false);
      return next;
    });
  }

  return (
    <div
      className={
        selected !== null && workspaceMode === "chat" ? "studio-app chat-mode" : "studio-app"
      }
    >
      <a className="skip-link" href="#studio-workspace">
        Skip to studio workspace
      </a>
      <header className="studio-header">
        <div className="brand" aria-label="Melqivra Studio">
          <span className="brand-mark" aria-hidden="true">
            M
          </span>
          <div>
            <strong>Melqivra</strong>
            <span>Agentic music studio</span>
          </div>
        </div>
        {selected !== null ? (
          <nav className="studio-mode-switch" aria-label="Studio views">
            <button
              type="button"
              aria-current={workspaceMode === "chat" ? "page" : undefined}
              className={workspaceMode === "chat" ? "selected" : ""}
              onClick={() => changeWorkspaceMode("chat")}
            >
              Conversation
            </button>
            <button
              type="button"
              aria-current={workspaceMode === "documents" ? "page" : undefined}
              className={workspaceMode === "documents" ? "selected" : ""}
              onClick={() => changeWorkspaceMode("documents")}
            >
              Documents
            </button>
            <button
              type="button"
              aria-current={workspaceMode === "generation" ? "page" : undefined}
              className={workspaceMode === "generation" ? "selected" : ""}
              onClick={() => changeWorkspaceMode("generation")}
            >
              Generate
            </button>
            <button
              type="button"
              aria-current={workspaceMode === "iterate" ? "page" : undefined}
              className={workspaceMode === "iterate" ? "selected" : ""}
              onClick={() => changeWorkspaceMode("iterate")}
            >
              Iterate
            </button>
            <button
              type="button"
              aria-current={workspaceMode === "evaluation" ? "page" : undefined}
              className={workspaceMode === "evaluation" ? "selected" : ""}
              onClick={() => changeWorkspaceMode("evaluation")}
            >
              Evaluate
            </button>
          </nav>
        ) : null}
        <div className="session-summary">
          <span className="service-light" aria-hidden="true" />
          <div>
            <small>{loadState === "ready" ? "Service connected" : "Service status"}</small>
            <span>
              {session === null
                ? loadState === "error" ? "Unavailable" : "Connecting…"
                : "Private workspace"}
            </span>
          </div>
        </div>
      </header>

      <p className="sr-only" role="status" aria-live="polite">
        {announcement}
      </p>

      {loadState === "error" ? (
        <main className="fatal-state" id="studio-workspace">
          <p className="eyebrow">Connection required</p>
          <h1>The studio service is unavailable.</h1>
          <p>{announcement}</p>
          <button type="button" onClick={() => window.location.reload()}>
            Retry connection
          </button>
        </main>
      ) : (
        <div
          className={[
            "workspace",
            workspaceMode === "chat" ? "workspace-chat" : "",
            projectWorkspaceOpen ? "projects-open" : "projects-collapsed",
            takeLibraryOpen ? "takes-open" : "takes-collapsed",
          ]
            .filter(Boolean)
            .join(" ")}
          id="studio-workspace"
        >
          <ProjectNavigation
            projects={projects}
            selectedId={selected?.id ?? null}
            expanded={projectWorkspaceOpen}
            onToggle={toggleProjectWorkspace}
            onSelect={(project) => void selectProject(project)}
            onCreate={createProject}
            onImport={importProject}
            onRename={renameProject}
            onDelete={deleteProject}
          />
          {selected === null ? (
            <EmptyStudio />
          ) : workspaceMode === "chat" ? (
            <ChatStudio
              key={`chat-${selected.id}`}
              project={selected}
              selections={selectedSelections}
              replayCache={chatReplayCache.current}
              generationCache={generationOverviewCache.current}
              announce={setAnnouncement}
              onOpenGeneration={() => changeWorkspaceMode("generation")}
            />
          ) : workspaceMode === "documents" ? (
            <DocumentStudio
              key={selected.id}
              project={selected}
              announce={setAnnouncement}
              reviewTarget={revisionReviewTarget}
              onDocumentStateChange={applyDocumentState}
            />
          ) : workspaceMode === "generation" ? (
            <GenerationStudio
              key={`generation-${selected.id}`}
              project={selected}
              announce={setAnnouncement}
              onOpenDocuments={() => openDocuments(null)}
            />
          ) : workspaceMode === "iterate" ? (
            <IterationStudio
              key={`iteration-${selected.id}`}
              project={selected}
              announce={setAnnouncement}
              onOpenGeneration={() => changeWorkspaceMode("generation")}
            />
          ) : (
            <EvaluationStudio
              key={`evaluation-${selected.id}`}
              project={selected}
              announce={setAnnouncement}
            />
          )}
          <PlaybackDock
            project={selected}
            takeCache={takeCache.current}
            audioBlobCache={audioBlobCache.current}
            announce={setAnnouncement}
            expanded={takeLibraryOpen}
            onToggle={toggleTakeLibrary}
          />
        </div>
      )}
    </div>
  );
}
