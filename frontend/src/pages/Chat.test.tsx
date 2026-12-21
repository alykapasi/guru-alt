import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { Chat } from "./Chat";

/** The ways into a chat (W9). An empty chat offers them, and the message box is never taken away. */

const chat = vi.hoisted(() => ({ state: {} as Record<string, unknown>, send: vi.fn() }));
vi.mock("../hooks/useChatConversation", () => ({ useChatConversation: () => chat.state }));
vi.mock("../api/hooks", () => ({
  usePracticeAction: () => ({ mutate: vi.fn(), isPending: false }),
  useArchive: () => ({ mutate: vi.fn(), isPending: false }),
}));

function open(at: string, state: Record<string, unknown> = {}) {
  chat.state = {
    conversation: { id: "c-1", kind: "chat", subject_id: "s-1" },
    messages: [],
    isLoadingMessages: false,
    pending: null,
    error: null,
    send: chat.send,
    ...state,
  };
  return render(
    <MemoryRouter initialEntries={[at]}>
      <Routes>
        <Route path="/chat/:conversationId" element={<Chat />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => chat.send.mockReset());

describe("a chat with nothing in it yet", () => {
  it("asks for the thing to explain, and sends it as that", async () => {
    open("/chat/c-1");
    await userEvent.click(screen.getByRole("button", { name: /Explain this/ }));
    const box = screen.getByPlaceholderText("What should I explain?");
    expect(box).toHaveFocus();
    await userEvent.type(box, "Eigenvalues{Enter}");
    expect(chat.send).toHaveBeenCalledExactlyOnceWith("Eigenvalues", {
      mode: "chat",
      door: "explain",
    });
  });

  it("starts at once when nothing more is needed", async () => {
    open("/chat/c-1");
    await userEvent.click(screen.getByRole("button", { name: /Quiz me/ }));
    expect(chat.send).toHaveBeenCalledExactlyOnceWith("Quiz me.", { mode: "chat", door: "quiz" });
  });

  it("starts on the way in chosen elsewhere, once", () => {
    open("/chat/c-1?door=teach_back");
    expect(chat.send).toHaveBeenCalledExactlyOnceWith("Let me teach it back to you.", {
      mode: "chat",
      door: "teach_back",
    });
  });

  it("can be ignored: a plain message is a plain message", async () => {
    open("/chat/c-1");
    await userEvent.type(screen.getByRole("textbox"), "Hello{Enter}");
    expect(chat.send).toHaveBeenCalledExactlyOnceWith("Hello", { mode: "chat", door: undefined });
  });

  it("keeps what was typed while the chat was still opening, and when a way in is chosen", async () => {
    const at = (state: Record<string, unknown>) => {
      chat.state = { ...chat.state, ...state };
      return (
        <MemoryRouter initialEntries={["/chat/c-1"]}>
          <Routes>
            <Route path="/chat/:conversationId" element={<Chat />} />
          </Routes>
        </MemoryRouter>
      );
    };
    const { rerender } = open("/chat/c-1", { isLoadingMessages: true });
    await userEvent.type(screen.getByRole("textbox"), "Why does ice float?");
    rerender(at({ isLoadingMessages: false }));
    expect(screen.getByRole("textbox")).toHaveValue("Why does ice float?");
    await userEvent.click(screen.getByRole("button", { name: /Explain this/ }));
    expect(screen.getByRole("textbox")).toHaveValue("Why does ice float?");
    expect(screen.getByRole("textbox")).toHaveFocus();
  });

  it("offers nothing marked where there is no subject to mark it for", () => {
    open("/chat/c-1", { conversation: { id: "c-1", kind: "chat", subject_id: null } });
    expect(screen.getByRole("button", { name: /Help with a problem/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Quiz me|Let me teach it/ })).toBeNull();
  });
});

it("does not start again on a chat that has begun", () => {
  open("/chat/c-1?door=quiz", {
    messages: [{ id: "m1", role: "user", content: "Quiz me.", citations: [] }],
  });
  expect(chat.send).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: /Quiz me/ })).toBeNull();
});
