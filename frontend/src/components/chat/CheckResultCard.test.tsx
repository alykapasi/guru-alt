import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { CheckResultCard } from "./CheckResultCard";
import type { CheckComponent, CheckResult } from "../../api/sse";

/** The rule these hold is that absent evidence is shown as absent. A grade the learner can
 * read is only worth having if it does not assert more than the grader actually said. */

function component(overrides: Partial<CheckComponent> = {}): CheckComponent {
  return {
    kc_id: "kc-1",
    kc_name: "Velocity",
    score: null,
    prior_ability: 0,
    ability: 0,
    uncertainty: 0.9,
    failure_kind: null,
    failure_detail: null,
    recurrence: null,
    ...overrides,
  };
}

function result(overrides: Partial<CheckResult> = {}): CheckResult {
  return {
    item_id: "item-1",
    score: 0.9,
    correct: true,
    components: [component()],
    ...overrides,
  };
}

describe("the graded-answer card", () => {
  it("says what the answer scored and whether it was marked correct", () => {
    render(<CheckResultCard result={result({ score: 0.9, correct: true })} />);
    expect(screen.getByText(/Marked correct/)).toBeInTheDocument();
    expect(screen.getByText(/scored 90%/)).toBeInTheDocument();
  });

  it("does not call a wrong answer correct", () => {
    render(<CheckResultCard result={result({ score: 0.2, correct: false })} />);
    expect(screen.getByText(/not quite yet/)).toBeInTheDocument();
    expect(screen.queryByText(/Marked correct/)).not.toBeInTheDocument();
  });

  it("shows a component's own score only when the grader produced one", () => {
    const { rerender } = render(
      <CheckResultCard result={result({ components: [component({ score: null })] })} />,
    );
    expect(screen.queryByText(/on this part/)).not.toBeInTheDocument();

    rerender(<CheckResultCard result={result({ components: [component({ score: 0.4 })] })} />);
    expect(screen.getByText(/40% on this part/)).toBeInTheDocument();
  });

  it("shows the movement in both directions, and says so when nothing moved", () => {
    const { rerender } = render(
      <CheckResultCard
        result={result({ components: [component({ prior_ability: 0, ability: 1 })] })}
      />,
    );
    expect(screen.getByText(/50% → 73%/)).toBeInTheDocument();

    rerender(
      <CheckResultCard
        result={result({ components: [component({ prior_ability: 1, ability: 0 })] })}
      />,
    );
    expect(screen.getByText(/73% → 50%/)).toBeInTheDocument();

    rerender(
      <CheckResultCard
        result={result({ components: [component({ prior_ability: 0.5, ability: 0.5 })] })}
      />,
    );
    expect(screen.getByText(/unchanged at 62%/)).toBeInTheDocument();
  });

  it("gives no reason when nothing diagnosed one", () => {
    render(
      <CheckResultCard result={result({ components: [component({ failure_kind: null })] })} />,
    );
    expect(screen.queryByText(/needs another look/)).not.toBeInTheDocument();
    expect(screen.queryByText(/getting in the way/)).not.toBeInTheDocument();
  });

  it("puts a diagnosis in the learner's terms, with the grader's own sentence", () => {
    render(
      <CheckResultCard
        result={result({
          components: [
            component({
              failure_kind: "procedural",
              failure_detail: "The method was right; a sign was dropped.",
            }),
          ],
        })}
      />,
    );
    expect(screen.getByText(/Right method, slip along the way/)).toBeInTheDocument();
    expect(screen.getByText(/The method was right; a sign was dropped/)).toBeInTheDocument();
  });

  it("says what the percentages mean, because they are not what they look like", () => {
    // Under this estimator sigmoid(ability) is expected score on an average question, not the
    // share of a topic understood (S46). Showing a bare percentage invites the other reading.
    render(<CheckResultCard result={result()} />);
    expect(screen.getByText(/not how much of the topic you know/)).toBeInTheDocument();
  });

  it("names every component, not just the one that failed", () => {
    render(
      <CheckResultCard
        result={result({
          components: [
            component({ kc_id: "a", kc_name: "Projection", score: 1 }),
            component({ kc_id: "b", kc_name: "Least squares", score: 0 }),
          ],
        })}
      />,
    );
    const [parts] = screen.getAllByRole("list");
    expect(within(parts).getByText("Projection")).toBeInTheDocument();
    expect(within(parts).getByText("Least squares")).toBeInTheDocument();
  });
});

describe("a mistake that keeps coming back", () => {
  it("says so once it has stopped looking like a slip", () => {
    render(
      <CheckResultCard
        result={result({
          components: [component({ failure_kind: "conceptual", recurrence: 2 })],
        })}
      />,
    );
    expect(screen.getByText(/3rd time this has come up/)).toBeInTheDocument();
  });

  it("stays quiet on a first mistake, which is a slip until shown otherwise", () => {
    render(
      <CheckResultCard
        result={result({
          components: [component({ failure_kind: "conceptual", recurrence: 0 })],
        })}
      />,
    );
    expect(screen.queryByText(/time this has come up/)).not.toBeInTheDocument();
  });

  it("stays quiet on one repeat, because two of anything is a coincidence", () => {
    render(
      <CheckResultCard
        result={result({
          components: [component({ failure_kind: "conceptual", recurrence: 1 })],
        })}
      />,
    );
    expect(screen.queryByText(/time this has come up/)).not.toBeInTheDocument();
  });

  it("gets the ordinal right past the teens rather than saying 11rd", () => {
    render(
      <CheckResultCard
        result={result({
          components: [component({ failure_kind: "notation", recurrence: 10 })],
        })}
      />,
    );
    expect(screen.getByText(/11th time this has come up/)).toBeInTheDocument();
  });

  it("goes through a photo one criterion at a time", () => {
    render(
      <CheckResultCard
        result={result({
          score: 0.5,
          correct: false,
          criteria: [
            { criterion: "The white is set", verdict: "met", note: "No clear parts." },
            { criterion: "The yolk is runny", verdict: "not_met", note: "It has gone firm." },
          ],
        })}
      />,
    );
    const [white, yolk] = within(
      screen.getByRole("list", { name: "What the photo showed" }),
    ).getAllByRole("listitem");
    expect(white).toHaveTextContent("The white is set Met");
    expect(yolk).toHaveTextContent("The yolk is runny Not yet");
    expect(yolk).toHaveTextContent("It has gone firm.");
    expect(screen.getByText("1 of 2 met")).toBeInTheDocument();
  });

  it("shows no score or movement for a photo that could not be marked", () => {
    render(
      <CheckResultCard
        result={result({
          score: 0,
          correct: false,
          recorded: false,
          criteria: [{ criterion: "The yolk is runny", verdict: "unclear", note: "Cut it open." }],
        })}
      />,
    );
    expect(screen.getByText(/didn't show enough/)).toBeInTheDocument();
    expect(screen.getByText("Couldn't tell")).toBeInTheDocument();
    expect(screen.getByText(/Nothing was counted either way/)).toBeInTheDocument();
    expect(screen.queryByText(/%/)).not.toBeInTheDocument();
  });

  it("never calls the learner's own word correct", () => {
    render(<CheckResultCard result={result({ score: 1, correct: true, self_reported: true })} />);
    expect(screen.getByText("You said how it went")).toBeInTheDocument();
    expect(screen.getByText(/doesn't count as shown/)).toBeInTheDocument();
    expect(screen.queryByText(/Marked|%/)).not.toBeInTheDocument();
  });
});

describe("where the idea stands after an answer (W9)", () => {
  beforeEach(() => localStorage.clear());

  const moved = (overrides: Partial<CheckComponent> = {}) =>
    result({
      components: [
        component({
          ability: 0.3,
          state: "shaky",
          basis: "measured",
          prior_state: "untested",
          status_reason: "A few more correct answers on this.",
          first_evidence: true,
          ...overrides,
        }),
      ],
    });

  it("leads with the new state and why, and never a level the learner never had", () => {
    render(<CheckResultCard result={moved()} />);
    expect(screen.getByText("Getting there")).toBeInTheDocument();
    expect(screen.getByText("was not checked yet")).toBeInTheDocument();
    expect(
      screen.getByText("Your first answer on this. A few more correct answers on this."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/50%/)).not.toBeInTheDocument();
  });

  it("calls an idea weak only once answers say so", () => {
    render(<CheckResultCard result={moved({ state: "weak" })} />);
    expect(screen.getByText("Needs work")).toBeInTheDocument();
  });

  it("says why something counts as mastered", () => {
    render(<CheckResultCard result={moved({ state: "solid", status_reason: null })} />);
    expect(screen.getByText("Mastered")).toBeInTheDocument();
    expect(screen.getByText(/shown this on your own/)).toBeInTheDocument();
  });

  it("explains the map beside the first change to it, and only there", () => {
    const { unmount } = render(<CheckResultCard result={moved()} />);
    expect(screen.getByRole("note")).toHaveTextContent(/keeps a map/);
    unmount();
    const again = render(<CheckResultCard result={moved()} />);
    expect(screen.getByRole("note")).toBeInTheDocument(); // the same result, after a reload
    again.unmount();
    render(<CheckResultCard result={{ ...moved(), item_id: "item-2" }} />);
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  it("sets an equation in the grader's remark", async () => {
    const { container } = render(
      <CheckResultCard
        result={moved({ failure_kind: "procedural", failure_detail: "You lost the $x^2$ term." })}
      />,
    );
    await vi.waitFor(() => expect(container.querySelector(".katex")).not.toBeNull());
  });
});

describe("the offer to check what may be behind a wrong answer (W3, W9)", () => {
  const probe = {
    offer_id: "o1",
    kc_id: "k2",
    kc_name: "Fractions",
    auto: false,
    offer_auto_switch: false,
  };

  function show(latest = true) {
    const posted: { url: string; body: unknown }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (request: Request) => {
        const sent = JSON.parse((await request.text()) || "{}");
        posted.push({ url: request.url, body: sent });
        const body = request.url.includes("/probe-offers/")
          ? {
              kc_id: "k2",
              item: sent.decision === "accept" ? { id: "i2", stem: "What is 1/2 + 1/4?" } : null,
            }
          : { correct: false, score: 0 };
        return new Response(JSON.stringify(body), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );
    render(
      <QueryClientProvider client={new QueryClient()}>
        <CheckResultCard result={result({ correct: false, probe })} latest={latest} />
      </QueryClientProvider>,
    );
    return posted;
  }

  it("asks one question about the earlier idea and says what it showed", async () => {
    const posted = show();
    await userEvent.click(screen.getByRole("button", { name: "Check it" }));
    expect(await screen.findByText("What is 1/2 + 1/4?")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Your answer"), "2/6");
    await userEvent.click(screen.getByRole("button", { name: "Check answer" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Fractions needs some work too");
    expect(posted[1]).toMatchObject({ body: { response: { text: "2/6" } } });
  });

  it("goes away when declined, and is recorded as declined", async () => {
    const posted = show();
    await userEvent.click(screen.getByRole("button", { name: "Not now" }));
    expect(screen.queryByText(/may be down to/)).not.toBeInTheDocument();
    expect(posted[0].body).toEqual({ decision: "decline" });
  });

  it("is only offered on the newest result", () => {
    show(false);
    expect(screen.queryByText(/may be down to/)).not.toBeInTheDocument();
  });
});
