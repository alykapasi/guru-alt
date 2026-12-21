import { beforeEach, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { NoteView } from "./NoteView";

const authored = "# 私の notes 🧠\n\n```unclosed\nliteral";
const generated = "## Automatic additions\n\n**New learning**";
const note = {
  topic_id: "topic",
  topic_name: "Trigonometry",
  content_md: authored + "\n\n" + generated,
  learner_authored_md: authored,
  generated_md: generated,
  format: null,
  effective_format: "outline",
  stale: false,
  revision_ordinal: 3,
  updated_at: null,
};
function renderPage() {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={["/notes/topic"]}>
        <Routes>
          <Route path="/notes/:topicId" element={<NoteView />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
beforeEach(() => vi.restoreAllMocks());
it("is headed by the topic it is the note for", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(() =>
      Promise.resolve(
        new Response(JSON.stringify(note), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      ),
    ),
  );
  renderPage();
  expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent("Trigonometry");
});
it("keeps automatic additions outside an unclosed learner code fence", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(() =>
      Promise.resolve(
        new Response(JSON.stringify(note), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      ),
    ),
  );
  renderPage();
  expect(await screen.findByRole("heading", { name: "Automatic additions" })).toBeInTheDocument();
  expect(screen.getByText("New learning").tagName).toBe("STRONG");
});
it("edits exact authored text and only adopts additions explicitly", async () => {
  const fetchMock = vi.fn((input: Request | string, init?: RequestInit) => {
    void input;
    void init;
    return Promise.resolve(
      new Response(JSON.stringify(note), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
  });
  vi.stubGlobal("fetch", fetchMock);
  renderPage();
  await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
  expect(screen.getByRole("textbox")).toHaveValue(authored);
  await userEvent.click(screen.getByRole("button", { name: "Include additions to edit them" }));
  expect(screen.getByRole("textbox")).toHaveValue(authored + "\n\n" + generated);
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(true),
  );
  const request = fetchMock.mock.calls.find(([, init]) => init?.method === "PUT")![1]!;
  expect(JSON.parse(request.body as string)).toEqual({
    content_md: authored + "\n\n" + generated,
    include_generated: true,
    expected_revision_ordinal: 3,
  });
});

/** Each view answers for itself, so which one was asked for is visible in what is shown. */
function twoViews(over: Partial<Record<"focus" | "full", object>> = {}) {
  const calls: { method: string; url: string; body: string }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((input: string, init?: RequestInit) => {
      calls.push({ method: init?.method ?? "GET", url: input, body: String(init?.body ?? "") });
      const view = input.includes("view=focus") ? "focus" : "full";
      const body = {
        ...note,
        learner_authored_md: null,
        has_focus: true,
        content_md: view === "focus" ? "Only the shaky part." : "Every single thing.",
        ...over[view],
      };
      return Promise.resolve(
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      );
    }),
  );
  renderPage();
  return calls;
}

it("opens on what still needs work, with everything one click away (W10)", async () => {
  twoViews();
  expect(await screen.findByText("Only the shaky part.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Everything" }));
  expect(await screen.findByText("Every single thing.")).toBeInTheDocument();
  expect(screen.queryByText("Only the shaky part.")).toBeNull();
});

it("edits the whole note even from the shortened view, so saving loses nothing (W10)", async () => {
  const calls = twoViews();
  await screen.findByText("Only the shaky part.");
  await userEvent.click(screen.getByRole("button", { name: "Edit" }));
  expect(await screen.findByRole("textbox", { name: "Your note" })).toHaveValue(
    "Every single thing.",
  );
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  const saved = calls.find((c) => c.method === "PUT");
  expect(JSON.parse(saved!.body).content_md).toBe("Every single thing.");
});

it("offers no choice of view where nothing would be left out (W10)", async () => {
  twoViews({ focus: { has_focus: false } });
  await screen.findByText("Only the shaky part.");
  expect(screen.queryByRole("button", { name: "Everything" })).toBeNull();
});

it("writes up a view the first time it is opened, and only that one (W10)", async () => {
  const calls = twoViews({ full: { stale: true } });
  await screen.findByText("Only the shaky part.");
  expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
  await userEvent.click(screen.getByRole("button", { name: "Everything" }));
  await waitFor(() =>
    expect(calls.filter((c) => c.method === "POST").map((c) => c.url)).toEqual([
      expect.stringContaining("/note/refresh?view=full"),
    ]),
  );
});
