import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MessageList } from "./MessageList";
import type { components } from "../../api/schema";

type Message = components["schemas"]["MessageRead"];

/** The transcript is a bounded page now (S62), so the reader needs a way back through it —
 * and reaching for it must not cost them their place. */

function message(id: string, content: string): Message {
  return {
    id,
    role: "user",
    content,
    citations: null,
    check_result: null,
    created_at: "2026-01-01T00:00:00Z",
  } as unknown as Message;
}

function renderList(props: Partial<Parameters<typeof MessageList>[0]> = {}) {
  return render(
    <MessageList
      messages={[message("m1", "first"), message("m2", "second")]}
      pending={null}
      goal={null}
      awaitingGoalAccept={false}
      onAcceptGoal={() => {}}
      onCitationClick={() => {}}
      {...props}
    />,
  );
}

it("labels administrator messages and replies in persisted history", () => {
  const admin = { ...message("admin", "Admin request"), admin_actor_id: "actor" };
  const reply = {
    ...message("reply", "Admin response"),
    role: "assistant",
    admin_action_id: "action",
  };
  renderList({ messages: [admin, reply] });
  expect(screen.getByText("Admin")).toBeInTheDocument();
  expect(screen.getByText("Reply to admin")).toBeInTheDocument();
});

describe("a reply past the length limit (W9)", () => {
  const long = ["First.", "Second.", "Third."].map((n) => `${n} ${"word ".repeat(100)}`);
  const reply = { ...message("r1", long.join("\n\n")), role: "assistant" };
  const arriving = { userContent: "Why?", assistantText: long.join("\n\n"), toolCalls: [] };

  it("shows the first part and gives the rest on request, losing nothing", async () => {
    renderList({ messages: [reply] });
    expect(screen.getByText(/First\./)).toBeInTheDocument();
    expect(screen.queryByText(/Second\./)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Keep going" }));
    await userEvent.click(screen.getByRole("button", { name: "Keep going" }));
    expect(screen.getByText(/Third\./)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Keep going" })).toBeNull();
  });

  it("keeps open what was opened while the reply was still arriving", async () => {
    const props = {
      goal: null,
      awaitingGoalAccept: false,
      onAcceptGoal: () => {},
      onCitationClick: () => {},
    };
    const { rerender } = render(<MessageList {...props} messages={[]} pending={arriving} />);
    await userEvent.click(screen.getByRole("button", { name: "Keep going" }));
    rerender(<MessageList {...props} messages={[reply]} pending={null} />);
    expect(screen.getByText(/Second\./)).toBeInTheDocument();
    expect(screen.queryByText(/Third\./)).toBeNull();
  });
});

describe("MessageList", () => {
  it("offers no way back when the page is the whole conversation", () => {
    renderList({ hasEarlier: false });
    expect(screen.queryByRole("button", { name: /load earlier/i })).toBeNull();
  });

  it("offers to load earlier messages when older ones exist", () => {
    renderList({ hasEarlier: true });
    expect(screen.getByRole("button", { name: /load earlier messages/i })).toBeTruthy();
  });

  it("asks for the older page when the control is used", async () => {
    const onLoadEarlier = vi.fn();
    renderList({ hasEarlier: true, onLoadEarlier });

    await userEvent.click(screen.getByRole("button", { name: /load earlier messages/i }));

    expect(onLoadEarlier).toHaveBeenCalledTimes(1);
  });

  it("does not let the reader ask twice while the page is in flight", () => {
    renderList({ hasEarlier: true, isLoadingEarlier: true });
    const button = screen.getByRole("button", { name: /loading/i }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
  });

  it("still renders the messages it was given", () => {
    renderList({ hasEarlier: true });
    expect(screen.getByText("first")).toBeTruthy();
    expect(screen.getByText("second")).toBeTruthy();
  });
});

it("is a log that does not read tokens aloud", () => {
  renderList();
  expect(screen.getByRole("log", { name: "Conversation" })).toHaveAttribute("aria-live", "off");
});

describe("a reply still arriving", () => {
  const pending = {
    userContent: "How do I convert these?",
    assistantText: "**Example:**\n3 m is 300 cm.\n\n**Check your units.**\nBoth are metres.",
    toolCalls: [],
  };

  it("is prose, even when it uses a lesson's headings", () => {
    renderList({ pending });
    expect(screen.queryByRole("region", { name: "Example" })).toBeNull();
    expect(screen.getByRole("log")).toHaveTextContent("Check your units.");
  });

  it("is read as a lesson when the page says it is one", () => {
    renderList({ pending, pendingIsLesson: true });
    expect(screen.getByRole("region", { name: "Example" })).toBeInTheDocument();
  });
});
