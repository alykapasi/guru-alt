import { expect, test } from "@playwright/test";

import { expectAccessible } from "./a11y";
import { apiGet, seedSubjectWithPlan, signIn } from "./journey";

/** The understanding web and the note it leads to (W10). What no component test can see is that
 * one real answer moves the idea on the web, becomes a guess about what it builds on, is quoted
 * as the reason, and turns up in the note with its cause. */

type Web = {
  nodes: { kc_id: string; kc_name: string; topic_id: string }[];
  edges: { prereq_kc_id: string; kc_id: string }[];
};

test("a wrong answer shows on the web, says why, and reaches the note", async ({ page }) => {
  await signIn(page);
  const subject = await seedSubjectWithPlan(page, `Understand eigenvalues ${Date.now()}`);
  const web = await apiGet<Web>(page, `/subjects/${subject}/understanding`);
  const edge = web.edges[0];
  const named = (id: string) => web.nodes.find((n) => n.kc_id === id)!;
  const [top, base] = [named(edge.kc_id), named(edge.prereq_kc_id)];
  const idea = (name: string) => page.getByRole("button", { name: new RegExp(`^${name}`) }).first();

  await page.goto("/app/dashboard");
  await expect(idea(top.kc_name)).toContainText("Not checked yet");
  await expectAccessible(page);

  await page.getByLabel("What do you want to be ready for?").selectOption({ label: top.kc_name });
  const needs = page.getByRole("region", { name: "What this goal needs" });
  await expect(needs).toContainText("You've mastered 0 of the");
  await expect(needs).toContainText(base.kc_name);

  // Answered from the web itself, badly.
  await page.getByRole("list").locator("button", { hasText: top.kc_name }).last().click();
  const why = page.getByRole("complementary", { name: "Why it stands there" });
  await expect(why.getByText("None on this idea yet.")).toBeVisible();
  await why.getByRole("button", { name: "Test out" }).click();
  await why.getByLabel("Your answer").fill("no idea");
  await why.getByRole("button", { name: "Check answer" }).click();

  await expect(why.getByText("Needs work").first()).toBeVisible();
  await expect(why.getByText("no idea")).toBeVisible();
  await expect(why.getByText(/^Why: conceptual/)).toBeVisible();
  await expectAccessible(page);

  // What it builds on was never asked about, so it is a guess and says where it came from.
  await why.getByRole("button", { name: new RegExp(`^${base.kc_name}`) }).click();
  await expect(why.getByText(/^Guess:/).first()).toBeVisible();
  await expect(why.getByText(/went badly, which moved this from/)).toBeVisible();

  await page.goto(`/app/notes/${top.topic_id}`);
  await expect(page.getByRole("heading", { name: "Where it went wrong" })).toBeVisible();
  await expect(page.getByText("no idea")).toBeVisible();
  await expect(page.getByText(/Why it fell short: conceptual/)).toBeVisible();
  await expectAccessible(page);
});
