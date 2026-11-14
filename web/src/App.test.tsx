import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { axe } from "vitest-axe";

import App from "./App";

function jsonResponse(body: object, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", "X-Request-ID": "req_test" },
  });
}

function bootstrapFetch(csrfToken: string | null = null) {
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
    .mockResolvedValueOnce(
      jsonResponse({
        items: [{ id: "prj_one", title: "Lantern song", created_at: 1 }],
        next_cursor: null,
      }),
    )
    .mockResolvedValueOnce(
      jsonResponse({
        project: { id: "prj_one", title: "Lantern song", created_at: 1 },
        selections: [],
      }),
    );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("loads an accessible project workspace from typed service contracts", async () => {
  bootstrapFetch();
  const { container } = render(<App />);

  expect(await screen.findByRole("heading", { name: "Lantern song" })).not.toBeNull();
  expect(screen.getByText("usr_local")).not.toBeNull();
  expect(screen.getByRole("main")).not.toBeNull();
  expect(screen.getByRole("heading", { name: "Revisions" })).not.toBeNull();
  expect(
    (await axe(container, { rules: { "color-contrast": { enabled: false } } })).violations,
  ).toEqual([]);
});

it("creates and selects a project without making browser state authoritative", async () => {
  const fetchMock = bootstrapFetch("csrf-test-token");
  fetchMock
    .mockResolvedValueOnce(
      jsonResponse({ id: "prj_two", title: "New horizon", created_at: 2 }, 201),
    )
    .mockResolvedValueOnce(
      jsonResponse({
        project: { id: "prj_two", title: "New horizon", created_at: 2 },
        selections: [],
      }),
    );
  const user = userEvent.setup();
  render(<App />);
  await screen.findByRole("heading", { name: "Lantern song" });

  await user.type(screen.getByLabelText("New project title"), "New horizon");
  await user.click(screen.getByRole("button", { name: "Create" }));

  expect(await screen.findByRole("heading", { name: "New horizon" })).not.toBeNull();
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(5));
  const createCall = fetchMock.mock.calls[3];
  expect(createCall?.[0]).toBe("/v1/projects");
  expect(createCall?.[1]).toMatchObject({
    method: "POST",
    body: JSON.stringify({ title: "New horizon" }),
    credentials: "same-origin",
  });
  expect(new Headers(createCall?.[1]?.headers).get("X-CSRF-Token")).toBe("csrf-test-token");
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
  expect(screen.getAllByText(/Reference req_visible_reference/)).toHaveLength(2);
  expect(screen.getByRole("button", { name: "Retry connection" })).not.toBeNull();
});
