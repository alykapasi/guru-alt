import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { SubjectMasteryView } from "./SubjectMasteryView";

const mastery = vi.hoisted(() => ({ data: null as unknown }));
vi.mock("../../api/hooks", () => ({ useSubjectMastery: () => ({ data: mastery.data }) }));
vi.mock("../understanding/UnderstandingWeb", () => ({ UnderstandingWeb: () => null }));

function show(assessed: number) {
  mastery.data = {
    ability: 0.4,
    uncertainty: 0.3,
    assessed_kcs: assessed,
    total_kcs: 2,
    topics: [{ topic_id: "t" }],
  };
  return render(<SubjectMasteryView subjectId="s-1" />);
}

describe("the subject's summary", () => {
  it("leaves 'not assessed' to the ring, not the line beside it too", () => {
    show(0);
    expect(screen.getByText("1 topic")).toBeInTheDocument();
    expect(screen.queryByText(/not assessed yet/)).toBeNull();
  });

  it("says how much of it has evidence", () => {
    show(1);
    expect(screen.getByText("1 topic, 1 of 2 assessed")).toBeInTheDocument();
  });
});
