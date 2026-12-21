import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { setViewportWide } from "../../test/viewport";
import { UnderstandingWeb } from "./UnderstandingWeb";
import { layout, NODE, prerequisitesOf, type WebEdge, type WebNode } from "./web";

const node = (id: string, level: number, over: Partial<WebNode> = {}): WebNode => ({
  kc_id: id,
  kc_name: id,
  topic_id: "t",
  topic_name: "Vectors",
  level,
  ability: 0.4,
  uncertainty: 0.3,
  mastered: false,
  assessed: true,
  distinct_items: 1,
  unassisted_items: 1,
  self_reported_attempts: 0,
  retention_shown: false,
  transfer_shown: false,
  status: "in_progress",
  state: "shaky",
  basis: "measured",
  band_low: 0.4,
  band_high: 0.7,
  check_due: false,
  stakes: "exam",
  inferred_weight: 0,
  ...over,
});
const none = { basis: null, band_low: null, band_high: null, assessed: false } as const;
const guess = { basis: "inferred", assessed: false } as const;

const nodes = [
  node("Unseen", 0, { state: "untested", ...none }),
  node("Guessed low", 0, { state: "weak", ...guess }),
  node("Guessed high", 0, { state: "shaky", ...guess }),
  node("Weak", 1, { state: "weak" }),
  node("Shaky", 1),
  node("Solid", 1, { state: "solid", mastered: true }),
  node("Goal", 2),
  node("Elsewhere", 0, { other_subject: "Geometry", state: "untested", ...none }),
];
const edge = (a: string, b: string): WebEdge => ({ prereq_kc_id: a, kc_id: b });
const edges = [
  edge("Unseen", "Weak"),
  edge("Weak", "Goal"),
  edge("Solid", "Goal"),
  edge("Elsewhere", "Solid"),
];

const why = {
  kc: nodes[3],
  prerequisites: ["Unseen"],
  attempts: [
    {
      at: "2026-03-04T09:00:00Z",
      tier: "measured",
      question: "What is it?",
      answer: "minus two",
      score: 0.2,
      correct: false,
      unaided: true,
      cause: "careless (the idea and method were right, with a slip along the way)",
      quote: null,
    },
  ],
  total_attempts: 4,
  inferred: [
    {
      at: "2026-03-05T09:00:00Z",
      source_name: "Goal",
      kind: "answered_well",
      before: 0.5,
      after: 0.62,
    },
  ],
  last_unaided_success_at: null,
  next_action: "review",
};

function show(whyBody: object = why) {
  vi.stubGlobal(
    "fetch",
    vi.fn((input: Request | string) => {
      const url = typeof input === "string" ? input : input.url;
      const body = url.includes("/kcs/") ? whyBody : { subject_id: "s", nodes, edges };
      return Promise.resolve(
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      );
    }),
  );
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <UnderstandingWeb subjectId="s" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const idea = (name: string) => screen.findByRole("button", { name: new RegExp(`^${name}`) });

describe("the layout", () => {
  it("puts every idea to the right of what it builds on", () => {
    const { placed } = layout(nodes, edges);
    for (const e of edges) {
      expect(placed.get(e.kc_id)!.x).toBeGreaterThan(placed.get(e.prereq_kc_id)!.x);
    }
  });

  it("never draws two ideas on top of each other", () => {
    const { placed, height } = layout(nodes, edges);
    const spots = [...placed.values()].map((p) => `${p.x},${p.y}`);
    expect(new Set(spots).size).toBe(nodes.length);
    expect(Math.max(...[...placed.values()].map((p) => p.y)) + NODE.height).toBe(height);
  });

  it("puts ideas linked to nothing in rows, not one long column", () => {
    const loose = Array.from({ length: 10 }, (_, i) => node(`n${i}`, 0));
    const { placed, height } = layout(loose, []);
    expect(new Set([...placed.values()].map((p) => p.x)).size).toBe(4);
    expect(height).toBe(3 * NODE.height + 2 * NODE.gapY);
  });

  it("finds everything a goal needs, however far back", () => {
    expect(prerequisitesOf("Goal", nodes, edges).map((n) => n.kc_id)).toEqual([
      "Unseen",
      "Elsewhere",
      "Weak",
      "Solid",
    ]);
  });
});

describe.each([
  ["as a web", true],
  ["as a phone's list", false],
])("the understanding web, %s", (_name, wide) => {
  beforeEach(() => setViewportWide(wide));

  it("tells every state apart in words, and a guess from a measurement", async () => {
    show();
    expect(await idea("Unseen")).toHaveTextContent("Not checked yet");
    expect(await idea("Unseen")).not.toHaveTextContent("%");
    expect(await idea("Guessed low")).toHaveTextContent("Guess: may need work");
    expect(await idea("Guessed high")).toHaveTextContent("Guess: may know it");
    expect(await idea("Weak")).toHaveTextContent("Needs work");
    expect(await idea("Shaky")).toHaveTextContent("Getting there");
    expect(await idea("Shaky")).toHaveTextContent("40–70%");
    expect(await idea("Solid")).toHaveTextContent("Mastered");
  });

  it("says why an idea stands where it does, from its evidence", async () => {
    show();
    await userEvent.click(await idea("Weak"));
    const panel = screen.getByRole(wide ? "complementary" : "dialog", {
      name: "Why it stands there",
    });
    expect(await within(panel).findByText("minus two")).toBeInTheDocument();
    expect(within(panel).getByText(/^Why: careless/)).toBeInTheDocument();
    expect(within(panel).getByText("Not yet right on your own.")).toBeInTheDocument();
    expect(within(panel).getByText("and 3 earlier")).toBeInTheDocument();
    expect(within(panel).getByText(/moved this from 50% to 62%/)).toBeInTheDocument();
    expect(within(panel).getByRole("link", { name: "Review" })).toHaveAttribute(
      "href",
      "/app/lessons?subject=s",
    );
    expect(within(panel).getByRole("button", { name: /^Unseen/ })).toBeInTheDocument();
  });

  it("shows how ready the learner is for a goal, other subjects included", async () => {
    show();
    await userEvent.selectOptions(
      await screen.findByLabelText("What do you want to be ready for?"),
      "Goal",
    );
    const needs = screen.getByRole("region", { name: "What this goal needs" });
    expect(needs).toHaveTextContent("You've mastered 1 of the 4 ideas that Goal builds on.");
    expect(within(needs).getByText("from Geometry")).toBeInTheDocument();
    expect(within(needs).getAllByRole("listitem")).toHaveLength(4);
  });
});

describe("what to do next", () => {
  beforeEach(() => setViewportWide(true));

  it("offers a test-out where Guru only has a guess", async () => {
    show({ ...why, next_action: "test_out" });
    await userEvent.click(await idea("Guessed high"));
    expect(await screen.findByRole("button", { name: "Test out" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Review" })).toBeNull();
  });

  it("offers nothing on an idea that belongs to another subject", async () => {
    show({ ...why, next_action: "test_out" });
    await userEvent.click(await idea("Elsewhere"));
    expect(await screen.findByText("minus two")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Test out" })).toBeNull();
  });

  it("can be read as a list on a wide screen too", async () => {
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Show as a list" }));
    expect(screen.getByRole("group", { name: "Vectors" })).toBeInTheDocument();
  });
});
