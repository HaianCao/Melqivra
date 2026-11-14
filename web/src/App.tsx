import {
  ChangeEvent,
  FormEvent,
  KeyboardEvent,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";

import { ApiError, studioApi } from "./api";
import { diffJson } from "./diff";
import { defaultDocumentPayload, DocumentPayloadEditor } from "./documentEditors";
import type {
  ChatConversation,
  ChatEvent,
  DocumentState,
  DocumentType,
  JsonObject,
  Project,
  Revision,
  Session,
} from "./types";

type LoadState = "loading" | "ready" | "error";
type DocumentLoadState = "loading" | "ready" | "error";
type WorkspaceMode = "chat" | "documents";

const documentTypes: DocumentType[] = ["brief", "blueprint", "lyrics", "generation_plan"];
const documentNames: Record<DocumentType, string> = {
  brief: "Brief",
  blueprint: "Blueprint",
  lyrics: "Lyrics",
  generation_plan: "Generation plan",
};

interface StoredDraft {
  base_revision_id: string | null;
  payload: JsonObject;
}

function readableError(error: unknown): string {
  if (error instanceof ApiError) {
    const reference = error.requestId === null ? "" : ` Reference ${error.requestId}.`;
    return `${error.message}${reference}`;
  }
  return "The studio could not connect to the service. Try again.";
}

function isDocumentType(value: string | null): value is DocumentType {
  return documentTypes.some((item) => item === value);
}

function selectedDocumentFromUrl(): DocumentType {
  const value = new URLSearchParams(window.location.search).get("document");
  return isDocumentType(value) ? value : "brief";
}

function selectedViewFromUrl(): WorkspaceMode {
  return new URLSearchParams(window.location.search).get("view") === "documents"
    ? "documents"
    : "chat";
}

function updateStudioUrl(
  projectId: string,
  documentType: DocumentType,
  view: WorkspaceMode = selectedViewFromUrl(),
): void {
  const url = new URL(window.location.href);
  url.searchParams.set("project", projectId);
  url.searchParams.set("document", documentType);
  url.searchParams.set("view", view);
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
  onSelect,
  onCreate,
  onImport,
}: {
  projects: Project[];
  selectedId: string | null;
  onSelect: (project: Project) => void;
  onCreate: (title: string) => Promise<void>;
  onImport: (archive: File) => Promise<void>;
}) {
  const titleId = useId();
  const archiveId = useId();
  const [title, setTitle] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [importing, setImporting] = useState(false);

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

  return (
    <aside className="project-navigation" aria-labelledby="projects-heading">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">Workspace</p>
          <h2 id="projects-heading">Projects</h2>
        </div>
        <span className="count" aria-label={`${projects.length} projects`}>
          {projects.length}
        </span>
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
          {projects.map((project) => (
            <li key={project.id}>
              <button
                className={project.id === selectedId ? "project-card selected" : "project-card"}
                type="button"
                aria-current={project.id === selectedId ? "page" : undefined}
                onClick={() => onSelect(project)}
              >
                <span>{project.title}</span>
                <small>
                  Created{" "}
                  {new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(
                    new Date(project.created_at * 1000),
                  )}
                </small>
              </button>
            </li>
          ))}
        </ul>
      )}
    </aside>
  );
}

function RevisionInspector({
  projectId,
  state,
  draft,
  dirty,
  selectedRevision,
  busy,
  onSelectRevision,
  onAccept,
  onRestore,
}: {
  projectId: string;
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
      ? diffJson(selectedRevision.payload, comparisonTarget)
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
                    {revision.actor} · {revision.id.slice(0, 12)}
                  </small>
                </button>
              </li>
            ))}
          </ol>
          {selectedRevision !== null ? (
            <section className="revision-actions" aria-label="Selected revision actions">
              <p>
                Comparing <code>{selectedRevision.id.slice(0, 12)}</code> with{" "}
                {dirty ? "your draft" : "the working revision"}.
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
                  {state.accepted_revision_id === selectedRevision.id ? "Accepted" : "Accept"}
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
          Project {projectId.slice(0, 12)} remains tenant scoped.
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

function ChatEventCard({
  event,
  onOpenDocuments,
}: {
  event: ChatEvent;
  onOpenDocuments: () => void;
}) {
  if (event.event_type === "user_message" || event.event_type === "text") {
    const speaker = event.event_type === "user_message" ? "You" : "Melqivra";
    return (
      <article className={`chat-message ${event.event_type}`} aria-label={`${speaker} message`}>
        <div className="chat-message-meta">
          <strong>{speaker}</strong>
          <span>#{event.sequence}</span>
        </div>
        <p>{chatValue(event, "text", "No text was returned.")}</p>
      </article>
    );
  }

  const titles: Record<Exclude<ChatEvent["event_type"], "user_message" | "text">, string> = {
    proposal: "Tool call proposed",
    diff: "Revision-backed diff",
    approval: "Approval required",
    result: "Tool result",
    warning: "Review warning",
    error: "Agent error",
    recovery: "Response recovery",
  };
  const title = titles[event.event_type];
  return (
    <article className={`chat-card ${event.event_type}`} aria-labelledby={`event-${event.sequence}`}>
      <div className="chat-card-heading">
        <div>
          <span className="card-kind">{event.event_type}</span>
          <h3 id={`event-${event.sequence}`}>{title}</h3>
        </div>
        <span className="event-sequence">#{event.sequence}</span>
      </div>
      {event.event_type === "proposal" ? (
        <dl className="card-details">
          <div>
            <dt>Tool</dt>
            <dd>{chatValue(event, "tool_name")}</dd>
          </div>
          <div>
            <dt>Call</dt>
            <dd>{chatValue(event, "tool_call_id")}</dd>
          </div>
        </dl>
      ) : null}
      {event.event_type === "diff" ? (
        <>
          <p>
            A tool created or referenced revision <code>{chatValue(event, "revision_id")}</code>.
            Review the authoritative document history before accepting it.
          </p>
          <button type="button" className="secondary-button" onClick={onOpenDocuments}>
            Open revision editor
          </button>
        </>
      ) : null}
      {event.event_type === "approval" ? (
        <>
          <p>{chatValue(event, "error", "A consequential action needs explicit review.")}</p>
          <dl className="card-details">
            <div>
              <dt>Approval</dt>
              <dd>{chatValue(event, "approval_id", "Pending server object")}</dd>
            </div>
            <div>
              <dt>Action</dt>
              <dd>{chatValue(event, "action", chatValue(event, "tool_name"))}</dd>
            </div>
          </dl>
          <p className="field-note">
            Chat text cannot grant approval. Only the exact server approval contract can do that.
          </p>
        </>
      ) : null}
      {event.event_type === "result" ? (
        <pre className="event-payload">{JSON.stringify(event.payload, null, 2)}</pre>
      ) : null}
      {event.event_type === "warning" ||
      event.event_type === "error" ||
      event.event_type === "recovery" ? (
        <p>{chatValue(event, "message", chatValue(event, "error"))}</p>
      ) : null}
    </article>
  );
}

function ChatStudio({
  project,
  announce,
  onOpenDocuments,
}: {
  project: Project;
  announce: (message: string) => void;
  onOpenDocuments: () => void;
}) {
  const [loadState, setLoadState] = useState<LoadState>("loading");
  const [conversation, setConversation] = useState<ChatConversation | null>(null);
  const [events, setEvents] = useState<ChatEvent[]>([]);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const cursor = useRef(0);
  const polling = useRef(false);
  const endMarker = useRef<HTMLDivElement | null>(null);

  async function replay(after: number, replace = false): Promise<void> {
    if (polling.current) return;
    polling.current = true;
    try {
      let nextAfter = after;
      const received: ChatEvent[] = [];
      let latestConversation: ChatConversation | null = null;
      while (true) {
        const page = await studioApi.chatEvents(project.id, String(nextAfter), 50);
        received.push(...page.items);
        latestConversation = page.conversation;
        const last = page.items.at(-1);
        if (last !== undefined) nextAfter = last.sequence;
        if (page.next_cursor === null) break;
        nextAfter = Number(page.next_cursor);
      }
      cursor.current = nextAfter;
      setConversation(latestConversation);
      setEvents((current) => {
        const source = replace ? received : [...current, ...received];
        return [...new Map(source.map((event) => [event.sequence, event])).values()].sort(
          (left, right) => left.sequence - right.sequence,
        );
      });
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
    setLoadState("loading");
    cursor.current = 0;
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
    if (conversation?.active_turn_id === null || conversation === null) return;
    const timer = window.setInterval(() => {
      void replay(cursor.current).catch(() => undefined);
    }, 700);
    return () => window.clearInterval(timer);
  }, [conversation?.active_turn_id, project.id]);

  useEffect(() => {
    if (typeof endMarker.current?.scrollIntoView === "function") {
      endMarker.current.scrollIntoView({ block: "end" });
    }
  }, [events.length]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const content = draft.trim();
    if (content.length === 0 || conversation?.active_turn_id !== null) return;
    setSending(true);
    try {
      const random =
        typeof crypto.randomUUID === "function"
          ? crypto.randomUUID().replaceAll("-", "")
          : `${Date.now()}_${Math.random().toString(16).slice(2)}`;
      const accepted = await studioApi.sendChatMessage(project.id, content, `msg_${random}`);
      setConversation(accepted.conversation);
      setDraft("");
      announce(accepted.replayed ? "Message replayed safely." : "Message accepted durably.");
      await replay(cursor.current);
    } catch (error) {
      announce(readableError(error));
    } finally {
      setSending(false);
    }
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

  function composerShortcut(event: KeyboardEvent<HTMLTextAreaElement>) {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      event.currentTarget.form?.requestSubmit();
    }
  }

  const active = conversation?.active_turn_id !== null && conversation !== null;
  return (
    <>
      <main className="conversation chat-workspace" aria-labelledby="chat-heading">
        <div className="panel-heading conversation-heading">
          <div>
            <p className="eyebrow">Durable agent conversation</p>
            <h2 id="chat-heading">{project.title}</h2>
          </div>
          <span className={active ? "status-chip active" : "status-chip"}>
            {active ? "Agent working" : "Replay current"}
          </span>
        </div>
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
          ) : events.length === 0 ? (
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
              {events.map((event) => (
                <ChatEventCard
                  key={`${event.conversation_id}-${event.sequence}`}
                  event={event}
                  onOpenDocuments={onOpenDocuments}
                />
              ))}
              <div ref={endMarker} />
            </div>
          )}
        </div>
        <form className="chat-composer" onSubmit={submit}>
          <label htmlFor={`composer-${project.id}`}>Message the studio agent</label>
          <textarea
            id={`composer-${project.id}`}
            value={draft}
            maxLength={8000}
            rows={3}
            placeholder="Write a wistful Vietnamese duet with a brighter final chorus…"
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={composerShortcut}
          />
          <div className="composer-footer">
            <span>{draft.length.toLocaleString()} / 8,000 · Ctrl/⌘ + Enter to send</span>
            <div className="button-row">
              {active ? (
                <button type="button" className="secondary-button" onClick={() => void cancel()}>
                  Stop response
                </button>
              ) : null}
              <button
                type="submit"
                disabled={sending || active || draft.trim().length === 0}
              >
                {sending ? "Sending…" : "Send message"}
              </button>
            </div>
          </div>
        </form>
      </main>
      <aside className="inspector chat-authority" aria-labelledby="chat-authority-heading">
        <div className="panel-heading">
          <div>
            <p className="eyebrow">Authority boundary</p>
            <h2 id="chat-authority-heading">Project state, not chat state</h2>
          </div>
        </div>
        <section className="guardrail">
          <h3>Conversation is durable context.</h3>
          <p>
            Briefs, blueprints, lyrics, plans, approvals, jobs, and takes remain typed server
            objects. A sentence in chat cannot accept a revision or authorize GPU work.
          </p>
        </section>
        <dl className="authority-stats">
          <div>
            <dt>Replay cursor</dt>
            <dd>{conversation?.last_event_sequence ?? 0}</dd>
          </div>
          <div>
            <dt>Conversation</dt>
            <dd>{conversation?.id.slice(0, 16) ?? "Opening…"}</dd>
          </div>
          <div>
            <dt>Active turn</dt>
            <dd>{conversation?.active_turn_id?.slice(0, 16) ?? "None"}</dd>
          </div>
        </dl>
        <button type="button" onClick={onOpenDocuments}>
          Review project documents
        </button>
      </aside>
    </>
  );
}

function DocumentStudio({
  project,
  announce,
}: {
  project: Project;
  announce: (message: string) => void;
}) {
  const [documentType, setDocumentType] = useState<DocumentType>(selectedDocumentFromUrl);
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
    updateStudioUrl(project.id, documentType);
    studioApi
      .document(project.id, documentType)
      .then((nextState) => {
        if (loadSequence.current !== sequence) return;
        const authoritative =
          nextState.working?.payload ?? defaultDocumentPayload(documentType);
        const stored = readDraft(project.id, documentType);
        setState(nextState);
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
              <span>The accepted agent workflow will place its read-only contract here.</span>
            </div>
          ) : (
            <>
              <div className="document-meta">
                <span>
                  Document <code>{String(draft.id ?? "unassigned")}</code>
                </span>
                <span>
                  Working {state?.working_revision_id?.slice(0, 12) ?? "not saved"}
                </span>
                <span>
                  Accepted {state?.accepted_revision_id?.slice(0, 12) ?? "none"}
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
        projectId={project.id}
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

function PlaybackDock() {
  return (
    <section className="playback-dock" aria-labelledby="takes-heading">
      <div>
        <p className="eyebrow">Take library</p>
        <h2 id="takes-heading">No audio takes yet</h2>
      </div>
      <p>Generated audio and provenance-rich manifests will stay with this project.</p>
      <button type="button" disabled>
        Compare takes
      </button>
    </section>
  );
}

export default function App() {
  const [loadState, setLoadState] = useState<LoadState>("loading");
  const [session, setSession] = useState<Session | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [selected, setSelected] = useState<Project | null>(null);
  const [workspaceMode, setWorkspaceMode] = useState<WorkspaceMode>(selectedViewFromUrl);
  const [announcement, setAnnouncement] = useState("Loading studio…");
  const selectionSequence = useRef(0);

  async function selectProject(project: Project) {
    const sequence = selectionSequence.current + 1;
    selectionSequence.current = sequence;
    try {
      const detail = await studioApi.project(project.id);
      if (selectionSequence.current !== sequence) return;
      setSelected(detail.project);
      updateStudioUrl(detail.project.id, selectedDocumentFromUrl(), workspaceMode);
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
      setSelected(detail.project);
      updateStudioUrl(detail.project.id, "brief", workspaceMode);
      setAnnouncement(`${detail.project.title} imported atomically.`);
    } catch (error) {
      setAnnouncement(readableError(error));
      throw error;
    }
  }

  function changeWorkspaceMode(mode: WorkspaceMode) {
    setWorkspaceMode(mode);
    if (selected !== null) {
      updateStudioUrl(selected.id, selectedDocumentFromUrl(), mode);
    }
    setAnnouncement(mode === "chat" ? "Conversation opened." : "Project documents opened.");
  }

  return (
    <div className="studio-app">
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
          </nav>
        ) : null}
        <div className="session-summary">
          <span className="service-light" aria-hidden="true" />
          <div>
            <small>{loadState === "ready" ? "Service connected" : "Service status"}</small>
            <span>
              {session?.user_id ?? (loadState === "error" ? "Unavailable" : "Connecting…")}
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
        <div className="workspace" id="studio-workspace">
          <ProjectNavigation
            projects={projects}
            selectedId={selected?.id ?? null}
            onSelect={(project) => void selectProject(project)}
            onCreate={createProject}
            onImport={importProject}
          />
          {selected === null ? (
            <EmptyStudio />
          ) : workspaceMode === "chat" ? (
            <ChatStudio
              key={`chat-${selected.id}`}
              project={selected}
              announce={setAnnouncement}
              onOpenDocuments={() => changeWorkspaceMode("documents")}
            />
          ) : (
            <DocumentStudio key={selected.id} project={selected} announce={setAnnouncement} />
          )}
          <PlaybackDock />
        </div>
      )}
    </div>
  );
}
