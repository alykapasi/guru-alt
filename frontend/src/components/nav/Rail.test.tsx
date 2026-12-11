import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { RailContents } from "./Rail";

const learner = vi.hoisted(() => ({
  current: { display_name: "Ada", handle: "ada", is_admin: false } as Record<string, unknown>,
}));
vi.mock("../../api/auth", () => ({ useCurrentLearner: () => ({ data: learner.current }) }));
vi.mock("../../auth/session", () => ({ useSignOutEverywhere: () => async () => {} }));
vi.mock("../ThemeToggle", () => ({ ThemeToggle: () => null }));
vi.mock("../../api/hooks", () => ({
  useSubjects: () => ({
    data: [
      { id: "s-1", name: "Linear algebra" },
      { id: "s-2", name: "Calculus" },
    ],
  }),
  useSubjectMastery: (id: string) => ({
    data:
      id === "s-1"
        ? { assessed_kcs: 2, topics: [{ kcs: [{ mastered: true }, { mastered: false }] }] }
        : undefined,
  }),
}));

function renderRail(at = "/app/lessons") {
  return render(
    <MemoryRouter initialEntries={[at]}>
      <RailContents layout="rail" />
    </MemoryRouter>,
  );
}

const names = (el: HTMLElement) =>
  within(el)
    .getAllByRole("link")
    .map((a) => a.textContent);

describe("Rail", () => {
  it("lists the learner's own subjects, each a ring with its initials, then a way to add one", () => {
    renderRail();
    const list = screen.getByRole("list", { name: "Your subjects" });
    expect(names(list)).toEqual(["LALinear algebra", "CaCalculus", "New subject"]);
    expect(within(list).getByRole("link", { name: /Calculus/ })).toHaveAttribute(
      "href",
      "/app/lessons?subject=s-2",
    );
  });

  it("keeps the tools after the subjects, in the order they are used", () => {
    renderRail();
    expect(names(screen.getByRole("group", { name: "Tools" }))).toEqual([
      "Chat",
      "Library",
      "Notes",
      "Progress",
    ]);
  });

  it("marks Today on the home page and a subject on its own page", () => {
    renderRail();
    expect(screen.getByRole("link", { name: "Today" })).toHaveAttribute("aria-current", "page");
    renderRail("/app/lessons?subject=s-1");
    expect(screen.getAllByRole("link", { name: /Linear algebra/ })[1]).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("puts the learner's own settings under their avatar, Admin only for an administrator", () => {
    learner.current = { display_name: "Ada", handle: "ada", is_admin: true };
    const { unmount } = renderRail();
    const menu = screen.getByRole("group", { name: "Account menu" });
    expect(names(menu)).toEqual(["Memory", "Account", "Admin"]);
    expect(within(menu).getByRole("button", { name: "Sign out" })).toBeInTheDocument();
    unmount();
    learner.current = { display_name: "Ada", handle: "ada", is_admin: false };
    renderRail();
    expect(names(screen.getByRole("group", { name: "Account menu" }))).toEqual([
      "Memory",
      "Account",
    ]);
  });

  it("closes the account menu once a link is chosen, since the rail stays mounted", () => {
    renderRail();
    const menu = screen.getByRole("group", { name: "Account menu" });
    menu.setAttribute("open", "");
    fireEvent.click(within(menu).getAllByRole("link")[0]);
    expect(menu).not.toHaveAttribute("open");
  });
});
