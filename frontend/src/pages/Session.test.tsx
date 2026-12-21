import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { Session } from "./Session";
import { setViewportWide } from "../test/viewport";

/** The session page's own decisions about practice (S52): what it lets the learner do while
 * practice is paused, and what it shows once a resume finds the question gone. The hooks it
 * reads are stubbed — this pins the page's wiring, not the transport underneath it. */

const chat = vi.hoisted(() => ({
  state: {} as Record<string, unknown>,
  openCitation: undefined as undefined | ((c: unknown) => void),
}));
const practice = vi.hoisted(() => ({ mutate: vi.fn() }));

vi.mock("../hooks/useChatConversation", () => ({
  useChatConversation: () => chat.state,
}));
vi.mock("../api/hooks", () => ({
  usePracticeAction: () => ({ mutate: practice.mutate, isPending: false }),
  useKC: () => ({ data: undefined }),
}));
vi.mock("../components/chat/MessageList", () => ({
  MessageList: ({ onCitationClick }: { onCitationClick: (c: unknown) => void }) => {
    chat.openCitation = onCitationClick;
    return null;
  },
}));
vi.mock("../components/chat/CitationPane", () => ({ CitationPane: () => <p>citation</p> }));
vi.mock("../components/lessons/ItemPanel", () => ({
  ItemPanel: ({ ratingDisabled, finished }: { ratingDisabled?: boolean; finished?: boolean }) => (
    <div
      data-testid="item-panel"
      data-rating-disabled={String(!!ratingDisabled)}
      data-finished={String(!!finished)}
    />
  ),
}));

function conversation(overrides: Record<string, unknown>) {
  chat.state = {
    messages: [{ id: "m-1" }],
    isLoadingMessages: false,
    hasEarlierMessages: false,
    isLoadingEarlier: false,
    loadEarlierMessages: vi.fn(),
    pending: null,
    error: null,
    canRetry: false,
    retry: vi.fn(),
    item: null,
    sessionDetail: null,
    awaitingReply: false,
    practicePaused: false,
    applyPracticeState: vi.fn(),
    send: vi.fn(),
    ...overrides,
  };
}

function renderSession() {
  return render(
    <MemoryRouter initialEntries={["/session/conv-1"]}>
      <Routes>
        <Route path="/session/:conversationId" element={<Session />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  practice.mutate.mockReset();
});

describe("a finished practice round", () => {
  it("stays finished when reopened: no second answer is taken", () => {
    conversation({ practiceEnded: true });
    renderSession();
    expect(screen.getByRole("textbox")).toBeDisabled();
    expect(screen.getByTestId("item-panel")).toHaveAttribute("data-finished", "true");
  });
});

describe("Session while practice is paused", () => {
  it("disables rating: a rating sent now would go to the tutor, not be graded", () => {
    conversation({ practicePaused: true });
    renderSession();
    expect(screen.getByTestId("item-panel")).toHaveAttribute("data-rating-disabled", "true");
  });

  it("allows rating when practice is live", () => {
    conversation({ awaitingReply: true });
    renderSession();
    expect(screen.getByTestId("item-panel")).toHaveAttribute("data-rating-disabled", "false");
  });

  it("shows only the ended notice once a resume finds the question gone", async () => {
    conversation({ practicePaused: true });
    practice.mutate.mockImplementation(
      (_action: string, opts?: { onSuccess?: (state: unknown) => void }) =>
        opts?.onSuccess?.({ phase: "chatting", item: null, prompt: null, ended: true }),
    );
    const view = renderSession();
    await userEvent.click(screen.getByRole("button", { name: "Back to the question" }));
    // The conversation has moved back to chatting by the time the notice shows.
    conversation({});
    view.rerender(
      <MemoryRouter initialEntries={["/session/conv-1"]}>
        <Routes>
          <Route path="/session/:conversationId" element={<Session />} />
        </Routes>
      </MemoryRouter>,
    );
    // On screen in the strip, and said once to a screen reader through the status region (S53).
    expect(
      await screen.findByText("That question no longer fits your plan, so practice ended.", {
        selector: "p",
      }),
    ).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "That question no longer fits your plan, so practice ended.",
    );
    expect(screen.queryByText("Practice paused")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Back to the question" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Skip it" })).not.toBeInTheDocument();
  });
});

const ITEM = { id: "i1", item_type: "free_response", stem: "What is an eigenvalue?", kcs: [] };

describe("Session layout", () => {
  it("keeps the question in the right-hand column when wide", () => {
    setViewportWide(true);
    conversation({ item: ITEM, awaitingReply: true });
    renderSession();
    expect(screen.getByRole("complementary", { name: "Practice question" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show question" })).toBeNull();
  });

  it("pins the question above the composer when narrow, with the full panel a tap away", async () => {
    conversation({ item: ITEM, awaitingReply: true });
    renderSession();
    expect(await screen.findByText("What is an eigenvalue?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show question" }));
    expect(screen.getByRole("dialog", { name: "Practice question" })).toHaveAttribute("data-modal");
  });

  it("stacks a citation sheet over an open question sheet", () => {
    conversation({ item: ITEM, awaitingReply: true });
    renderSession();
    fireEvent.click(screen.getByRole("button", { name: "Show question" }));
    act(() => chat.openCitation?.({ marker: 1, chunk_id: "k", source_id: "s" }));
    expect(screen.getByRole("dialog", { name: "Source" })).toHaveAttribute("data-modal");
    expect(screen.getByRole("dialog", { name: "Practice question" })).toHaveAttribute("data-modal");
  });
});

describe("focus mode", () => {
  it("leaves for the session's own subject and says where in the round the learner is", () => {
    conversation({
      conversation: { subject_id: "s-9", title: "Practice: Eigenvalues" },
      item: { id: "i-1", kcs: [], stem: "What is an eigenvalue?", item_type: "free_response" },
      awaitingReply: true,
    });
    render(
      <MemoryRouter initialEntries={["/app/lessons/session/c-1"]}>
        <Routes>
          <Route path="/app/lessons/session/:conversationId" element={<Session />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByRole("link", { name: "Leave the lesson" })).toHaveAttribute(
      "href",
      "/app/lessons?subject=s-9",
    );
    expect(screen.getByText("Eigenvalues")).toBeInTheDocument();
    const spine = screen.getByRole("list", { name: "Where you are" });
    expect(spine.querySelector('[aria-current="step"]')).toHaveTextContent("Your answer");
  });
});
