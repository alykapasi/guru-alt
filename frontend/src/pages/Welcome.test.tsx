import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { Welcome } from "./Welcome";

/** Setting up a first lesson takes a while, so the learner may leave before it is ready. The
 * API is stubbed; the page and the router are real. */

const calls = vi.hoisted(() => ({
  planned: () => {},
  post: vi.fn(),
  createConversation: vi.fn(),
}));

vi.mock("../api/client", () => ({ api: { POST: calls.post } }));
vi.mock("../api/hooks", () => ({
  useCreateConversation: () => ({ mutateAsync: calls.createConversation }),
}));
vi.mock("../api/onboarding", () => ({
  useGoalSession: () => ({ data: "g-1" }),
  useGenerateCurriculum: () => ({
    mutateAsync: async () => ({ subject_name: "Algebra", topics: [], proposal_id: "p-1" }),
  }),
  useCommitSubject: () => ({ mutateAsync: async () => ({ id: "s-1" }) }),
}));
vi.mock("../components/subject-wizard/GoalStep", () => ({
  GoalStep: ({ onGoalCommitted }: { onGoalCommitted: (goal: string) => void }) => (
    <button onClick={() => onGoalCommitted("Learn algebra")}>Agree goal</button>
  ),
}));

function renderWelcome() {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={["/app/welcome"]}>
        <Link to="/app/lessons">Leave</Link>
        <Routes>
          <Route path="/app/welcome" element={<Welcome />} />
          <Route path="/app/lessons" element={<p>Today</p>} />
          <Route path="/app/lessons/session/:id" element={<p>The lesson</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const finishPlanning = () => act(async () => calls.planned());

beforeEach(() => {
  calls.createConversation.mockReset().mockResolvedValue({ id: "c-1" });
  calls.post.mockReset().mockReturnValue(
    new Promise((resolve) => {
      calls.planned = () => resolve({});
    }),
  );
});

describe("setting up a first lesson", () => {
  it("opens the lesson when it is ready", async () => {
    renderWelcome();
    await userEvent.click(screen.getByRole("button", { name: "Agree goal" }));
    await finishPlanning();
    expect(await screen.findByText("The lesson")).toBeInTheDocument();
  });

  it("leaves a learner who has gone elsewhere where they are", async () => {
    renderWelcome();
    await userEvent.click(screen.getByRole("button", { name: "Agree goal" }));
    await userEvent.click(screen.getByRole("link", { name: "Leave" }));
    await finishPlanning();
    expect(screen.getByText("Today")).toBeInTheDocument();
    expect(calls.createConversation).not.toHaveBeenCalled();
  });

  it("does not pull them back when they leave as the lesson is being opened", async () => {
    let opened: (conversation: { id: string }) => void = () => {};
    calls.createConversation.mockReturnValue(new Promise((resolve) => (opened = resolve)));
    renderWelcome();
    await userEvent.click(screen.getByRole("button", { name: "Agree goal" }));
    await finishPlanning();
    await userEvent.click(screen.getByRole("link", { name: "Leave" }));
    await act(async () => opened({ id: "c-1" }));
    expect(screen.getByText("Today")).toBeInTheDocument();
  });
});
