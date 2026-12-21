import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AttemptPhotos } from "./AttemptPhotos";

function show(photos: object[]) {
  const deleted: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: Request | string) => {
      if (typeof input === "string") return new Response(null, { status: 404 });
      if (input.method === "DELETE") {
        deleted.push(input.url);
        photos.length = 0;
        return new Response(null, { status: 204 });
      }
      return new Response(JSON.stringify(photos), {
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AttemptPhotos />
    </QueryClientProvider>,
  );
  return deleted;
}

describe("AttemptPhotos", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("deletes a photo only after saying what goes and what stays", async () => {
    const deleted = show([
      {
        id: "p1",
        item_id: null,
        marked: true,
        created_at: "2026-12-21T10:00:00Z",
        file_path: "/api/v1/attempt-photos/p1/file",
      },
    ]);
    await userEvent.click(await screen.findByRole("button", { name: /Delete the photo/ }));
    expect(screen.getByText(/What it was marked stays/)).toBeInTheDocument();
    expect(deleted).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Delete photo" }));
    await waitFor(() => expect(screen.queryByText("Photos of your work")).toBeNull());
    expect(deleted[0]).toMatch(/attempt-photos\/p1$/);
  });

  it("says nothing when there are none", async () => {
    show([]);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(screen.queryByText("Photos of your work")).toBeNull();
  });
});
