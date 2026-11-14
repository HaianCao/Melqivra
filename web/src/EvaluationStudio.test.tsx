import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { axe } from "vitest-axe";

import { EvaluationStudio } from "./EvaluationStudio";
import type { EvaluationExperiment, Project } from "./types";

function jsonResponse(body: object, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", "X-Request-ID": "req_eval_test" },
  });
}

const project: Project = { id: "prj_eval", title: "Vietnamese study", created_at: 1 };
const experiment: EvaluationExperiment = {
  experiment_id: "exp_eval_ui",
  dataset_id: "vietnamese-agentic-music-benchmark",
  dataset_checksum: "a".repeat(64),
  subset: "evaluation",
  arms: ["focused_repair", "regenerate_all"],
  hypothesis: "Focused repair preserves context.",
  primary_outcome: "overall_preference",
  population: "consenting adult native Vietnamese speakers",
  confidence_level: 0.95,
  minimum_native_ratings_per_pair: 3,
  random_seed: 10,
  created_at: 1,
  checksum: "b".repeat(64),
  candidate_count: 2,
  assignment_count: 1,
  rating_count: 0,
  report_count: 0,
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("keeps blind samples anonymous and labels synthetic ratings as claim-ineligible", async () => {
  const requests: { url: string; init?: RequestInit }[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    requests.push({ url, init });
    if (url === "/v1/evaluations/benchmark") {
      return Promise.resolve(jsonResponse({
        dataset_id: experiment.dataset_id,
        version: "1.0.0",
        title: "Vietnamese agentic music benchmark",
        checksum: experiment.dataset_checksum,
        coverage: { case_count: 216 },
      }));
    }
    if (url === "/v1/evaluations/experiments?limit=100") {
      return Promise.resolve(jsonResponse({ items: [experiment] }));
    }
    if (url.includes("/v1/projects/prj_eval/takes?")) {
      return Promise.resolve(jsonResponse({ items: [], next_cursor: null }));
    }
    if (url.startsWith("/v1/evaluations/assignments/assignment_ui?")) {
      return Promise.resolve(jsonResponse({
        assignment_id: "assignment_ui",
        experiment_id: experiment.experiment_id,
        case_id: "s10_vi_097",
        samples: ["sample_a", "sample_b"],
        completed: false,
      }));
    }
    if (url.includes("/v1/evaluations/assignments/assignment_ui/samples/")) {
      return Promise.resolve(new Response(new Uint8Array([82, 73, 70, 70]), {
        headers: { "Content-Type": "audio/wav" },
      }));
    }
    if (url === "/v1/evaluations/assignments/assignment_ui/rating") {
      return Promise.resolve(jsonResponse({
        rating_id: "rating_ui",
        assignment_id: "assignment_ui",
        source: "synthetic",
        submitted_at: 10,
        claim_eligible: false,
      }, 201));
    }
    return Promise.resolve(jsonResponse({ error: { code: "unexpected", message: url } }, 500));
  }));

  const announce = vi.fn();
  const user = userEvent.setup();
  const { container } = render(<EvaluationStudio project={project} announce={announce} />);

  expect(await screen.findByRole("heading", { name: "Vietnamese study · Evaluation" })).not.toBeNull();
  await user.type(screen.getByLabelText("Assignment ID"), "assignment_ui");
  await user.type(screen.getByLabelText("Opaque reviewer ID"), "reviewer_ui");
  await user.click(screen.getByRole("button", { name: "Load blind pair" }));

  expect(await screen.findByRole("heading", { name: "Sample A" })).not.toBeNull();
  expect(screen.getByRole("heading", { name: "Sample B" })).not.toBeNull();
  expect(screen.queryByText(/candidate_focus/)).toBeNull();

  await user.selectOptions(screen.getByLabelText("Evidence source"), "synthetic");
  await user.selectOptions(screen.getByLabelText("Sample A rubric Intelligibility"), "5");
  await user.click(screen.getByRole("radio", { name: "Sample A" }));
  await user.click(screen.getByRole("checkbox", { name: /I consent/ }));
  await user.click(screen.getByRole("button", { name: "Submit final blind rating" }));

  expect(
    await screen.findByText("Stored but excluded from native-speaker claims and release thresholds."),
  ).not.toBeNull();
  const ratingRequest = requests.find((item) => item.url.endsWith("/rating"));
  expect(ratingRequest).toBeDefined();
  const ratingBody = JSON.parse(String(ratingRequest?.init?.body)) as Record<string, unknown>;
  expect(ratingBody.source).toBe("synthetic");
  expect(ratingBody.reviewer_region).toBeNull();
  expect(ratingBody.preference).toBe("sample_a");
  expect((ratingBody.sample_a_scores as Record<string, number>).intelligibility).toBe(5);

  await waitFor(() => expect(announce).toHaveBeenCalled());
  expect(
    (await axe(container, { rules: { "color-contrast": { enabled: false } } })).violations,
  ).toEqual([]);
});
