import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { Session } from "./Session";
import { setViewportWide } from "../test/viewport";

/** The first lesson (Stage C): the choices it offers, what it notes from them, and that the
 * note is offered back as settings and saved only when the learner keeps it. The transport is
 * stubbed; the page, the lesson blocks and the note are real. */

const chat = vi.hoisted(() => ({ state: {} as Record<string, unknown> }));
const prefs = vi.hoisted(() => ({ save: vi.fn(), claim: vi.fn() }));

vi.mock("../hooks/useChatConversation", () => ({
  useChatConversation: () => chat.state,
}));
vi.mock("../api/hooks", () => ({
  usePracticeAction: () => ({ mutate: vi.fn(), isPending: false }),
  useKC: () => ({ data: { name: "Slope" } }),
  usePreferences: () => ({
    data: [
      { key: "guidance", label: "Guidance", options: ["guided", "exploration"] },
      {
        key: "explanation_level",
        label: "Explanation level",
        options: ["auto", "introductory", "standard", "advanced"],
      },
      { key: "hints", label: "Hints", options: ["auto", "fewer", "some", "more"] },
    ],
  }),
  useStateClaim: () => ({ mutate: prefs.claim }),
  useLessonPlan: () => ({ data: undefined, isLoading: false }),
  useCreateConversation: () => ({ mutate: vi.fn(), isPending: false }),
  useSetPreference: () => ({ mutateAsync: prefs.save, isPending: false }),
}));

vi.mock("../hooks/useStartingPoint", () => ({
  useStartingPoint: () => ({
    asked: null,
    running: false,
    saying: null,
    error: null,
    act: vi.fn(),
    retry: vi.fn(),
  }),
}));

const LESSON = {
  id: "m-lesson",
  role: "assistant",
  content: "",
  citations: [],
  blocks: [
    { kind: "idea", title: "What slope is", body: "Rise over run.", steps: [] },
    {
      kind: "example",
      title: "Two points",
      body: "",
      steps: ["Rise is 4.", "Run is 2.", "So the slope is 2."],
    },
    { kind: "check", title: "", body: "Find the slope through (0,0) and (3,9).", steps: [] },
  ],
};

function session(messages: unknown[]) {
  chat.state = {
    messages,
    isLoadingMessages: false,
    hasEarlierMessages: false,
    isLoadingEarlier: false,
    loadEarlierMessages: vi.fn(),
    pending: null,
    error: null,
    canRetry: false,
    retry: vi.fn(),
    item: { kcs: [{ kc_id: "kc-1" }], stem: "Find the slope through (0,0) and (3,9)." },
    sessionDetail: null,
    awaitingReply: true,
    practicePaused: false,
    applyPracticeState: vi.fn(),
    conversation: { subject_id: "s-1", title: "First lesson: Algebra" },
    send: vi.fn(),
  };
}

function renderFirstLesson() {
  return render(
    <MemoryRouter initialEntries={["/session/conv-1?first=1"]}>
      <Routes>
        <Route path="/session/:conversationId" element={<Session />} />
      </Routes>
    </MemoryRouter>,
  );
}

const note = () => screen.getByRole("region", { name: "What I'm noticing" });

beforeEach(() => {
  sessionStorage.clear();
  prefs.save.mockReset();
  prefs.claim.mockReset();
  localStorage.clear();
  setViewportWide(true);
});

describe("the first lesson", () => {
  it("lets the learner try first, holding the worked example until they have answered", async () => {
    session([LESSON]);
    renderFirstLesson();
    expect(within(note()).getByText(/and start from there/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Let me try first" }));

    expect(screen.getByRole("region", { name: "Your turn" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Example" })).toBeNull();
    expect(within(note()).getByText("You chose to try it yourself first.")).toBeInTheDocument();
    // A starting guess in the profile, never a setting that would stop Guru adapting (W9).
    expect(prefs.claim).toHaveBeenCalledExactlyOnceWith("i_lead");
    expect(prefs.save).not.toHaveBeenCalled();
  });

  it("notes an example asked for, a pitch, and a held-back step opened", async () => {
    session([LESSON]);
    renderFirstLesson();

    await userEvent.click(screen.getByRole("button", { name: "Too much" }));
    expect(screen.getByRole("button", { name: "Too much" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await userEvent.click(screen.getByRole("button", { name: "Show me an example" }));
    await userEvent.click(screen.getByRole("button", { name: "Show this step" }));

    expect(within(note()).getByText("The opening idea was a lot at once.")).toBeInTheDocument();
    expect(
      within(note()).getByText("You wanted to see an example before trying."),
    ).toBeInTheDocument();
    expect(within(note()).getByText("You opened the step I held back.")).toBeInTheDocument();
  });

  it("offers the notes back as settings once the answer is marked, saving only on keep", async () => {
    sessionStorage.setItem(
      "guru:first-lesson:conv-1",
      JSON.stringify({ noticed: { guidance: "exploration", explanation_level: "advanced" } }),
    );
    session([
      LESSON,
      { id: "m-answer", role: "user", content: "3", citations: [] },
      {
        id: "m-feedback",
        role: "assistant",
        content: "Right.",
        citations: [],
        check_result: { score: 1, passed: true, components: [] },
      },
    ]);
    renderFirstLesson();

    const card = screen.getByRole("region", { name: "Here's what I noticed" });
    // The learner can change what was inferred before keeping it.
    await userEvent.selectOptions(within(card).getByLabelText("Explanation level"), "standard");
    expect(prefs.save).not.toHaveBeenCalled();

    await userEvent.click(within(card).getByRole("button", { name: "Keep this setting" }));

    expect(prefs.save).toHaveBeenCalledWith({ key: "explanation_level", value: "standard" });
    expect(prefs.save).toHaveBeenCalledTimes(1); // the guess is not one of the settings
    expect(await screen.findByText(/Saved\. You can change these/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "See your plan" })).toHaveAttribute(
      "href",
      "/app/lessons?subject=s-1",
    );
  });

  it("saves nothing when the learner says not now", async () => {
    sessionStorage.setItem(
      "guru:first-lesson:conv-1",
      JSON.stringify({ noticed: { guidance: "guided", hints: "more" } }),
    );
    session([
      LESSON,
      { id: "m-answer", role: "user", content: "3", citations: [] },
      {
        id: "m-feedback",
        role: "assistant",
        content: "Right.",
        citations: [],
        check_result: { score: 1, passed: true, components: [] },
      },
    ]);
    renderFirstLesson();

    await userEvent.click(screen.getByRole("button", { name: "Not now" }));
    expect(prefs.save).not.toHaveBeenCalled();
    expect(screen.getByText(/No settings saved/)).toBeInTheDocument();
  });
});

describe("what stands out in a session (W9)", () => {
  const primary = () =>
    [...document.querySelectorAll(".btn-primary")].map((b) => b.textContent?.trim());

  it("has one main button once the round is over, and it is not about settings", () => {
    sessionStorage.setItem(
      "guru:first-lesson:conv-1",
      JSON.stringify({ noticed: { guidance: "guided", explanation_level: "standard" } }),
    );
    session([LESSON]);
    chat.state.sessionDetail = "mastered";
    renderFirstLesson();
    expect(primary()).toHaveLength(1);
    expect(screen.queryByPlaceholderText("Your answer…")).toBeNull();
  });

  it("puts what comes next in a phone's view when a finished lesson is reopened", () => {
    setViewportWide(false);
    session([LESSON]);
    chat.state.item = null;
    chat.state.awaitingReply = false;
    chat.state.practiceEnded = true;
    renderFirstLesson();
    const next = screen.getByRole("region", { name: "What's next" });
    expect(within(next).getByRole("link", { name: "Back to lesson plan" })).toBeInTheDocument();
    expect(screen.queryByText("Preparing your practice…")).toBeNull();
  });

  it("explains a first question beside it, and not in the next session", async () => {
    session([LESSON]);
    const { unmount } = renderFirstLesson();
    expect(screen.queryByRole("note")).toBeNull(); // the question is not up yet
    await userEvent.click(screen.getByRole("button", { name: "Let me try first" }));
    expect(screen.getByRole("note")).toHaveTextContent("how Guru finds out what you know");
    unmount();
    localStorage.setItem("guru:first:your-turn", "another-session");
    renderFirstLesson();
    await userEvent.click(screen.getByRole("button", { name: "Let me try first" }));
    expect(screen.queryByRole("note")).toBeNull();
  });
});

describe("a reply still arriving in a session", () => {
  const streaming = (messages: unknown[], assistantText: string) => {
    session(messages);
    chat.state.pending = { userContent: "3", assistantText, toolCalls: [] };
  };
  const TEXT = "### Idea: Slope\nRise over run.\n\n### Example: Two points\n1. Rise is 4.";

  it("is shown as a lesson while it opens the round", () => {
    streaming([], TEXT);
    renderFirstLesson();
    expect(screen.getByRole("region", { name: "Idea" })).toBeInTheDocument();
  });

  it("is prose once the tutor has spoken, though the opening had no blocks", () => {
    streaming(
      [{ id: "m-open", role: "assistant", content: "Find the slope.", citations: [] }],
      TEXT,
    );
    renderFirstLesson();
    expect(screen.queryByRole("region", { name: "Idea" })).toBeNull();
    expect(screen.getByRole("log")).toHaveTextContent("Rise over run.");
    expect(screen.queryByRole("button", { name: "Continue" })).toBeNull();
  });
});
