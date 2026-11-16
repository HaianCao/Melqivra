import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { axe } from "vitest-axe";

import App, { chatReplayPollMilliseconds, generationOverviewCanLoad } from "./App";
import type {
  ChatEvent,
  DocumentState,
  DocumentType,
  JsonObject,
  Project,
  ProjectTake,
  Revision,
} from "./types";

function jsonResponse(body: object, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", "X-Request-ID": "req_test" },
  });
}

const lantern: Project = { id: "prj_one", title: "Lantern song", created_at: 1 };
const harbor: Project = { id: "prj_two", title: "Harbor song", created_at: 2 };

function stubStudioFetch(
  fetchMock: ReturnType<typeof vi.fn<typeof fetch>>,
  takes: ProjectTake[] = [],
): void {
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/takes?")) {
      return Promise.resolve(jsonResponse({ items: takes, next_cursor: null }));
    }
    return fetchMock(input, init);
  });
}

function chatEvent(
  sequence: number,
  eventType: ChatEvent["event_type"],
  payload: JsonObject,
): ChatEvent {
  return {
    conversation_id: "cnv_one",
    sequence,
    turn_id: sequence === 1 ? "turn_user" : "turn_agent",
    event_type: eventType,
    payload,
    created_at: sequence,
  };
}

function brief(concept = "A lantern at dawn"): JsonObject {
  return {
    id: "doc_brief",
    concept,
    audience: "general",
    language: "vi",
    genres: ["acoustic"],
    moods: ["hopeful"],
    tempo_bpm: 88,
    duration_seconds: 120,
    vocal: "duet",
    references: [],
    exclusions: [],
    user_lyrics: null,
    lyrics_rights: "user_original",
    style_description: "warm guitar",
  };
}

function lyrics(text: string, locked: boolean): JsonObject {
  return {
    id: "doc_lyrics",
    language: "vi",
    source_rights: "user_original",
    lines: [
      {
        id: "lin_verse_01",
        section_id: "sec_verse_1",
        text,
        locked,
      },
    ],
  };
}

function revision(
  id: string,
  documentType: DocumentType,
  payload: JsonObject,
  parentRevisionId: string | null = null,
  reason = "initial edit",
): Revision {
  return {
    id,
    document_type: documentType,
    parent_revision_id: parentRevisionId,
    checksum: `checksum-${id}`,
    actor: "usr_local",
    reason,
    created_at: id === "rev_one" ? 1 : 2,
    payload,
  };
}

function documentState(
  documentType: DocumentType,
  working: Revision | null,
  accepted: Revision | null = null,
  history: Revision[] = working === null ? [] : [working],
): DocumentState {
  return {
    document_type: documentType,
    working_revision_id: working?.id ?? null,
    accepted_revision_id: accepted?.id ?? null,
    working,
    accepted,
    history: history.map(
      ({ id, parent_revision_id, checksum, actor, reason, created_at }) => ({
        id,
        parent_revision_id,
        checksum,
        actor,
        reason,
        created_at,
      }),
    ),
  };
}

function bootstrapFetch(
  document = documentState("brief", revision("rev_one", "brief", brief())),
  projects: Project[] = [lantern],
  selected = lantern,
  csrfToken: string | null = null,
  takes: ProjectTake[] = [],
) {
  const url = new URL(window.location.href);
  if (!url.searchParams.has("view")) {
    url.searchParams.set("view", "documents");
    window.history.replaceState({}, "", url);
  }
  const fetchMock = vi.fn<typeof fetch>();
  fetchMock
    .mockResolvedValueOnce(
      jsonResponse({
        user_id: "usr_local",
        subject: "usr_local",
        authentication_method: "development_header",
        csrf_token: csrfToken,
      }),
    )
    .mockResolvedValueOnce(jsonResponse({ items: projects, next_cursor: null }))
    .mockResolvedValueOnce(
      jsonResponse({
        project: selected,
        selections: [],
      }),
    )
    .mockResolvedValueOnce(jsonResponse(document));
  stubStudioFetch(fetchMock, takes);
  return fetchMock;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.sessionStorage.clear();
  window.history.replaceState({}, "", "/");
});

it("loads an accessible structured project workspace", async () => {
  bootstrapFetch();
  const { container } = render(<App />);

  expect(
    await screen.findByRole("heading", { name: "Lantern song · Brief" }),
  ).not.toBeNull();
  expect(screen.getByText("Private workspace")).not.toBeNull();
  expect(screen.getByRole("main")).not.toBeNull();
  expect(screen.getByRole("heading", { name: "History & diff" })).not.toBeNull();
  expect((await screen.findByLabelText("Song concept") as HTMLTextAreaElement).value).toBe(
    "A lantern at dawn",
  );
  expect(
    (await axe(container, { rules: { "color-contrast": { enabled: false } } })).violations,
  ).toEqual([]);
});

it("renames and safely deletes projects with selection fallback", async () => {
  const state = documentState("brief", revision("rev_one", "brief", brief()));
  const fetchMock = bootstrapFetch(state, [lantern, harbor], lantern, "csrf-project");
  const renamed = { ...lantern, title: "Lantern renamed" };
  const user = userEvent.setup();
  render(<App />);

  await screen.findByRole("heading", { name: "Lantern song · Brief" });
  fetchMock.mockResolvedValueOnce(jsonResponse(renamed));
  expect(screen.queryByRole("button", { name: "Rename Lantern song" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "Project actions for Lantern song" }));
  await user.click(screen.getByRole("button", { name: "Rename Lantern song" }));
  const title = screen.getByLabelText("Project title");
  await user.clear(title);
  await user.type(title, renamed.title);
  await user.click(screen.getByRole("button", { name: "Save name" }));
  await screen.findByRole("heading", { name: "Lantern renamed · Brief" });

  await user.click(screen.getByRole("button", { name: "Project actions for Lantern renamed" }));
  await user.click(screen.getByRole("button", { name: "Delete Lantern renamed" }));
  expect(screen.getByText(/cannot be undone here/i)).not.toBeNull();
  await user.click(screen.getByRole("button", { name: "Keep project" }));
  expect(screen.queryByRole("button", { name: "Delete project" })).toBeNull();

  fetchMock
    .mockResolvedValueOnce(new Response(null, { status: 204 }))
    .mockResolvedValueOnce(jsonResponse({ project: harbor, selections: [] }))
    .mockResolvedValueOnce(jsonResponse(state));
  await user.click(screen.getByRole("button", { name: "Project actions for Lantern renamed" }));
  await user.click(screen.getByRole("button", { name: "Delete Lantern renamed" }));
  await user.click(screen.getByRole("button", { name: "Delete project" }));
  await screen.findByRole("heading", { name: "Harbor song · Brief" });
  expect(screen.queryByText("Lantern renamed")).toBeNull();
  expect(new URL(window.location.href).searchParams.get("project")).toBe(harbor.id);

  const patchCall = fetchMock.mock.calls.find(([, init]) => init?.method === "PATCH");
  const deleteCall = fetchMock.mock.calls.find(([, init]) => init?.method === "DELETE");
  expect(patchCall?.[0]).toBe("/v1/projects/prj_one");
  expect(deleteCall?.[0]).toBe("/v1/projects/prj_one");
  expect(new Headers(patchCall?.[1]?.headers).get("X-CSRF-Token")).toBe("csrf-project");
  expect(new Headers(deleteCall?.[1]?.headers).get("X-CSRF-Token")).toBe("csrf-project");
});

it("replays durable typed chat cards and submits with a server cursor", async () => {
  window.history.replaceState({}, "", "/?project=prj_one&view=chat");
  const conversation = {
    id: "cnv_one",
    project_id: lantern.id,
    active_turn_id: null,
    cancel_requested: false,
    last_event_sequence: 8,
    created_at: 1,
    updated_at: 8,
  };
  const initialEvents = [
    {
      ...chatEvent(1, "user_message", {
        text: "Treat <script>alert(1)</script> as text.",
      }),
      turn_id: "turn_agent",
    },
    chatEvent(2, "proposal", { tool_name: "lyrics.edit", tool_call_id: "call_one" }),
    chatEvent(3, "diff", {
      revision_id: "rev_candidate",
      document_type: "lyrics",
      tool_name: "lyrics.edit",
      tool_call_id: "call_one",
    }),
    chatEvent(4, "approval", {
      approval_id: "apv_exact",
      action: "revision.accept",
      document_type: "lyrics",
      revision_id: "rev_candidate",
    }),
    chatEvent(5, "result", {
      items: [],
      tool_name: "lyrics.edit",
      tool_call_id: "call_one",
    }),
    chatEvent(6, "warning", { message: "Review pronunciation." }),
    chatEvent(7, "error", { message: "Optional lookup failed safely." }),
    chatEvent(8, "recovery", { message: "A prior response was recovered." }),
  ];
  const fetchMock = vi.fn<typeof fetch>();
  fetchMock
    .mockResolvedValueOnce(
      jsonResponse({
        user_id: "usr_local",
        subject: "usr_local",
        authentication_method: "development_header",
        csrf_token: "csrf-chat",
      }),
    )
    .mockResolvedValueOnce(jsonResponse({ items: [lantern], next_cursor: null }))
    .mockResolvedValueOnce(jsonResponse({ project: lantern, selections: [] }))
    .mockResolvedValueOnce(
      jsonResponse({ conversation, items: initialEvents, next_cursor: null }),
    )
    .mockResolvedValueOnce(
      jsonResponse(
        {
          conversation: { ...conversation, active_turn_id: "turn_new" },
          turn_id: "turn_new",
          replayed: false,
        },
        202,
      ),
    )
    .mockResolvedValueOnce(
      jsonResponse({
        conversation: { ...conversation, last_event_sequence: 10, updated_at: 10 },
        items: [
          chatEvent(9, "user_message", { text: "Brighten the final chorus." }),
          chatEvent(10, "text", {
            text: [
              "I prepared a **revision-backed** proposal with *safe emphasis*.",
              "",
              "- Review the exact diff.",
              "- Keep the current saved version authoritative.",
              "",
              "| Document | Status |",
              "| --- | --- |",
              "| Brief | Ready |",
              "",
              "Saved revision ID: `rev_legacy123456` for project `prj_legacy123456`.",
              "",
              "`revision_contract_abcdefghijklmnopqrstuvwxyz0123456789`",
              "",
              "<script>alert('unsafe')</script>",
            ].join("\n"),
          }),
        ],
        next_cursor: null,
      }),
    );
  stubStudioFetch(fetchMock);
  const user = userEvent.setup();
  const { container } = render(<App />);

  const thinkingLabel = await screen.findByText("Thinking", { selector: "span" });
  const thinkingPanel = thinkingLabel.closest("details");
  expect(thinkingPanel).not.toBeNull();
  expect((thinkingPanel as HTMLDetailsElement).open).toBe(false);
  await user.click(thinkingLabel);
  const lyricsLogLabel = await screen.findByText("lyrics.edit", { selector: "code" });
  const lyricsLog = lyricsLogLabel.closest("details");
  expect(lyricsLog).not.toBeNull();
  expect(container.querySelector(".studio-app.chat-mode")).not.toBeNull();
  expect(container.querySelector(".workspace.workspace-chat")).not.toBeNull();
  expect(screen.queryByText("Durable agent conversation")).toBeNull();
  expect(screen.queryByText("Replay current")).toBeNull();
  expect(screen.queryByRole("button", { name: "Accept Lyrics" })).toBeNull();
  expect(screen.queryByText("revision.accept")).toBeNull();
  expect((container.querySelectorAll("details.system-log")[0] as HTMLDetailsElement).open).toBe(
    false,
  );
  await user.click(lyricsLogLabel);
  expect(lyricsLog?.querySelector(":scope > .system-log-body > p")).toBeNull();
  await user.click(screen.getByText("Result", { selector: "summary" }));
  expect(screen.getByText("Treat <script>alert(1)</script> as text.")).not.toBeNull();
  expect(screen.queryByText("Authority boundary")).toBeNull();
  expect(screen.queryByText("rev_candidate")).toBeNull();
  expect(screen.queryByText("call_one")).toBeNull();
  expect(container.querySelector(".chat-message-meta")?.textContent).not.toContain("#");
  expect(container.querySelector("script")).toBeNull();

  await user.click(screen.getByRole("button", { name: "Collapse project workspace" }));
  const openProjectWorkspace = screen.getByRole("button", { name: "Open project workspace" });
  expect(document.activeElement).toBe(openProjectWorkspace);
  await user.click(openProjectWorkspace);
  expect(document.activeElement).toBe(
    screen.getByRole("button", { name: "Collapse project workspace" }),
  );
  await user.click(screen.getByRole("button", { name: "Collapse take library" }));
  const openTakeLibrary = screen.getByRole("button", { name: "Open take library" });
  expect(document.activeElement).toBe(openTakeLibrary);
  await user.click(openTakeLibrary);
  expect(document.activeElement).toBe(
    screen.getByRole("button", { name: "Collapse take library" }),
  );

  const composer = screen.getByLabelText("Message the studio agent") as HTMLTextAreaElement;
  expect(composer.rows).toBe(1);
  let composerScrollHeight = 40;
  Object.defineProperty(composer, "scrollHeight", {
    configurable: true,
    get: () => composerScrollHeight,
  });
  await user.type(composer, "Short prompt");
  expect(composer.style.overflowY).toBe("hidden");
  const singleLineHeight = Number.parseFloat(composer.style.height);

  composerScrollHeight = 400;
  await user.type(composer, " with enough text to exceed three visual lines");
  expect(composer.style.overflowY).toBe("auto");
  const cappedHeight = Number.parseFloat(composer.style.height);
  expect(cappedHeight).toBeGreaterThan(singleLineHeight);
  expect(cappedHeight).toBeLessThan(120);

  composerScrollHeight = 40;
  await user.clear(composer);
  expect(composer.style.overflowY).toBe("hidden");
  expect(Number.parseFloat(composer.style.height)).toBe(singleLineHeight);
  fireEvent.change(composer, { target: { value: "x".repeat(8000) } });
  expect(screen.getByRole("alert").textContent).toContain("Maximum 8,000 characters");
  expect((screen.getByRole("button", { name: "Send message" }) as HTMLButtonElement).disabled).toBe(
    true,
  );
  fireEvent.change(composer, { target: { value: "Brighten the final chorus." } });
  expect(composer.value).toBe("Brighten the final chorus.");
  fireEvent.keyDown(composer, { key: "Enter", shiftKey: true });
  fireEvent.keyDown(composer, { key: "Enter", isComposing: true });
  expect(fetchMock).toHaveBeenCalledTimes(4);
  fireEvent.keyDown(composer, { key: "Enter" });
  expect(await screen.findByText("revision-backed", { selector: "strong" })).not.toBeNull();
  expect(screen.getByText("safe emphasis", { selector: "em" })).not.toBeNull();
  expect(screen.getByText("Review the exact diff.", { selector: "li" })).not.toBeNull();
  expect(
    screen.getByText("Keep the current saved version authoritative.", { selector: "li" }),
  ).not.toBeNull();
  expect(screen.getByRole("columnheader", { name: "Document" })).not.toBeNull();
  expect(screen.getByRole("cell", { name: "Ready" })).not.toBeNull();
  expect(screen.queryByText(/rev_legacy123456/)).toBeNull();
  expect(screen.queryByText(/prj_legacy123456/)).toBeNull();
  expect(screen.getByText(/Saved revision for project/)).not.toBeNull();
  expect(container.querySelector("script")).toBeNull();
  const sendCall = fetchMock.mock.calls[4];
  expect(sendCall?.[0]).toBe("/v1/projects/prj_one/chat/messages");
  expect(new Headers(sendCall?.[1]?.headers).get("X-CSRF-Token")).toBe("csrf-chat");
  expect(fetchMock.mock.calls[5]?.[0]).toContain("after=8");
  expect(
    (await axe(container, { rules: { "color-contrast": { enabled: false } } })).violations,
  ).toEqual([]);
});

it("hides historical revision approval noise from the conversation", async () => {
  window.history.replaceState({}, "", "/?project=prj_one&view=chat");
  const conversation = {
    id: "cnv_one",
    project_id: lantern.id,
    active_turn_id: null,
    cancel_requested: false,
    last_event_sequence: 1,
    created_at: 1,
    updated_at: 1,
  };
  const fetchMock = vi
    .fn<typeof fetch>()
    .mockResolvedValueOnce(
      jsonResponse({
        user_id: "usr_local",
        subject: "usr_local",
        authentication_method: "development_header",
        csrf_token: "csrf-chat",
      }),
    )
    .mockResolvedValueOnce(jsonResponse({ items: [lantern], next_cursor: null }))
    .mockResolvedValueOnce(jsonResponse({ project: lantern, selections: [] }))
    .mockResolvedValueOnce(
      jsonResponse({
        conversation,
        items: [
          chatEvent(1, "approval", {
            action: "revision.accept",
            tool_name: "revision.accept",
            tool_call_id: "call_accept",
            error: "Tool requires approval",
            document_type: "lyrics",
            revision_id: "rev_candidate",
          }),
        ],
        next_cursor: null,
      }),
    );
  stubStudioFetch(fetchMock);
  const { container } = render(<App />);

  expect(await screen.findByLabelText("Message the studio agent")).not.toBeNull();
  expect(container.querySelector(".chat-action-card.approval")).toBeNull();
  expect(container.querySelector("details.system-log")).toBeNull();
  expect(screen.queryByText("rev_candidate")).toBeNull();
  expect(screen.queryByText("revision.accept")).toBeNull();
});

it("queues one exact generation candidate from current working revisions", async () => {
  window.history.replaceState({}, "", "/?project=prj_one&view=chat");
  const conversation = {
    id: "cnv_one",
    project_id: lantern.id,
    active_turn_id: null,
    cancel_requested: false,
    last_event_sequence: 1,
    created_at: 1,
    updated_at: 1,
  };
  const candidate = {
    backend_id: "heartmula_3b",
    backend_revision: "source_pin",
    release_status: "verified_candidate",
    note: "Verified candidate",
    model_ids: ["HeartMuLa/model@pin"],
    license_ids: ["Apache-2.0"],
    request_checksum: "a".repeat(64),
    request: {
      project_id: lantern.id,
      operation: "text2music",
      language: "en",
      vocal_mode: "vocal",
      duration_seconds: 30,
      takes: [
        { take_id: "take_01", label: "faithful", seed: 1 },
        { take_id: "take_02", label: "expressive", seed: 2 },
      ],
    },
    approval: null,
  };
  const overview = {
    project_id: lantern.id,
    contract_checksum: "c".repeat(64),
    brief_revision_id: "rev_brief",
    blueprint_revision_id: "rev_blueprint",
    lyrics_revision_id: "rev_lyrics",
    plan_revision_id: "rev_plan",
    candidates: [candidate],
  };
  const fetchMock = vi
    .fn<typeof fetch>()
    .mockResolvedValueOnce(
      jsonResponse({
        user_id: "usr_local",
        subject: "usr_local",
        authentication_method: "development_header",
        csrf_token: "csrf-chat-generate",
      }),
    )
    .mockResolvedValueOnce(jsonResponse({ items: [lantern], next_cursor: null }))
    .mockResolvedValueOnce(
      jsonResponse({
        project: lantern,
        selections: [
          { document_type: "brief", working_revision_id: "rev_brief", accepted_revision_id: null },
          { document_type: "blueprint", working_revision_id: "rev_blueprint", accepted_revision_id: null },
          { document_type: "lyrics", working_revision_id: "rev_lyrics", accepted_revision_id: null },
          { document_type: "generation_plan", working_revision_id: "rev_plan", accepted_revision_id: null },
        ],
      }),
    )
    .mockResolvedValueOnce(
      jsonResponse({
        conversation,
        items: [chatEvent(1, "text", { text: "The current song plan is ready." })],
        next_cursor: null,
      }),
    )
    .mockResolvedValueOnce(jsonResponse(overview))
    .mockResolvedValueOnce(
      jsonResponse({
        conversation: { ...conversation, active_turn_id: "turn_generate", last_event_sequence: 2 },
        turn_id: "turn_generate",
        replayed: false,
      }, 202),
    )
    .mockResolvedValueOnce(
      jsonResponse({
        conversation: { ...conversation, last_event_sequence: 4, updated_at: 2 },
        items: [
          chatEvent(2, "user_message", {
            text: "generate with heartmula_3b",
          }),
          chatEvent(3, "result", {
            backend_id: "heartmula_3b",
            job_id: "job_chat_generate",
            job_state: "queued",
            request_checksum: "a".repeat(64),
            tool_name: "music.generate",
            tool_call_id: "chat_action_turn_generate",
          }),
          chatEvent(4, "text", { text: "Generation queued." }),
        ],
        next_cursor: null,
      }),
    );
  stubStudioFetch(fetchMock);
  const user = userEvent.setup();
  render(<App />);

  const generate = await screen.findByRole("button", {
    name: "Generate with HeartMuLa Vocal",
  });
  expect(screen.getByRole("group", { name: "Available generation actions" })).not.toBeNull();
  expect(screen.queryByText("Song plan complete")).toBeNull();
  expect(screen.queryByText("Ready to create audio.")).toBeNull();
  expect(screen.queryByText("Open manual Generate view")).toBeNull();
  await user.click(generate);
  expect(await screen.findByRole("button", { name: "View generation progress" })).not.toBeNull();
  expect(fetchMock.mock.calls[5]?.[0]).toBe("/v1/projects/prj_one/chat/messages");
  expect(JSON.parse(String(fetchMock.mock.calls[5]?.[1]?.body)).content).toBe(
    "generate with heartmula_3b",
  );
  expect(new Headers(fetchMock.mock.calls[5]?.[1]?.headers).get("X-CSRF-Token")).toBe(
    "csrf-chat-generate",
  );
});

it("keeps unsupported generation state out of the conversation", async () => {
  window.history.replaceState({}, "", "/?project=prj_one&view=chat");
  const conversation = {
    id: "cnv_one",
    project_id: lantern.id,
    active_turn_id: null,
    cancel_requested: false,
    last_event_sequence: 1,
    created_at: 1,
    updated_at: 1,
  };
  const selections = [
    { document_type: "brief", working_revision_id: "rev_brief", accepted_revision_id: "rev_brief" },
    {
      document_type: "blueprint",
      working_revision_id: "rev_blueprint",
      accepted_revision_id: "rev_blueprint",
    },
    { document_type: "lyrics", working_revision_id: "rev_lyrics", accepted_revision_id: "rev_lyrics" },
    {
      document_type: "generation_plan",
      working_revision_id: "rev_plan",
      accepted_revision_id: "rev_plan",
    },
  ];
  const fetchMock = vi
    .fn<typeof fetch>()
    .mockResolvedValueOnce(
      jsonResponse({
        user_id: "usr_local",
        subject: "usr_local",
        authentication_method: "development_header",
        csrf_token: "csrf-chat-unsupported",
      }),
    )
    .mockResolvedValueOnce(jsonResponse({ items: [lantern], next_cursor: null }))
    .mockResolvedValueOnce(jsonResponse({ project: lantern, selections }))
    .mockResolvedValueOnce(
      jsonResponse({
        conversation,
        items: [chatEvent(1, "text", { text: "The song plan is saved." })],
        next_cursor: null,
      }),
    )
    .mockResolvedValueOnce(
      jsonResponse({
        project_id: lantern.id,
        contract_checksum: "c".repeat(64),
        brief_revision_id: "rev_brief",
        blueprint_revision_id: "rev_blueprint",
        lyrics_revision_id: "rev_lyrics",
        plan_revision_id: "rev_plan",
        candidates: [],
      }),
    );
  stubStudioFetch(fetchMock);
  render(<App />);

  expect(await screen.findByText("The song plan is saved.")).not.toBeNull();
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(5));
  expect(screen.queryByRole("group", { name: "Available generation actions" })).toBeNull();
  expect(screen.queryByText("Song plan complete")).toBeNull();
  expect(screen.queryByText("Ready to create audio.")).toBeNull();
  expect(screen.queryByText("No verified backend supports this current song plan.")).toBeNull();
  expect(screen.queryByText("Open manual Generate view")).toBeNull();
});

it("coalesces durable response deltas and replaces them with the final reply", async () => {
  window.history.replaceState({}, "", "/?project=prj_one&view=chat");
  const activeConversation = {
    id: "cnv_one",
    project_id: lantern.id,
    active_turn_id: "turn_stream",
    cancel_requested: false,
    last_event_sequence: 3,
    created_at: 1,
    updated_at: 3,
  };
  let resolveFinal: ((response: Response) => void) | undefined;
  const finalPage = new Promise<Response>((resolve) => {
    resolveFinal = resolve;
  });
  const fetchMock = vi.fn<typeof fetch>();
  fetchMock
    .mockResolvedValueOnce(
      jsonResponse({
        user_id: "usr_local",
        subject: "usr_local",
        authentication_method: "development_header",
        csrf_token: "csrf-stream",
      }),
    )
    .mockResolvedValueOnce(jsonResponse({ items: [lantern], next_cursor: null }))
    .mockResolvedValueOnce(jsonResponse({ project: lantern, selections: [] }))
    .mockResolvedValueOnce(
      jsonResponse({
        conversation: activeConversation,
        items: [
          chatEvent(1, "user_message", { text: "Stream the response." }),
          {
            ...chatEvent(2, "text_delta", { text: "A durable ", stream_id: "turn_stream" }),
            turn_id: "turn_stream",
          },
          {
            ...chatEvent(3, "text_delta", { text: "partial reply", stream_id: "turn_stream" }),
            turn_id: "turn_stream",
          },
        ],
        next_cursor: null,
      }),
    )
    .mockReturnValueOnce(finalPage);
  stubStudioFetch(fetchMock);
  render(<App />);

  const streaming = await screen.findByLabelText("Melqivra streaming message");
  expect(streaming.textContent).toContain("A durable partial reply");
  expect(screen.getAllByLabelText("Melqivra streaming message")).toHaveLength(1);
  expect(screen.getByRole("button", { name: "Stop response" })).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Send message" })).toBeNull();
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(5));
  resolveFinal?.(
    jsonResponse({
      conversation: {
        ...activeConversation,
        active_turn_id: null,
        last_event_sequence: 4,
        updated_at: 4,
      },
      items: [
        chatEvent(4, "text", {
          text: "A durable complete reply.",
          stream_id: "turn_stream",
        }),
      ],
      next_cursor: null,
    }),
  );

  expect(await screen.findByText("A durable complete reply.")).not.toBeNull();
  await waitFor(() =>
    expect(screen.queryByLabelText("Melqivra streaming message")).toBeNull(),
  );
});

it("keeps planner polling responsive without exceeding the request quota", () => {
  const proposal = chatEvent(2, "proposal", { tool_name: "brief.edit" });
  const activeDelta = chatEvent(3, "text_delta", { text: "One ", stream_id: "turn_agent" });
  const otherTurnDelta = { ...activeDelta, turn_id: "turn_other" };

  expect(chatReplayPollMilliseconds(null, [])).toBeNull();
  expect(chatReplayPollMilliseconds("turn_agent", [proposal])).toBe(1000);
  expect(chatReplayPollMilliseconds("turn_agent", [proposal, otherTurnDelta])).toBe(1000);
  expect(chatReplayPollMilliseconds("turn_agent", [proposal, activeDelta])).toBe(750);
});

it("reuses cached chat history when switching repeatedly between projects", async () => {
  window.history.replaceState({}, "", "/?project=prj_one&view=chat");
  const lanternConversation = {
    id: "cnv_one",
    project_id: lantern.id,
    active_turn_id: null,
    cancel_requested: false,
    last_event_sequence: 1,
    created_at: 1,
    updated_at: 1,
  };
  const harborConversation = {
    ...lanternConversation,
    id: "cnv_two",
    project_id: harbor.id,
  };
  const harborEvent = {
    ...chatEvent(1, "text", { text: "Harbor history" }),
    conversation_id: "cnv_two",
  };
  const fetchMock = vi
    .fn<typeof fetch>()
    .mockResolvedValueOnce(
      jsonResponse({
        user_id: "usr_local",
        subject: "usr_local",
        authentication_method: "development_header",
        csrf_token: null,
      }),
    )
    .mockResolvedValueOnce(jsonResponse({ items: [lantern, harbor], next_cursor: null }))
    .mockResolvedValueOnce(jsonResponse({ project: lantern, selections: [] }))
    .mockResolvedValueOnce(
      jsonResponse({
        conversation: lanternConversation,
        items: [chatEvent(1, "text", { text: "Lantern history" })],
        next_cursor: null,
      }),
    )
    .mockResolvedValueOnce(jsonResponse({ project: harbor, selections: [] }))
    .mockResolvedValueOnce(
      jsonResponse({
        conversation: harborConversation,
        items: [harborEvent],
        next_cursor: null,
      }),
    );
  stubStudioFetch(fetchMock);
  const user = userEvent.setup();
  render(<App />);

  expect(await screen.findByText("Lantern history")).not.toBeNull();
  await user.click(screen.getByRole("button", { name: "Harbor song" }));
  expect(await screen.findByText("Harbor history")).not.toBeNull();
  await user.click(screen.getByRole("button", { name: "Lantern song" }));
  expect(await screen.findByText("Lantern history")).not.toBeNull();

  await waitFor(() => {
    const replayCalls = fetchMock.mock.calls.filter(([url]) =>
      String(url).includes("/chat/events"),
    );
    expect(replayCalls).toHaveLength(2);
  });
  const lanternDetailCalls = fetchMock.mock.calls.filter(([url]) =>
    String(url).endsWith("/v1/projects/prj_one"),
  );
  const lanternReplayUrls = fetchMock.mock.calls
    .map(([url]) => String(url))
    .filter((url) => url.includes("/v1/projects/prj_one/chat/events"));
  expect(lanternDetailCalls).toHaveLength(1);
  expect(lanternReplayUrls).toHaveLength(1);
  expect(lanternReplayUrls[0]).toContain("after=0");
  expect(lanternReplayUrls[0]).toContain("limit=100");
});

it("defers generation overview while a creative turn can expose partial revisions", () => {
  expect(generationOverviewCanLoad(true, "turn_active")).toBe(false);
  expect(generationOverviewCanLoad(true, null)).toBe(true);
  expect(generationOverviewCanLoad(false, null)).toBe(false);
});

it("approves an exact generation contract and recovers failed queue state", async () => {
  window.history.replaceState({}, "", "/?project=prj_one&view=generation");
  const approval = {
    approval_id: "approval_exact",
    action: `music.generate:${"a".repeat(64)}`,
    risk: "gpu",
    project_id: lantern.id,
    decision: "pending",
    created_at: 1,
    decided_at: null,
  };
  const generation = (decision: "pending" | "approved") => ({
    project_id: lantern.id,
    contract_checksum: "c".repeat(64),
    brief_revision_id: "rev_brief",
    blueprint_revision_id: "rev_blueprint",
    lyrics_revision_id: "rev_lyrics",
    plan_revision_id: "rev_plan",
    candidates: [
      {
        backend_id: "heartmula_3b",
        backend_revision: "source_pin",
        release_status: "verified_candidate",
        note: "Verified on T4 with a narrow memory margin.",
        model_ids: ["HeartMuLa/model@pin"],
        license_ids: ["Apache-2.0"],
        request_checksum: "a".repeat(64),
        request: {
          project_id: lantern.id,
          operation: "text2music",
          language: "en",
          vocal_mode: "vocal",
          duration_seconds: 30,
          takes: [
            { take_id: "take_01", label: "faithful", seed: 100 },
            { take_id: "take_02", label: "expressive", seed: 8019 },
          ],
        },
        approval: { ...approval, decision, decided_at: decision === "approved" ? 2 : null },
      },
    ],
  });
  const failedJob = {
    id: "job_failed",
    user_id: "usr_local",
    kind: "music.generate",
    payload: {
      approval_id: approval.approval_id,
      generation_request: { project_id: lantern.id },
    },
    state: "failed",
    created_at: 3,
    updated_at: 4,
    started_at: 3,
    finished_at: 4,
    result: null,
    error: "Remote generation failed safely",
    cancel_requested: false,
    attempt_count: 1,
    max_attempts: 3,
    queue_position: null,
  };
  const retriedJob = {
    ...failedJob,
    id: "job_retry",
    state: "cancelled",
    error: "Job cancelled",
    created_at: 5,
    updated_at: 6,
    started_at: null,
    finished_at: 6,
    attempt_count: 0,
  };
  const runner = {
    state: "ready",
    session_name: "fake-session-1",
    current_job_id: null,
    last_activity_at: 4,
    idle_deadline_at: 304,
    strategy: "fake",
    idle_timeout_seconds: 300,
    max_concurrency: 1,
    worker_mode: "embedded",
  };
  const fetchMock = vi.fn<typeof fetch>();
  fetchMock
    .mockResolvedValueOnce(
      jsonResponse({
        user_id: "usr_local",
        subject: "usr_local",
        authentication_method: "development_header",
        csrf_token: "csrf-generate",
      }),
    )
    .mockResolvedValueOnce(jsonResponse({ items: [lantern], next_cursor: null }))
    .mockResolvedValueOnce(jsonResponse({ project: lantern, selections: [] }))
    .mockResolvedValueOnce(jsonResponse(generation("pending")))
    .mockResolvedValueOnce(jsonResponse({ items: [], next_cursor: null }))
    .mockResolvedValueOnce(jsonResponse(runner))
    .mockResolvedValueOnce(jsonResponse({ ...approval, decision: "approved", decided_at: 2 }))
    .mockResolvedValueOnce(jsonResponse(generation("approved")))
    .mockResolvedValueOnce(jsonResponse({ items: [], next_cursor: null }))
    .mockResolvedValueOnce(jsonResponse(runner))
    .mockResolvedValueOnce(jsonResponse({ ...failedJob, state: "queued", error: null }, 202))
    .mockResolvedValueOnce(jsonResponse(generation("approved")))
    .mockResolvedValueOnce(jsonResponse({ items: [failedJob], next_cursor: null }))
    .mockResolvedValueOnce(jsonResponse(runner))
    .mockResolvedValueOnce(
      jsonResponse({
        job: failedJob,
        items: [
          {
            job_id: failedJob.id,
            sequence: 1,
            event_type: "job.queued",
            payload: {},
            job_state: "queued",
            attempt_number: 0,
            created_at: 3,
          },
          {
            job_id: failedJob.id,
            sequence: 2,
            event_type: "job.failed",
            payload: {},
            job_state: "failed",
            attempt_number: 1,
            created_at: 4,
          },
        ],
        next_cursor: null,
      }),
    )
    .mockResolvedValueOnce(jsonResponse({ ...retriedJob, state: "queued" }, 202))
    .mockResolvedValueOnce(jsonResponse(generation("approved")))
    .mockResolvedValueOnce(
      jsonResponse({ items: [failedJob, retriedJob], next_cursor: null }),
    )
    .mockResolvedValueOnce(jsonResponse(runner))
    .mockResolvedValueOnce(
      jsonResponse({
        job: retriedJob,
        items: [
          {
            job_id: retriedJob.id,
            sequence: 1,
            event_type: "job.queued",
            payload: {},
            job_state: "queued",
            attempt_number: 0,
            created_at: 5,
          },
          {
            job_id: retriedJob.id,
            sequence: 2,
            event_type: "job.cancelled",
            payload: {},
            job_state: "cancelled",
            attempt_number: 0,
            created_at: 6,
          },
        ],
        next_cursor: null,
      }),
    );
  stubStudioFetch(fetchMock);
  const user = userEvent.setup();
  const { container } = render(<App />);

  expect(await screen.findByRole("heading", { name: "Immutable generation contract" })).not.toBeNull();
  expect(screen.getByText("seed 100")).not.toBeNull();
  await user.click(screen.getByRole("button", { name: "Approve and continue" }));
  expect(await screen.findByRole("button", { name: "Submit generation" })).not.toBeNull();
  await user.click(screen.getByRole("button", { name: "Submit generation" }));
  expect(await screen.findByText("Remote generation failed safely")).not.toBeNull();
  expect(screen.getAllByText("failed").length).toBeGreaterThan(0);
  expect(screen.getAllByText("HeartMuLa Vocal").length).toBeGreaterThan(0);
  expect(screen.queryByText("approval_exact")).toBeNull();
  expect(screen.queryByText("job_failed")).toBeNull();
  expect(screen.queryByText("a".repeat(64))).toBeNull();
  await user.click(screen.getByRole("button", { name: "Retry once" }));
  expect(await screen.findByText("Job cancelled")).not.toBeNull();
  expect(screen.getAllByText("cancelled").length).toBeGreaterThan(0);
  expect(fetchMock.mock.calls[6]?.[0]).toContain("/decision");
  expect(new Headers(fetchMock.mock.calls[6]?.[1]?.headers).get("X-CSRF-Token")).toBe(
    "csrf-generate",
  );
  expect(fetchMock.mock.calls[10]?.[0]).toBe("/v1/projects/prj_one/generation/jobs");
  expect(fetchMock.mock.calls[14]?.[0]).toContain("/events/replay?after=0");
  expect(fetchMock.mock.calls[15]?.[0]).toBe("/v1/gpu/jobs/job_failed/retry");
  expect(
    (await axe(container, { rules: { "color-contrast": { enabled: false } } })).violations,
  ).toEqual([]);
});

it("loads authorized audio, compares durable takes, and reconstructs after reload", async () => {
  window.history.replaceState({}, "", "/?project=prj_one&view=documents");
  class ObjectUrl extends URL {
    static createObjectURL = vi.fn((blob: Blob) => `blob:authorized-${blob.size}`);
    static revokeObjectURL = vi.fn();
  }
  vi.stubGlobal("URL", ObjectUrl);
  const manifest = (takeId: string, seed: number): JsonObject => ({
    schema_version: 1,
    project_id: lantern.id,
    take_id: takeId,
    backend: "fake_studio",
    backend_revision: "melqivra-fake-studio-v1",
    model_ids: ["melqivra/fake-sine@1"],
    license_provenance: ["Apache-2.0"],
    seed,
    audio: { duration_seconds: 4, sample_rate_hz: 8000, channels: 1, rms_dbfs: -16 },
    environment: { provider: "fake", device: "cpu", synthetic: true },
  });
  const takes: ProjectTake[] = [
    {
      id: "take_01",
      source_job_id: "job_audio",
      batch_id: "batch_audio",
      plan_revision_id: "rev_plan",
      seed: 100,
      parent_take_id: null,
      root_take_id: "take_01",
      lineage_depth: 0,
      requested_operation: "text2music",
      executed_operation: "text2music",
      audio_artifact: {
        id: "art_take_01_audio",
        media_type: "audio/wav",
        size_bytes: 4,
        sha256: "a".repeat(64),
      },
      manifest_artifact: {
        id: "art_take_01_manifest",
        media_type: "application/json",
        size_bytes: 4,
        sha256: "b".repeat(64),
      },
      manifest: manifest("take_01", 100),
    },
    {
      id: "take_02",
      source_job_id: "job_audio",
      batch_id: "batch_audio",
      plan_revision_id: "rev_plan",
      seed: 8019,
      parent_take_id: null,
      root_take_id: "take_02",
      lineage_depth: 0,
      requested_operation: "text2music",
      executed_operation: "text2music",
      audio_artifact: {
        id: "art_take_02_audio",
        media_type: "audio/wav",
        size_bytes: 4,
        sha256: "c".repeat(64),
      },
      manifest_artifact: {
        id: "art_take_02_manifest",
        media_type: "application/json",
        size_bytes: 4,
        sha256: "d".repeat(64),
      },
      manifest: manifest("take_02", 8019),
    },
  ];
  const fetchMock = bootstrapFetch(undefined, undefined, undefined, null, takes);
  fetchMock
    .mockResolvedValueOnce(new Response(new Uint8Array([1, 2, 3, 4]), { headers: { "Content-Type": "audio/wav" } }))
    .mockResolvedValueOnce(new Response(new Uint8Array([5, 6, 7, 8]), { headers: { "Content-Type": "audio/wav" } }))
    .mockResolvedValueOnce(new Response(new Uint8Array([5, 6, 7, 8]), { headers: { "Content-Type": "audio/wav" } }));
  const user = userEvent.setup();
  const firstRender = render(<App />);

  expect(await screen.findByRole("heading", { name: "2 playable takes" })).not.toBeNull();
  expect(await screen.findByLabelText("Take A audio")).not.toBeNull();
  expect(await screen.findByLabelText("Take B audio")).not.toBeNull();
  expect(screen.getAllByText("Studio Preview")).toHaveLength(2);
  expect(screen.getAllByText("Apache-2.0")).toHaveLength(2);
  await user.selectOptions(screen.getByLabelText("Compare A"), "take_02");
  expect(await screen.findByLabelText("Take A audio")).not.toBeNull();
  await user.click(screen.getAllByText("Provenance details")[0]);
  expect(screen.getAllByText(/"synthetic": true/)).toHaveLength(2);
  expect(screen.queryByText("take_01")).toBeNull();
  expect(screen.queryByText("a".repeat(64))).toBeNull();
  expect(fetchMock.mock.calls.some(([url]) => String(url).includes("art_take_01_audio"))).toBe(true);
  expect(
    (await axe(firstRender.container, { rules: { "color-contrast": { enabled: false } } })).violations,
  ).toEqual([]);

  firstRender.unmount();
  expect(ObjectUrl.revokeObjectURL).toHaveBeenCalled();
  const reloadFetch = bootstrapFetch(undefined, undefined, undefined, null, takes);
  reloadFetch
    .mockResolvedValueOnce(new Response(new Uint8Array([1, 2, 3, 4]), { headers: { "Content-Type": "audio/wav" } }))
    .mockResolvedValueOnce(new Response(new Uint8Array([5, 6, 7, 8]), { headers: { "Content-Type": "audio/wav" } }));
  render(<App />);
  expect(await screen.findByRole("heading", { name: "2 playable takes" })).not.toBeNull();
  expect(await screen.findByLabelText("Take A audio")).not.toBeNull();
});

it("plans the smallest focused repair, approves it, and rebuilds lineage", async () => {
  window.history.replaceState({}, "", "/?project=prj_one&view=iterate");
  class ObjectUrl extends URL {
    static createObjectURL = vi.fn((blob: Blob) => `blob:iteration-${blob.size}`);
    static revokeObjectURL = vi.fn();
  }
  vi.stubGlobal("URL", ObjectUrl);
  const rootTake: ProjectTake = {
    id: "take_root",
    source_job_id: "job_generate",
    batch_id: "batch_root",
    plan_revision_id: "rev_plan",
    seed: 100,
    parent_take_id: null,
    root_take_id: "take_root",
    lineage_depth: 0,
    requested_operation: "text2music",
    executed_operation: "text2music",
    audio_artifact: {
      id: "art_root_wav",
      media_type: "audio/wav",
      size_bytes: 4,
      sha256: "a".repeat(64),
    },
    manifest_artifact: {
      id: "art_root_manifest",
      media_type: "application/json",
      size_bytes: 4,
      sha256: "b".repeat(64),
    },
    manifest: {
      backend: "fake_studio",
      backend_revision: "melqivra-fake-studio-v1",
      audio: { duration_seconds: 20, sample_rate_hz: 8000, channels: 1, rms_dbfs: -14 },
      environment: { provider: "fake" },
      license_provenance: ["Apache-2.0"],
    },
  };
  const derivedTake: ProjectTake = {
    ...rootTake,
    id: "take_derived",
    source_job_id: "job_iterate",
    batch_id: "batch_derived",
    seed: 901,
    parent_take_id: "take_root",
    lineage_depth: 1,
    requested_operation: "regenerate_section",
    executed_operation: "repaint",
    audio_artifact: { ...rootTake.audio_artifact, id: "art_derived_wav", sha256: "c".repeat(64) },
    manifest_artifact: { ...rootTake.manifest_artifact, id: "art_derived_manifest", sha256: "d".repeat(64) },
    manifest: {
      ...rootTake.manifest,
      audio: { duration_seconds: 20, sample_rate_hz: 8000, channels: 1, rms_dbfs: -18 },
    },
  };
  let decision: "none" | "pending" | "approved" = "none";
  let submitted = false;
  const approval = () =>
    decision === "none"
      ? null
      : {
          approval_id: "approval_iterate",
          action: `music.iterate:${"e".repeat(64)}`,
          risk: "gpu",
          project_id: lantern.id,
          decision,
          created_at: 1,
          decided_at: decision === "approved" ? 2 : null,
        };
  const candidate = () => ({
    source_take_id: rootTake.id,
    backend_id: "fake_studio",
    backend_revision: "melqivra-fake-studio-v1",
    model_ids: ["melqivra/fake-sine@1"],
    license_ids: ["Apache-2.0"],
    plan: {
      requested_operation: "regenerate_section",
      executed_operation: "repaint",
      execution_mode: "local_edit",
      supported_operations: ["repaint", "extend", "regenerate_section", "reference"],
      explanation: "Repaint is the smallest supported repair for the selected section.",
    },
    request_checksum: "e".repeat(64),
    request: { project_id: lantern.id },
    approval: approval(),
  });
  const job = {
    id: "job_iterate",
    user_id: "usr_local",
    kind: "music.iterate",
    payload: {
      approval_id: "approval_iterate",
      iteration_request: { project_id: lantern.id },
    },
    state: "succeeded",
    created_at: 3,
    updated_at: 4,
    started_at: 3,
    finished_at: 4,
    result: { iteration: { takes: [] } },
    error: null,
    cancel_requested: false,
    attempt_count: 1,
    max_attempts: 3,
    queue_position: null,
  };
  const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
    const url = typeof input === "string" ? input : input.toString();
    const method = init?.method ?? "GET";
    if (url === "/v1/session") {
      return jsonResponse({
        user_id: "usr_local",
        subject: "usr_local",
        authentication_method: "development_header",
        csrf_token: "csrf-iterate",
      });
    }
    if (url.startsWith("/v1/projects?")) return jsonResponse({ items: [lantern], next_cursor: null });
    if (url === "/v1/projects/prj_one") return jsonResponse({ project: lantern, selections: [] });
    if (url.includes("/takes?")) {
      return jsonResponse({ items: submitted ? [rootTake, derivedTake] : [rootTake], next_cursor: null });
    }
    if (url.startsWith("/v1/gpu/jobs?")) {
      return jsonResponse({ items: submitted ? [job] : [], next_cursor: null });
    }
    if (url.includes("/events/replay")) {
      return jsonResponse({
        job,
        items: [{ job_id: job.id, sequence: 1, event_type: "job.succeeded", payload: {}, job_state: "succeeded", attempt_number: 1, created_at: 4 }],
        next_cursor: null,
      });
    }
    if (url.endsWith("/edit-context")) {
      return jsonResponse({
        take: rootTake,
        waveform_peaks: Array.from({ length: 120 }, (_, index) => (index % 10) / 10),
        timeline: {
          duration_seconds: 20,
          planned_duration_seconds: 20,
          sections: [
            { section_id: "sec_verse", name: "Verse", start_seconds: 0, end_seconds: 8, lyrics: [] },
            { section_id: "sec_chorus", name: "Chorus", start_seconds: 8, end_seconds: 14, lyrics: [] },
          ],
          alignment: { method: "projection", confidence: 0, threshold: 0.92, eligible: false, cues: [] },
        },
        backend_id: "fake_studio",
        backend_revision: "melqivra-fake-studio-v1",
        supported_operations: ["repaint", "extend", "regenerate_section", "reference"],
        local_edit_available: true,
        fallback_message: "Focused local editing is available for the declared operations.",
      });
    }
    if (url.endsWith("/iterations/review") && method === "POST") return jsonResponse(candidate());
    if (url.endsWith("/iterations/approvals") && method === "POST") {
      decision = "pending";
      return jsonResponse(approval()!, 201);
    }
    if (url.includes("/iterations/approvals/") && url.endsWith("/decision")) {
      decision = "approved";
      return jsonResponse(approval()!);
    }
    if (url.endsWith("/iterations/jobs") && method === "POST") {
      submitted = true;
      return jsonResponse(job, 202);
    }
    if (url.startsWith("/v1/artifacts/")) {
      return new Response(new Uint8Array([1, 2, 3, 4]), { headers: { "Content-Type": "audio/wav" } });
    }
    throw new Error(`Unexpected request ${method} ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  const user = userEvent.setup();
  const { container } = render(<App />);

  expect(await screen.findByRole("heading", { name: "Lantern song · Iterate" })).not.toBeNull();
  await user.click(await screen.findByRole("button", { name: /Chorus/ }));
  await user.click(screen.getByRole("button", { name: "Review exact edit" }));
  expect(await screen.findByRole("heading", { name: "repaint" })).not.toBeNull();
  expect(screen.getByText(/smallest supported repair/)).not.toBeNull();
  await user.click(screen.getByRole("button", { name: "Request exact approval" }));
  await user.click(await screen.findByRole("button", { name: "Approve focused edit" }));
  await user.click(await screen.findByRole("button", { name: "Submit focused edit" }));
  expect(await screen.findByText("regenerate_section → repaint")).not.toBeNull();
  expect(screen.getByText("LRC/VTT stay hidden because alignment confidence is below 0.92.")).not.toBeNull();
  await user.click(screen.getByRole("button", { name: "Refresh takes" }));
  await waitFor(() =>
    expect(screen.getByLabelText("Compare B").querySelector('option[value="take_derived"]')).not.toBeNull(),
  );
  const mutationCount = fetchMock.mock.calls.filter((call) => call[1]?.method === "POST").length;
  await user.selectOptions(screen.getByLabelText("Compare B"), "take_derived");
  expect(fetchMock.mock.calls.filter((call) => call[1]?.method === "POST")).toHaveLength(mutationCount);
  const approvalCall = fetchMock.mock.calls.find((call) => String(call[0]).endsWith("/iterations/approvals"));
  expect(new Headers(approvalCall?.[1]?.headers).get("X-CSRF-Token")).toBe("csrf-iterate");
  expect(
    (await axe(container, { rules: { "color-contrast": { enabled: false } } })).violations,
  ).toEqual([]);
});

it("creates and selects a project with CSRF-protected service mutations", async () => {
  const fetchMock = bootstrapFetch(undefined, undefined, undefined, "csrf-test-token");
  const created = { id: "prj_two", title: "New horizon", created_at: 2 };
  fetchMock
    .mockResolvedValueOnce(jsonResponse(created, 201))
    .mockResolvedValueOnce(jsonResponse({ project: created, selections: [] }))
    .mockResolvedValueOnce(jsonResponse(documentState("brief", null)));
  const user = userEvent.setup();
  render(<App />);
  await screen.findByRole("heading", { name: "Lantern song · Brief" });

  await user.type(screen.getByLabelText("New project title"), "New horizon");
  await user.click(screen.getByRole("button", { name: "Create" }));

  expect(
    await screen.findByRole("heading", { name: "New horizon · Brief" }),
  ).not.toBeNull();
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(7));
  const createCall = fetchMock.mock.calls[4];
  expect(createCall?.[0]).toBe("/v1/projects");
  expect(createCall?.[1]).toMatchObject({
    method: "POST",
    body: JSON.stringify({ title: "New horizon" }),
    credentials: "same-origin",
  });
  expect(new Headers(createCall?.[1]?.headers).get("X-CSRF-Token")).toBe(
    "csrf-test-token",
  );
});

it("preserves a stale draft, compares latest, and rebases only after confirmation", async () => {
  const first = revision("rev_one", "brief", brief(), null, "first edit");
  const fetchMock = bootstrapFetch(documentState("brief", first));
  fetchMock
    .mockResolvedValueOnce(
      jsonResponse(
        {
          error: {
            code: "revision_conflict",
            message: "The working revision changed; the submitted draft was not saved",
            request_id: "req_conflict",
            details: { latest_working_revision_id: "rev_two" },
          },
        },
        409,
      ),
    )
    .mockResolvedValueOnce(
      jsonResponse(
        documentState(
          "brief",
          revision("rev_two", "brief", brief("Server edit"), "rev_one", "server edit"),
        ),
      ),
    )
    .mockResolvedValueOnce(
      jsonResponse(
        documentState(
          "brief",
          revision(
            "rev_three",
            "brief",
            brief("My preserved draft"),
            "rev_two",
            "edit in web studio",
          ),
        ),
        201,
      ),
    );
  const user = userEvent.setup();
  render(<App />);
  const concept = await screen.findByLabelText("Song concept");

  await user.clear(concept);
  await user.type(concept, "My preserved draft");
  await user.click(screen.getByRole("button", { name: "Save revision" }));

  expect((await screen.findByRole("alert")).textContent).toContain(
    "newer working revision",
  );
  expect((screen.getByLabelText("Song concept") as HTMLTextAreaElement).value).toBe(
    "My preserved draft",
  );
  await user.click(screen.getByRole("button", { name: "Compare with latest" }));
  expect(
    await screen.findByText("Review the latest revision against your preserved draft."),
  ).not.toBeNull();
  expect(screen.getByText(/Server edit/)).not.toBeNull();
  await user.click(screen.getByRole("button", { name: "Keep my draft" }));
  await user.click(screen.getByRole("button", { name: "Save revision" }));

  await waitFor(() =>
    expect(screen.getByText("Revision safe", { selector: ".status-chip" })).not.toBeNull(),
  );
  const retryBody = JSON.parse(String(fetchMock.mock.calls[6]?.[1]?.body));
  expect(retryBody.expected_working_revision_id).toBe("rev_two");
  expect(retryBody.payload.concept).toBe("My preserved draft");
});

it("accepts and restores exact historical revisions through the inspector", async () => {
  const first = revision("rev_one", "brief", brief("First"), null, "first edit");
  const second = revision(
    "rev_two",
    "brief",
    brief("Second"),
    "rev_one",
    "second edit",
  );
  const fetchMock = bootstrapFetch(documentState("brief", second, null, [second, first]));
  fetchMock
    .mockResolvedValueOnce(jsonResponse(first))
    .mockResolvedValueOnce(jsonResponse(documentState("brief", second, first, [second, first])))
    .mockResolvedValueOnce(
      jsonResponse(
        documentState(
          "brief",
          revision("rev_three", "brief", brief("First"), "rev_two", "restore revision rev_one"),
          first,
          [
            revision(
              "rev_three",
              "brief",
              brief("First"),
              "rev_two",
              "restore revision rev_one",
            ),
            second,
            first,
          ],
        ),
        201,
      ),
    );
  const user = userEvent.setup();
  render(<App />);
  await screen.findByRole("heading", { name: "Lantern song · Brief" });

  await user.click(await screen.findByRole("button", { name: /first edit/ }));
  await user.click(await screen.findByRole("button", { name: "Use this version" }));
  expect((await screen.findByRole("button", { name: "Current choice" }) as HTMLButtonElement).disabled).toBe(
    true,
  );
  await user.click(screen.getByRole("button", { name: "Restore as new" }));

  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(7));
  expect(fetchMock.mock.calls[5]?.[0]).toContain("/accept");
  expect(fetchMock.mock.calls[6]?.[0]).toContain("/restore");
  expect((screen.getByLabelText("Song concept") as HTMLTextAreaElement).value).toBe(
    "First",
  );
});

it("recovers project, document, and unsaved draft selection after refresh", async () => {
  const secondProject = { id: "prj_two", title: "Moon archive", created_at: 2 };
  const latest = revision("rev_two", "lyrics", lyrics("Server line", false), "rev_one");
  window.history.replaceState({}, "", "/?project=prj_two&document=lyrics");
  window.sessionStorage.setItem(
    "melqivra:draft:prj_two:lyrics",
    JSON.stringify({
      base_revision_id: "rev_one",
      payload: lyrics("Recovered line", false),
    }),
  );
  const fetchMock = bootstrapFetch(
    documentState("lyrics", latest),
    [lantern, secondProject],
    secondProject,
  );
  render(<App />);

  expect(
    await screen.findByRole("heading", { name: "Moon archive · Lyrics" }),
  ).not.toBeNull();
  expect(await screen.findByText("Recovered this tab’s unsaved draft.")).not.toBeNull();
  expect((screen.getByLabelText("Lyric text") as HTMLTextAreaElement).value).toBe(
    "Recovered line",
  );
  expect(fetchMock.mock.calls[2]?.[0]).toBe("/v1/projects/prj_two");
  expect(fetchMock.mock.calls[3]?.[0]).toContain("/documents/lyrics");
});

it("imports a raw project archive and selects the authoritative response", async () => {
  const fetchMock = bootstrapFetch();
  const imported = { id: "prj_imported", title: "Imported song", created_at: 3 };
  fetchMock
    .mockResolvedValueOnce(
      jsonResponse({ project: imported, selections: [] }, 201),
    )
    .mockResolvedValueOnce(jsonResponse(documentState("brief", null)));
  const user = userEvent.setup();
  render(<App />);
  await screen.findByRole("heading", { name: "Lantern song · Brief" });

  const file = new File(["portable-archive"], "song.melqivra", {
    type: "application/octet-stream",
  });
  await user.upload(screen.getByLabelText("Import project archive"), file);

  expect(
    await screen.findByRole("heading", { name: "Imported song · Brief" }),
  ).not.toBeNull();
  const importCall = fetchMock.mock.calls[4];
  expect(importCall?.[0]).toBe("/v1/projects/import");
  expect(importCall?.[1]?.body).toBe(file);
  expect(new Headers(importCall?.[1]?.headers).get("Content-Type")).toBe(
    "application/octet-stream",
  );
});

it("edits structured blueprint sections and keeps generation plans read only", async () => {
  const fetchMock = bootstrapFetch();
  const blueprintPayload: JsonObject = {
    id: "doc_blueprint",
    sections: [
      {
        id: "sec_verse_1",
        name: "Verse",
        duration_seconds: 60,
        energy: 0.5,
        narrative_role: "Introduce the story",
        instrumentation: ["guitar"],
        delivery: "intimate",
        transition: "build",
        is_climax: true,
      },
    ],
  };
  fetchMock
    .mockResolvedValueOnce(
      jsonResponse(
        documentState(
          "blueprint",
          revision("rev_blueprint", "blueprint", blueprintPayload),
        ),
      ),
    )
    .mockResolvedValueOnce(
      jsonResponse(
        documentState(
          "generation_plan",
          revision("rev_plan", "generation_plan", {
            id: "doc_plan",
            brief_revision_id: "rev_brief_source",
            blueprint_revision_id: "rev_blueprint_source",
            lyrics_revision_id: "rev_lyrics_source",
            operation: "text_to_music",
            section_ids: ["sec_verse_1"],
            take_count: 2,
          }),
        ),
      ),
    );
  const user = userEvent.setup();
  render(<App />);
  await screen.findByLabelText("Song concept");

  await user.click(screen.getByRole("button", { name: "Blueprint" }));
  expect((await screen.findByLabelText("Name") as HTMLInputElement).value).toBe("Verse");
  await user.click(screen.getByRole("button", { name: "Add section" }));
  expect(screen.getAllByLabelText("Name")).toHaveLength(2);
  expect((screen.getByRole("button", { name: "Save revision" }) as HTMLButtonElement).disabled).toBe(
    false,
  );

  await user.click(screen.getByRole("button", { name: "Generation plan" }));
  expect(
    await screen.findByText(
      "Generation plans are compiled contracts and remain read-only in this editor.",
    ),
  ).not.toBeNull();
  expect(screen.queryByText(/rev_brief_source/)).toBeNull();
  expect(screen.queryByText(/rev_blueprint_source/)).toBeNull();
  expect(screen.queryByText(/rev_lyrics_source/)).toBeNull();
  expect(screen.queryByText(/doc_plan/)).toBeNull();
  expect(screen.queryByText(/sec_verse_1/)).toBeNull();
  expect(screen.getByText(/text_to_music/)).not.toBeNull();
  expect((screen.getByRole("button", { name: "Save revision" }) as HTMLButtonElement).disabled).toBe(
    true,
  );
});

it("requires a locked lyric line to be saved unlocked before editing", async () => {
  window.history.replaceState({}, "", "/?project=prj_one&document=lyrics");
  const locked = revision("rev_one", "lyrics", lyrics("Protected line", true));
  const unlocked = revision(
    "rev_two",
    "lyrics",
    lyrics("Protected line", false),
    "rev_one",
    "edit in web studio",
  );
  const fetchMock = bootstrapFetch(documentState("lyrics", locked));
  fetchMock.mockResolvedValueOnce(jsonResponse(documentState("lyrics", unlocked), 201));
  const user = userEvent.setup();
  render(<App />);
  const lyricInput = await screen.findByLabelText("Lyric text");

  expect((lyricInput as HTMLTextAreaElement).disabled).toBe(true);
  await user.click(screen.getByLabelText("Lock this line"));
  expect((lyricInput as HTMLTextAreaElement).disabled).toBe(true);
  await user.click(screen.getByRole("button", { name: "Save revision" }));

  await waitFor(() =>
    expect((screen.getByLabelText("Lyric text") as HTMLTextAreaElement).disabled).toBe(
      false,
    ),
  );
  const saveBody = JSON.parse(String(fetchMock.mock.calls[4]?.[1]?.body));
  expect(saveBody.payload.lines[0]).toMatchObject({
    text: "Protected line",
    locked: false,
  });
});

it("announces a safe recovery path when the service is unavailable", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn<typeof fetch>().mockImplementation(() =>
      Promise.resolve(
        jsonResponse(
          {
            error: {
              code: "authentication_required",
              message: "Authentication is required",
              request_id: "req_visible_reference",
            },
          },
          401,
        ),
      ),
    ),
  );
  render(<App />);

  expect(
    await screen.findByRole("heading", { name: "The studio service is unavailable." }),
  ).not.toBeNull();
  expect(screen.getAllByText("Authentication is required")).toHaveLength(2);
  expect(screen.queryByText(/req_visible_reference/)).toBeNull();
  expect(screen.getByRole("button", { name: "Retry connection" })).not.toBeNull();
});
