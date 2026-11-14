import { FormEvent, useEffect, useId, useRef, useState } from "react";

import { ApiError, studioApi } from "./api";
import type { Project, ProjectDetail, Session } from "./types";

type LoadState = "loading" | "ready" | "error";

function readableError(error: unknown): string {
  if (error instanceof ApiError) {
    const reference = error.requestId === null ? "" : ` Reference ${error.requestId}.`;
    return `${error.message}${reference}`;
  }
  return "The studio could not connect to the service. Try again.";
}

function ProjectNavigation({
  projects,
  selectedId,
  onSelect,
  onCreate,
}: {
  projects: Project[];
  selectedId: string | null;
  onSelect: (project: Project) => void;
  onCreate: (title: string) => Promise<void>;
}) {
  const titleId = useId();
  const [title, setTitle] = useState("");
  const [submitting, setSubmitting] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const normalized = title.trim();
    if (normalized.length === 0) {
      return;
    }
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

      {projects.length === 0 ? (
        <div className="empty-state compact">
          <p>No projects yet.</p>
          <span>Create one to begin a revision-safe song workspace.</span>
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
                  Created {new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(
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

function ConversationPanel({ project }: { project: Project | null }) {
  return (
    <main className="conversation" aria-labelledby="conversation-heading">
      <div className="panel-heading conversation-heading">
        <div>
          <p className="eyebrow">Conversation</p>
          <h2 id="conversation-heading">{project?.title ?? "Choose a project"}</h2>
        </div>
        <span className="status-chip">Revision safe</span>
      </div>
      <div className="conversation-canvas">
        <div className="welcome-mark" aria-hidden="true">
          M
        </div>
        <p className="welcome-kicker">Agentic music, with receipts</p>
        <h3>Shape the song in conversation.</h3>
        <p>
          Every brief, lyric, plan, approval, and take will remain attached to durable
          history. Chat streaming arrives in the next S08 checkpoint.
        </p>
      </div>
      <div className="composer" aria-label="Chat composer unavailable">
        <label htmlFor="studio-message">Message Melqivra</label>
        <div className="composer-row">
          <textarea
            id="studio-message"
            rows={2}
            placeholder="Describe the song you want to make…"
            disabled
          />
          <button type="button" disabled>
            Send
          </button>
        </div>
        <p>Chat will unlock after durable turn and replay contracts land.</p>
      </div>
    </main>
  );
}

function RevisionInspector({ detail }: { detail: ProjectDetail | null }) {
  const names = new Map([
    ["brief", "Brief"],
    ["blueprint", "Blueprint"],
    ["lyrics", "Lyrics"],
    ["generation_plan", "Generation plan"],
  ]);
  return (
    <aside className="inspector" aria-labelledby="inspector-heading">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">Source of truth</p>
          <h2 id="inspector-heading">Revisions</h2>
        </div>
      </div>
      {detail === null || detail.selections.length === 0 ? (
        <div className="empty-state">
          <p>No documents yet.</p>
          <span>Accepted and working revisions will appear here.</span>
        </div>
      ) : (
        <dl className="revision-list">
          {detail.selections.map((selection) => (
            <div key={selection.document_type}>
              <dt>{names.get(selection.document_type)}</dt>
              <dd>{selection.accepted_revision_id === null ? "Not accepted" : "Accepted"}</dd>
            </div>
          ))}
        </dl>
      )}
      <section className="guardrail" aria-labelledby="guardrail-heading">
        <p className="eyebrow">Guardrail</p>
        <h3 id="guardrail-heading">You approve expensive work.</h3>
        <p>Generation cannot start until the exact contract is reviewed and approved.</p>
      </section>
    </aside>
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
  const [detail, setDetail] = useState<ProjectDetail | null>(null);
  const [announcement, setAnnouncement] = useState("Loading studio…");
  const selectionSequence = useRef(0);

  async function selectProject(project: Project) {
    const sequence = selectionSequence.current + 1;
    selectionSequence.current = sequence;
    setSelected(project);
    setDetail(null);
    try {
      const nextDetail = await studioApi.project(project.id);
      if (selectionSequence.current !== sequence) return;
      setDetail(nextDetail);
      setAnnouncement(`${project.title} selected.`);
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
        if (page.items[0] !== undefined) {
          await selectProject(page.items[0]);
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
        <div className="session-summary">
          <span className="service-light" aria-hidden="true" />
          <div>
            <small>{loadState === "ready" ? "Service connected" : "Service status"}</small>
            <span>{session?.user_id ?? (loadState === "error" ? "Unavailable" : "Connecting…")}</span>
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
          />
          <ConversationPanel project={selected} />
          <RevisionInspector detail={detail} />
          <PlaybackDock />
        </div>
      )}
    </div>
  );
}
