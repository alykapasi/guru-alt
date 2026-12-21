import { afterEach, describe, expect, it, vi } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { useStartingPoint } from "./useStartingPoint";

const ITEM = { id: "q1", item_type: "short", stem: "Why?", kcs: [] };

/** Answers each request with the next scripted reply; returns what was sent. */
function server(replies: { status: number; body: unknown }[]) {
  const sent: Record<string, unknown>[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      sent.push(await request.clone().json());
      const reply = replies[sent.length - 1];
      return new Response(JSON.stringify(reply.body), {
        status: reply.status,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  return sent;
}

function setup() {
  const onReady = vi.fn();
  const client = new QueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { onReady, ...renderHook(() => useStartingPoint("c1", onReady), { wrapper }) };
}

afterEach(() => vi.unstubAllGlobals());

describe("useStartingPoint", () => {
  it("holds the question asked, and is ready only once there is none", async () => {
    server([
      { status: 200, body: { item: ITEM, number: 1, max_questions: 5 } },
      { status: 200, body: { item: null, number: 0, max_questions: 5 } },
    ]);
    const { result, onReady } = setup();
    act(() => result.current.act("open"));
    await waitFor(() => expect(result.current.asked?.number).toBe(1));
    expect(onReady).not.toHaveBeenCalled();
    act(() => result.current.act("answer", "because"));
    await waitFor(() => expect(onReady).toHaveBeenCalledOnce());
    expect(result.current.asked).toBeNull();
  });

  it("keeps the question after a failure and resends the very same answer", async () => {
    const sent = server([
      { status: 200, body: { item: ITEM, number: 1, max_questions: 5 } },
      { status: 502, body: { detail: "automatic grading failed" } },
      { status: 200, body: { item: ITEM, number: 2, max_questions: 5 } },
    ]);
    const { result } = setup();
    act(() => result.current.act("open"));
    await waitFor(() => expect(result.current.asked).not.toBeNull());
    act(() => result.current.act("answer", "because"));
    await waitFor(() => expect(result.current.error).not.toBeNull());
    expect(result.current.asked?.number).toBe(1);
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.asked?.number).toBe(2));
    expect(sent[2]).toEqual(sent[1]);
    expect(sent[1].attempt_id).toBeTruthy();
  });
});
