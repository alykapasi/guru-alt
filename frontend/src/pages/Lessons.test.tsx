import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { Lessons } from "./Lessons";

/** Adding a subject must not depend on having none: the shared library is visible to everyone,
 * so a list that is never empty used to leave no way in at all. */

const SUBJECT = {
  id: "s-1",
  slug: "financial-machine-learning",
  name: "Financial Machine Learning",
  description: null,
  owner_learner_id: null,
  private_source_derived: false,
};

function json(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

function renderPage(subjects: unknown[], plan: unknown = [], search = "") {
  vi.stubGlobal(
    "fetch",
    vi.fn((input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input);
      if (url.includes("/lesson-plan"))
        return Promise.resolve(json(typeof plan === "function" ? plan(url) : plan));
      if (url.includes("/map"))
        return Promise.resolve(json({ left_out: null, grounding_tracked: false, topics: [] }));
      if (url.includes("/mastery"))
        return Promise.resolve(json({ assessed_kcs: 0, total_kcs: 1, topics: [] }));
      if (url.includes("/kcs/"))
        return Promise.resolve(json({ id: "k-1", name: "Gradient boosting" }));
      return Promise.resolve(json(url.match(/\/subjects(\?|$)/) ? subjects : []));
    }),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <MemoryRouter initialEntries={[`/app/lessons${search}`]}>
      <QueryClientProvider client={client}>
        <Lessons />
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.restoreAllMocks();
});

describe("adding a subject", () => {
  it("is offered when subjects already exist", async () => {
    renderPage([SUBJECT]);
    const link = await screen.findByRole("link", { name: /New subject/ });
    expect(link).toHaveAttribute("href", "/app/subjects/new");
  });

  it("starts as a first lesson when there are none", async () => {
    renderPage([]);
    const link = await screen.findByRole("link", { name: "Start your first lesson" });
    expect(link).toHaveAttribute("href", "/app/welcome");
  });
});

describe("a subject of one's own", () => {
  const OWNED = { ...SUBJECT, id: "s-2", owner_learner_id: "me" };

  it("keeps its settings, sources and sharing in one section, folded until asked for", async () => {
    renderPage([OWNED], [], "?subject=s-2");
    const section = await screen.findByText("Subject settings");
    expect(screen.queryByText("Settings for this subject")).toBeNull();
    expect(screen.queryByText("Sources and sharing")).toBeNull();
    expect(screen.getByRole("button", { name: "Request publication" })).not.toBeVisible();
    fireEvent.click(section);
    expect(screen.getByRole("button", { name: "Request publication" })).toBeVisible();
  });

  it("still offers a curated subject's teaching settings, without sharing", async () => {
    renderPage([SUBJECT], [], "?subject=s-1");
    expect(await screen.findByText("Subject settings")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Request publication" })).toBeNull();
  });

  it("heads each part of the settings the same way", async () => {
    renderPage([OWNED], [], "?subject=s-2");
    const summary = await screen.findByText("Subject settings");
    fireEvent.click(summary);
    const section = summary.closest("details")!;
    expect(
      within(section)
        .getAllByRole("heading")
        .map((h) => [h.tagName, h.textContent]),
    ).toEqual([
      ["H3", "Teaching"],
      ["H3", "Sources"],
      ["H3", "Sharing"],
    ]);
  });
});

describe("the plan's goal", () => {
  const plan = (goal: string) => ({
    goal,
    goal_status: {
      achieved_at: null,
      achieved_kc_count: 0,
      closed_at: null,
      current_kc_count: 0,
      objective_kc_count: 1,
      stale_kc_count: 0,
    },
    deferred_kc_count: 0,
    steps: [{ order: 1, kc_id: "k-1", status: "active", step_type: "kc" }],
  });

  it("is not repeated when it is the subject's own name", async () => {
    renderPage([SUBJECT], plan("Financial Machine Learning"), "?subject=s-1");
    await screen.findByRole("button", { name: /Start practice/ });
    expect(screen.queryByText(/^Goal:/)).toBeNull();
  });

  it("is shown when it says more than the name", async () => {
    renderPage([SUBJECT], plan("Price options with gradient-boosted trees"), "?subject=s-1");
    expect(
      await screen.findByText("Goal: Price options with gradient-boosted trees"),
    ).toBeInTheDocument();
  });
});

describe("today", () => {
  it("names the next idea under the highlighter and offers to start it", async () => {
    renderPage([SUBJECT], {
      goal: null,
      goal_status: null,
      deferred_kc_count: 0,
      steps: [{ order: 1, kc_id: "k-1", status: "active", step_type: "kc" }],
    });
    const next = await screen.findByText("Gradient boosting");
    expect(next).toHaveClass("hl");
    expect(screen.getByRole("button", { name: /Start lesson/ })).toBeEnabled();
    expect(screen.getByText("Next up in Financial Machine Learning")).toBeInTheDocument();
  });

  it("offers the subject with a step in play, not merely the first one listed", async () => {
    const started = { ...SUBJECT, id: "s-2", name: "Statistics", owner_learner_id: "me" };
    const steps = [{ order: 1, kc_id: "k-1", status: "active", step_type: "kc" }];
    renderPage([SUBJECT, started], (url: string) => ({
      goal: null,
      goal_status: null,
      deferred_kc_count: 0,
      steps: url.includes("s-2") ? steps : [],
    }));
    expect(await screen.findByText("Next up in Statistics")).toBeInTheDocument();
    expect(screen.queryByText(/Nothing new is due/)).toBeNull();
  });
});
