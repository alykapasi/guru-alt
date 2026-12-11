import { describe, expect, it } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { LessonBlocks } from "./LessonBlocks";
import type { LessonBlock } from "./lessonBlocks";

const LESSON: LessonBlock[] = [
  { kind: "idea", title: "Slope", body: "Slope is rise over run.", steps: [] },
  {
    kind: "example",
    title: "Two points",
    body: "",
    steps: ["Rise is 4.", "Run is 2.", "So the slope is 2."],
  },
  { kind: "check", title: "", body: "Find the slope through (0,0) and (3,9).", steps: [] },
];

describe("a lesson's blocks", () => {
  it("shows only as many blocks as have been reached", () => {
    render(<LessonBlocks blocks={LESSON} shown={1} />);
    expect(screen.getByRole("region", { name: "Idea" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Example" })).toBeNull();
    expect(screen.queryByText(/Find the slope/)).toBeNull();
  });

  it("holds back an example's last step until the learner asks for it", () => {
    render(<LessonBlocks blocks={LESSON} />);
    const example = screen.getByRole("region", { name: "Example" });
    expect(within(example).getByText("Run is 2.")).toBeInTheDocument();
    expect(within(example).queryByText("So the slope is 2.")).toBeNull();
    fireEvent.click(within(example).getByRole("button", { name: "Show this step" }));
    expect(within(example).getByText("So the slope is 2.")).toBeInTheDocument();
  });

  it("does not hold back a step that is still being written", () => {
    render(<LessonBlocks blocks={LESSON.slice(0, 2)} streaming />);
    expect(screen.getByText("So the slope is 2.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show this step" })).toBeNull();
  });

  it("marks the question as the learner's turn", () => {
    render(<LessonBlocks blocks={LESSON} />);
    const check = screen.getByRole("region", { name: "Your turn" });
    expect(within(check).getByText("Your turn")).toHaveClass("hl");
  });
});
