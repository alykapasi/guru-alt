import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { SubjectMapPanel } from "./SubjectMapPanel";

const WIKI = {
  url: "https://en.wikipedia.org/wiki/Tone",
  title: "Tone (linguistics)",
  site: "wikipedia.org",
  tier: "reference",
};
const kc = (name: string, grounding: object = {}) => ({
  id: name,
  name,
  description: null,
  grounding: { state: "model_only", sources: [], uploads: 0, contested: null, ...grounding },
});
const TONES = {
  id: "t-1",
  name: "Tones",
  description: null,
  mapped: true,
  sourcing: "done",
  kcs: [
    kc("First tone", { state: "partly_sourced", sources: [WIKI], contested: "Some count five." }),
    kc("Tone sandhi"),
  ],
};
const WRITING = {
  id: "t-2",
  name: "Writing",
  description: "Strokes and radicals.",
  mapped: false,
  sourcing: null,
  kcs: [],
};
const MAP = {
  subject_id: "s-1",
  left_out: "Classical Chinese.",
  grounding_tracked: true,
  editable: true,
  topics: [TONES, WRITING],
};

function renderPanel(map: object, after: object = map, sourcesOnly = false) {
  const posts: string[] = [];
  let current = map;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: Request) => {
      if (input.method === "POST") {
        posts.push(new URL(input.url).pathname);
        current = after;
      }
      return Response.json(current);
    }),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <SubjectMapPanel subjectId="s-1" sourcesOnly={sourcesOnly} />
    </QueryClientProvider>,
  );
  return posts;
}

describe("the subject's map", () => {
  it("shows what each component rests on, with the kind of site", async () => {
    renderPanel(MAP);
    expect(await screen.findByText("1 of 2 with a source")).toBeInTheDocument();
    expect(screen.getByText("Partly sourced: 1 page")).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Tone (linguistics)", hidden: true });
    expect(link).toHaveAttribute("href", WIKI.url);
    expect(link.parentElement).toHaveTextContent("(wikipedia.org, reference work)");
    expect(screen.getByText("Some count five.")).toBeInTheDocument();
    expect(screen.getByText(/No source yet\./)).toBeInTheDocument();
    expect(screen.getByText(/can't be marked mastered/)).toBeInTheDocument();
  });

  it("does not claim a mastery rule a subject does not have", async () => {
    renderPanel({ ...MAP, grounding_tracked: false });
    await screen.findByText("Tones");
    expect(screen.queryByText(/can't be marked mastered/)).toBeNull();
  });

  it("marks a branch as not mapped yet, and maps only that one", async () => {
    const mapped = { ...WRITING, mapped: true, sourcing: "pending", kcs: [kc("Strokes")] };
    const posts = renderPanel(MAP, { ...MAP, topics: [TONES, mapped] });
    expect(await screen.findByText("Not mapped yet")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Map Writing" }));
    expect(await screen.findByText("Strokes")).toBeInTheDocument();
    expect(screen.getByText("Looking for sources…")).toBeInTheDocument();
    expect(posts).toEqual(["/api/v1/topics/t-2/expand"]);
  });

  it("shows sources as they arrive, without a reload", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const pending = { ...TONES, sourcing: "pending", kcs: [kc("First tone")] };
    let asked = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ ...MAP, topics: [asked++ ? TONES : pending] })),
    );
    render(
      <QueryClientProvider client={new QueryClient()}>
        <SubjectMapPanel subjectId="s-1" sourcesOnly={false} />
      </QueryClientProvider>,
    );
    await screen.findByText("Looking for sources…");
    await vi.advanceTimersByTimeAsync(3100);
    expect(await screen.findByText("Partly sourced: 1 page")).toBeInTheDocument();
    vi.useRealTimers();
  });

  it("offers no search where there is nothing to search for", async () => {
    renderPanel(MAP, MAP, true);
    const tones = (await screen.findByText("Tones")).closest("li")!;
    expect(within(tones).queryByRole("button", { name: /Search/ })).toBeNull();
  });

  it("gives no buttons on a subject the learner cannot change", async () => {
    renderPanel({ ...MAP, editable: false });
    await screen.findByText("Tones");
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });
});
