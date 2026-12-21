import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import type { ReactNode } from "react";
import { MessageBlock } from "../chat/MessageBlock";
import { CheckResultCard } from "../chat/CheckResultCard";
import { CitationBody } from "../chat/CitationPane";
import { LessonBlocks } from "../lessons/LessonBlocks";
import { AnswerForm } from "../lessons/AnswerForm";
import { NoteView } from "../../pages/NoteView";
import type { CheckResult } from "../../api/sse";
import type { components } from "../../api/schema";

/** The same sample equations wherever a learner can meet one (W9): each must come out typeset,
 * with no error and no source left showing. */
const SAMPLES: [name: string, tex: string][] = [
  ["a fraction", "\\frac{a}{b}"],
  ["a quadratic root", "x = \\frac{-b \\pm \\sqrt{b^2 - 4ac}}{2a}"],
  ["a matrix", "\\begin{pmatrix} 1 & 2 \\\\ 3 & 4 \\end{pmatrix}"],
  ["an integral", "\\int_0^1 x^2 \\, dx = \\tfrac{1}{3}"],
  ["an eigenvalue equation", "A\\mathbf{v} = \\lambda\\mathbf{v}"],
];

const item = (choices: string[]) =>
  ({
    id: "i",
    stem: "",
    presentation: { choices },
  }) as unknown as components["schemas"]["ItemRead"];

function result(detail: string, name = "Slope"): CheckResult {
  return {
    item_id: "i",
    score: 0,
    correct: false,
    components: [
      {
        kc_id: "k",
        kc_name: name,
        score: null,
        prior_ability: 0,
        ability: 0,
        uncertainty: 1,
        failure_kind: "procedural",
        failure_detail: detail,
        recurrence: null,
      },
    ],
  };
}

/** Every place, as the element it draws for one piece of text holding the equation. */
const PLACES: [place: string, draw: (tex: string) => ReactNode][] = [
  ["a reply", (tex) => <MessageBlock role="assistant" content={`So ${tex} holds.`} />],
  [
    "a lesson",
    (tex) => (
      <LessonBlocks
        blocks={[
          { kind: "idea", title: "", body: tex, steps: [] },
          { kind: "example", title: "", body: "", steps: [tex, "Done."] },
          { kind: "check", title: "", body: tex, steps: [] },
        ]}
      />
    ),
  ],
  [
    "a question's choices",
    (tex) => <AnswerForm item={item([tex])} pending={false} onAnswer={vi.fn()} />,
  ],
  ["grading feedback", (tex) => <CheckResultCard result={result(`You wrote ${tex}.`)} />],
  ["a source excerpt", (tex) => <CitationBody text={`It says ${tex} here.`} />],
  ["a note", () => <NoteView />],
];

function draw(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/notes/t"]}>
        <Routes>
          <Route path="/notes/:topicId" element={<>{node}</>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.restoreAllMocks();
});

describe.each(PLACES)("equations in %s", (place, node) => {
  it.each(SAMPLES)("%s is typeset", async (_name, tex) => {
    const text = `$${tex}$`;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        Response.json({
          topic_id: "t",
          topic_name: "Algebra",
          content_md: text,
          learner_authored_md: "",
          generated_md: text,
          format: null,
          effective_format: "outline",
          stale: false,
          revision_ordinal: 1,
          updated_at: null,
        }),
      ),
    );
    const { container } = draw(node(text));
    const expected = place === "a lesson" ? 3 : 1;
    await waitFor(() => expect(container.querySelectorAll(".katex")).toHaveLength(expected));
    expect(container.querySelector(".katex-error")).toBeNull();
    expect(container.textContent).not.toContain("$");
  });
});

it("leaves prices alone in short text", () => {
  const { container } = draw(
    <CheckResultCard result={result("Fine.", "Paying $5 now or $6 later")} />,
  );
  expect(container.querySelector(".katex")).toBeNull();
  expect(container).toHaveTextContent("Paying $5 now or $6 later");
});
