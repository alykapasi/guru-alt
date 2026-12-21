import { describe, expect, it, vi, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ItemPanel } from "./ItemPanel";
import type { ItemEvent } from "../../api/sse";

/** The branch this pins: guided practice hands a flashcard to FlashcardPanel's think-reveal-rate
 * flow instead of the bare stem every other item type gets. A guard nobody watched fail is not
 * a guard anyone has tested (S54). */

const flashcard: ItemEvent = {
  id: "11111111-1111-1111-1111-111111111111",
  item_type: "flashcard",
  stem: "What is the derivative of sin x?",
  difficulty: 0.5,
  rubric_id: null,
  kcs: [],
};

const mcq: ItemEvent = {
  id: "22222222-2222-2222-2222-222222222222",
  item_type: "mcq",
  stem: "Which of these is a prime number?",
  difficulty: 0.5,
  rubric_id: null,
  kcs: [],
};

const secondFlashcard: ItemEvent = {
  id: "33333333-3333-3333-3333-333333333333",
  item_type: "flashcard",
  stem: "What is the derivative of e^x?",
  difficulty: 0.5,
  rubric_id: null,
  kcs: [],
};

function stubReveal(back: string) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ back }), { status: 200 })),
  );
}

function renderPanel(item: ItemEvent, onRate = vi.fn()) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrap = (i: ItemEvent) => (
    <QueryClientProvider client={queryClient}>
      <ItemPanel item={i} detail={null} onSendPhotos={vi.fn()} onRate={onRate} />
    </QueryClientProvider>
  );
  const utils = render(wrap(item));
  // Rerenders the *same mounted tree* with a different item — the scenario a fresh `render`
  // call cannot reproduce, since a new tree would remount FlashcardPanel regardless of `key`.
  return { ...utils, rerenderWithItem: (next: ItemEvent) => utils.rerender(wrap(next)) };
}

describe("ItemPanel", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("delegates a flashcard item to FlashcardPanel's reveal-then-rate flow", async () => {
    stubReveal("cos x");
    renderPanel(flashcard);
    expect(screen.getByRole("button", { name: /reveal/i })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /reveal/i }));
    expect(await screen.findByRole("button", { name: /^good$/i })).toBeInTheDocument();
  });

  it("renders a non-flashcard item's stem directly, with no reveal step", () => {
    renderPanel(mcq);
    expect(screen.getByText(mcq.stem)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /reveal/i })).not.toBeInTheDocument();
  });

  it("does not carry a revealed answer into the next flashcard", async () => {
    // Reproduces the real sequence: useChatConversation's setLiveItem swaps one non-null
    // ItemEvent for another, never unmounting ItemPanel in between (see useChatConversation.ts's
    // `awaiting_reply`/`done` handlers) — so the regression only shows up on a *rerender* of the
    // same tree, not a fresh mount.
    stubReveal("cos x");
    const { rerenderWithItem } = renderPanel(flashcard);
    await userEvent.click(screen.getByRole("button", { name: /reveal/i }));
    expect(await screen.findByText("cos x")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^good$/i })).toBeInTheDocument();

    rerenderWithItem(secondFlashcard);

    expect(screen.getByText(secondFlashcard.stem)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /reveal/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^good$/i })).not.toBeInTheDocument();
    expect(screen.queryByText("cos x")).not.toBeInTheDocument();
  });
});

describe("after a round ends", () => {
  afterEach(() => vi.unstubAllGlobals());

  function renderFinished(plan: unknown, calls: Request[] = []) {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const request = input instanceof Request ? input : new Request(String(input));
        calls.push(request);
        const body = request.url.includes("/lesson-plan")
          ? plan
          : request.method === "POST"
            ? { id: "next-1" }
            : {};
        return new Response(JSON.stringify(body), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }),
    );
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <MemoryRouter initialEntries={["/app/lessons/session/c-1"]}>
        <QueryClientProvider client={queryClient}>
          <Routes>
            <Route
              path="/app/lessons/session/c-1"
              element={
                <ItemPanel
                  item={null}
                  detail="mastered"
                  finished
                  subjectId="s-1"
                  onSendPhotos={vi.fn()}
                  onRate={vi.fn()}
                />
              }
            />
            <Route path="/app/lessons/session/:id" element={<p>next session</p>} />
          </Routes>
        </QueryClientProvider>
      </MemoryRouter>,
    );
    return calls;
  }

  const DUE = {
    goal: null,
    steps: [{ order: 1, kc_id: "k-1", status: "active", step_type: "kc" }],
  };

  it("offers the next question and starts it in the same subject", async () => {
    const calls = renderFinished(DUE);
    await userEvent.click(await screen.findByRole("button", { name: "Next question" }));
    expect(await screen.findByText("next session")).toBeInTheDocument();
    const created = calls.find((c) => c.method === "POST")!;
    expect(await created.clone().json()).toMatchObject({ subject_id: "s-1", kind: "session" });
  });

  it("says when nothing else is due instead of offering a next question", async () => {
    renderFinished({ goal: null, steps: [] });
    expect(await screen.findByText("Nothing else is due right now.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Next question" })).toBeNull();
    expect(screen.getByRole("link", { name: "Back to lesson plan" })).toBeInTheDocument();
  });

  it("does not claim to be preparing a question once the round is over", async () => {
    renderFinished(DUE);
    await waitFor(() => expect(screen.queryByText("Preparing your practice…")).toBeNull());
  });

  it("drops the question heading when reopened with no question left to show", async () => {
    renderFinished(DUE);
    await screen.findByRole("button", { name: "Next question" });
    expect(screen.queryByRole("heading", { name: "Your turn" })).toBeNull();
  });
});
