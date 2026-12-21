import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { LessonStepRow } from "./LessonStepRow";
import type { components } from "../../api/schema";

type LessonStep = components["schemas"]["LessonStepRead"];

function server(outcome: "continue" | "corrected") {
  const posted: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const url = request.url;
      if (request.method === "POST") posted.push(url);
      const body = url.endsWith("/test-out")
        ? { run_id: "r", kc_id: "k", passes: 0, steps: 3, item: { id: "i1", stem: "Why?" } }
        : url.endsWith("/answer")
          ? { test_out: { outcome, message: `outcome ${outcome}` } }
          : { id: "k", name: "Slope" };
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  return posted;
}

function row(overrides: Partial<LessonStep>) {
  const step = {
    kc_id: "k",
    order: 0,
    step_type: "new",
    status: "skipped",
    passed_over: "easy",
    offer_test_out: true,
    ...overrides,
  } as LessonStep;
  return (
    <QueryClientProvider client={client}>
      <LessonStepRow step={step} subjectId="s" />
    </QueryClientProvider>
  );
}
const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

afterEach(() => vi.unstubAllGlobals());

describe("a component the plan passed over (W7)", () => {
  it("says why, and never that it was mastered", () => {
    server("continue");
    render(row({ passed_over: "placed", offer_test_out: false }));
    expect(screen.getByText("Passed over")).toBeInTheDocument();
    expect(screen.getByText(/seemed to know this already/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Test out" })).toBeNull();
  });

  it("offers a test-out and moves to the next question after a pass", async () => {
    const posted = server("continue");
    render(row({}));
    await userEvent.click(screen.getByRole("button", { name: "Test out" }));
    await userEvent.type(await screen.findByLabelText("Your answer"), "because");
    await userEvent.click(screen.getByRole("button", { name: "Check answer" }));
    await userEvent.click(await screen.findByRole("button", { name: "Next question" }));
    expect(posted.filter((u) => u.endsWith("/test-out"))).toHaveLength(2);
  });

  it("keeps the last answer's report on screen after the offer is withdrawn", async () => {
    server("corrected");
    const view = render(row({}));
    await userEvent.click(screen.getByRole("button", { name: "Test out" }));
    await userEvent.type(await screen.findByLabelText("Your answer"), "no");
    await userEvent.click(screen.getByRole("button", { name: "Check answer" }));
    expect(await screen.findByText("outcome corrected")).toBeInTheDocument();
    view.rerender(row({ status: "active", passed_over: null, offer_test_out: false }));
    expect(screen.getByText("outcome corrected")).toBeInTheDocument();
  });
});
