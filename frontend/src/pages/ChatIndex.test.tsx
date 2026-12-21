import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation, useParams } from "react-router-dom";
import { ChatIndex } from "./ChatIndex";

/** The Chat tab resumes a chat. A practice session is the Lessons page's, and landing in one
 * from Chat put the learner in practice without their asking. */

function conversation(id: string, kind: string) {
  return { id, kind, title: null, subject_id: null, created_at: "2026-11-01T00:00:00Z" };
}

function Opened() {
  return <p>{`opened ${useParams().id}${useLocation().search}`}</p>;
}

function json(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

/** `created` answers the request for a new chat, whenever the test lets it. */
function renderAt(conversations: unknown[], created?: Promise<Response>) {
  vi.stubGlobal(
    "fetch",
    vi.fn((request: Request) =>
      request.method === "POST" && created
        ? created
        : Promise.resolve(json({ conversations, has_more: false })),
    ),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <MemoryRouter initialEntries={["/app/chat"]}>
      <QueryClientProvider client={client}>
        <Routes>
          <Route path="/app/chat" element={<ChatIndex />} />
          <Route path="/app/chat/:id" element={<Opened />} />
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  );
  return client;
}

beforeEach(() => {
  vi.restoreAllMocks();
});

describe("opening the Chat tab", () => {
  it("skips a newer practice session and resumes the latest chat", async () => {
    renderAt([conversation("p-1", "session"), conversation("c-1", "chat")]);
    expect(await screen.findByText("opened c-1")).toBeInTheDocument();
  });

  it("does not open a practice session when there is no chat", async () => {
    renderAt([conversation("p-1", "session")]);
    expect(await screen.findByText(/Start a conversation/)).toBeInTheDocument();
    expect(screen.queryByText(/opened/)).toBeNull();
  });

  it("keeps the way in chosen when the new chat is listed before it opens", async () => {
    let answer: (response: Response) => void = () => {};
    const conversations: unknown[] = [];
    const client = renderAt(conversations, new Promise((resolve) => (answer = resolve)));
    await userEvent.click(await screen.findByRole("button", { name: /Explain this/ }));

    conversations.push(conversation("c-9", "chat"));
    await client.invalidateQueries({ queryKey: ["conversations"] });
    await waitFor(() => expect(client.isFetching()).toBe(0));
    expect(screen.queryByText(/opened/)).toBeNull();

    answer(json(conversation("c-9", "chat")));
    expect(await screen.findByText("opened c-9?door=explain")).toBeInTheDocument();
  });
});
