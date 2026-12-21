import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { PerformancePanel } from "./PerformancePanel";
import type { ItemEvent } from "../../api/sse";

const task = (shown_by: string): ItemEvent => ({
  id: "11111111-1111-1111-1111-111111111111",
  item_type: "performance",
  stem: "Do this for real: **Poach one egg**",
  difficulty: 0,
  rubric_id: null,
  kcs: [],
  presentation: { shown_by, criteria: ["The white is fully set", "The yolk is still runny"] },
});

const photo = (id: string, over: object = {}) => ({
  id,
  item_id: task("photo").id,
  marked: false,
  created_at: "2026-12-21T10:00:00Z",
  file_path: `/api/v1/attempt-photos/${id}/file`,
  ...over,
});

/** The server: a list that uploads add to and deletes take from. */
function serve(photos: ReturnType<typeof photo>[], refusal?: { status: number; detail: string }) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: Request | string, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.url;
      const method = typeof input === "string" ? (init?.method ?? "GET") : input.method;
      if (url.endsWith("/file")) return new Response(new Blob(["jpeg"]));
      if (method === "DELETE") {
        const at = photos.findIndex((p) => url.endsWith(p.id));
        photos.splice(at, 1);
        return new Response(null, { status: 204 });
      }
      if (method === "POST") {
        if (refusal) {
          return new Response(JSON.stringify({ detail: refusal.detail }), {
            status: refusal.status,
          });
        }
        photos.unshift(photo(`new-${photos.length}`));
        return new Response(JSON.stringify(photos[0]), { status: 201 });
      }
      return new Response(JSON.stringify(photos), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
}

function show(shownBy = "photo", disabled = false) {
  const onSendPhotos = vi.fn();
  const onRate = vi.fn();
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <PerformancePanel
        item={task(shownBy)}
        onSendPhotos={onSendPhotos}
        onRate={onRate}
        disabled={disabled}
      />
    </QueryClientProvider>,
  );
  return { onSendPhotos, onRate };
}

const jpeg = () => new File(["x"], "egg.jpg", { type: "image/jpeg" });

describe("PerformancePanel", () => {
  beforeEach(() => {
    URL.createObjectURL = vi.fn(() => "blob:egg");
    URL.revokeObjectURL = vi.fn();
  });
  afterEach(() => vi.unstubAllGlobals());

  it("says what will be checked, then sends the photos added for this task", async () => {
    serve([
      photo("someone-elses-task", { item_id: "other" }),
      photo("already-checked", { marked: true }),
    ]);
    const { onSendPhotos } = show();
    expect(screen.getByText("The white is fully set")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /check my/i })).toBeNull();

    await userEvent.upload(screen.getByLabelText("Add a photo"), jpeg());
    await userEvent.click(await screen.findByRole("button", { name: "Check my photo" }));
    expect(onSendPhotos).toHaveBeenCalledWith(["new-2"]);
  });

  it("keeps the photos it was given to add to, up to three", async () => {
    serve([photo("c"), photo("b")]);
    const { onSendPhotos } = show();
    await userEvent.upload(await screen.findByLabelText("Add another photo"), jpeg());
    await waitFor(() => expect(screen.queryByLabelText("Add another photo")).toBeNull());
    await userEvent.click(screen.getByRole("button", { name: "Remove photo 1" }));
    await screen.findByLabelText("Add another photo");
    await userEvent.click(screen.getByRole("button", { name: "Check my photos" }));
    expect(onSendPhotos).toHaveBeenCalledWith(["c", "new-2"]);
  });

  it("gives the server's own reason for refusing a photo", async () => {
    serve([], { status: 409, detail: "You've already had that photo marked." });
    show();
    await userEvent.upload(screen.getByLabelText("Add a photo"), jpeg());
    expect(await screen.findByRole("alert")).toHaveTextContent("already had that photo marked");
  });

  it("takes the learner's word only once asked, and says it doesn't count", async () => {
    serve([]);
    const { onRate } = show();
    expect(screen.queryByRole("button", { name: "It went well" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /have no photo/ }));
    expect(screen.getByText(/doesn't count as shown/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "It went well" }));
    expect(onRate).toHaveBeenCalledWith(3);
  });

  it("asks for no photo of what a photo can't show", () => {
    serve([]);
    show("video");
    expect(screen.getByText(/can't check this yet/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Add a photo")).toBeNull();
    expect(screen.getByRole("button", { name: "I struggled" })).toBeEnabled();
  });

  it("sends nothing while a turn is running", async () => {
    serve([photo("a")]);
    show("photo", true);
    expect(await screen.findByRole("button", { name: "Check my photo" })).toBeDisabled();
    expect(screen.getByLabelText("Add another photo")).toBeDisabled();
  });
});
