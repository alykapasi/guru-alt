import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { SubjectWizard } from "./SubjectWizard";
import { ReviewStep } from "../components/subject-wizard/ReviewStep";
import type { CurriculumProposal } from "../api/onboarding";

/** A new subject starts from what the learner wants to learn and needs nothing else (W6). */

beforeEach(() => {
  vi.restoreAllMocks();
  vi.stubGlobal(
    "fetch",
    vi.fn(() =>
      Promise.resolve(
        new Response(JSON.stringify({ session_id: "g-1", sources: [], has_more: false }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      ),
    ),
  );
});

function renderWizard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <SubjectWizard />
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

describe("creating a subject", () => {
  it("asks for the goal first", async () => {
    renderWizard();
    expect(
      await screen.findByRole("heading", { name: "What's your learning goal?" }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/your own material/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Back" })).toBeNull();
  });

  it("lists the steps in the order they happen", () => {
    renderWizard();
    const steps = within(screen.getByRole("list", { name: "Steps" })).getAllByRole("listitem");
    expect(steps.map((s) => s.textContent)).toEqual(["Goal", "Review", "Create"]);
  });
});

/** A broad goal's map: one branch worked out, the others waiting. */
const BROAD = {
  subject_name: "Chinese",
  subject_description: "",
  proposal_id: "p-1",
  left_out: "Classical Chinese.",
  topics: [
    {
      name: "Tones",
      description: "The four tones.",
      kcs: [{ name: "First tone", description: "" }],
    },
    { name: "Writing", description: "Strokes and radicals.", kcs: [] },
  ],
};

describe("looking over the map", () => {
  function renderReview(respond: () => Response) {
    const sent: Record<string, unknown>[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
        if (init?.body) sent.push(JSON.parse(String(init.body)));
        return init?.body ? respond() : Response.json({ sources: [], has_more: false });
      }),
    );
    function Harness() {
      const [curriculum, setCurriculum] = useState<CurriculumProposal>(BROAD);
      return (
        <ReviewStep
          curriculum={curriculum}
          goal="learn Chinese"
          sourceIds={[]}
          onSourceIdsChange={() => {}}
          onChange={setCurriculum}
          onNext={() => {}}
        />
      );
    }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <Harness />
      </QueryClientProvider>,
    );
    return sent;
  }

  it("says where to start, what is left out, and which branches wait", () => {
    renderReview(() => Response.json(BROAD));
    expect(screen.getByText("Start with").nextSibling).toHaveTextContent("Tones");
    expect(screen.getByText("Classical Chinese.")).toBeInTheDocument();
    expect(screen.getAllByText(/Not mapped yet/)).toHaveLength(1);
  });

  it("can go on without any files, and offers to limit it to them", () => {
    renderReview(() => Response.json(BROAD));
    expect(screen.getByRole("button", { name: "Next" })).toBeEnabled();
    expect(screen.getByText(/Want to limit this to your own material\?/)).toBeInTheDocument();
  });

  it("sends the learner's sentence with the map it is about", async () => {
    const sent = renderReview(() =>
      Response.json({ ...BROAD, proposal_id: "p-2", left_out: "Tones." }),
    );
    fireEvent.change(screen.getByLabelText("Want something different?"), {
      target: { value: "Start with writing" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Change the map" }));
    expect(await screen.findByText("Tones.")).toBeInTheDocument();
    expect(sent.at(-1)).toMatchObject({
      goal: "learn Chinese",
      change: "Start with writing",
      proposal_id: "p-1",
    });
  });

  it("keeps the map it had when a change fails", async () => {
    renderReview(() => new Response("{}", { status: 502 }));
    fireEvent.change(screen.getByLabelText("Want something different?"), {
      target: { value: "Start with writing" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Change the map" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(/unchanged/));
    expect(screen.getByText("Classical Chinese.")).toBeInTheDocument();
  });
});
