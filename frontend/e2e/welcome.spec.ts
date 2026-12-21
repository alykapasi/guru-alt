import { expect, test, type Page } from "@playwright/test";

import { apiGet, lessonOf, signIn } from "./journey";
import { expectAccessible } from "./a11y";

/** Stage C's journey: a newcomer's onboarding is their first lesson.
 *
 * One click from an empty Today, a goal agreed with the gate, and the learner is in a lesson on
 * it, with no survey in between. The choices the lesson offers are noted in its margin and,
 * once the answer is marked, offered back as settings. What this journey pins is the part no
 * component test can see: that keeping them writes the learner's real settings, exactly the
 * values shown, and nothing before they say so. */

const A_REAL_ATTEMPT = "An eigenvalue is the factor by which its eigenvector is scaled.";

async function answer(page: Page, text: string): Promise<void> {
  await page.getByPlaceholder("Your answer…").fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}

type Pref = { key: string; value: string; source: string };

async function settings(page: Page): Promise<Record<string, Pref>> {
  const prefs = await apiGet<Pref[]>(page, "/preferences");
  return Object.fromEntries(prefs.map((p) => [p.key, p]));
}

test("a newcomer goes from a goal straight into a first lesson that sets them up", async ({
  page,
}) => {
  await signIn(page);
  await page.goto("/app/lessons");
  await page.getByRole("link", { name: "Start your first lesson" }).click();

  await expect(page.getByRole("heading", { name: "What do you want to learn?" })).toBeVisible();
  await expectAccessible(page);
  // A suggestion is a goal sent on the learner's behalf; the gate still sharpens it with them.
  await page.getByRole("button", { name: "Linear algebra" }).click();
  await expect(page.getByText("Hello from the fake tutor.")).toBeVisible();
  await page.getByRole("button", { name: "Looks good" }).click();

  // Straight into the lesson: subject, plan and session are made on the way.
  await expect(page).toHaveURL(/\/app\/lessons\/session\/[0-9a-f-]{36}\?first=1/);

  // It opens by finding where to start (W7): the middle of what leads up to the goal first, then
  // whatever the answers have left open.
  await expect(page.getByText("Question 1, 5 at most")).toBeVisible();
  await expectAccessible(page);
  await answer(page, A_REAL_ATTEMPT);
  await expect(page.getByText("Question 2, 5 at most")).toBeVisible();
  // Left part-way, the same question is waiting.
  await page.reload();
  await expect(page.getByText("Question 2, 5 at most")).toBeVisible();
  await answer(page, A_REAL_ATTEMPT);
  await expect(page.getByText(/You seem to know everything leading up to/)).toBeVisible();

  const lesson = lessonOf(page);
  await expect(lesson).toBeVisible();

  await page.getByRole("button", { name: "About right" }).click();
  await page.getByRole("button", { name: "Let me try first" }).click();
  await expect(lesson.getByRole("region", { name: "Your turn" })).toBeVisible();
  // Trying first means the worked example waits until there is an answer to check against it.
  await expect(lesson.getByRole("region", { name: "Example" })).toHaveCount(0);

  // Nothing is a setting yet: what the lesson noticed lives only in the page until kept.
  expect((await settings(page)).guidance.source).toBe("default");

  const stream = page.waitForResponse(
    (r) => r.url().includes("/messages") && r.request().method() === "POST",
  );
  await page.getByPlaceholder("Your answer…").fill(A_REAL_ATTEMPT);
  await page.getByRole("button", { name: "Send" }).click();
  await (await stream).finished();
  await expect(page.getByRole("region", { name: "Example" })).toBeVisible();

  const card = page.getByRole("region", { name: "Here's what I noticed" });
  await expect(card.getByText("You chose to try it yourself first.")).toBeVisible();
  await expect(card.getByText("The opening idea was pitched about right.")).toBeVisible();
  await expectAccessible(page);
  await card.getByRole("button", { name: "Keep these settings" }).click();
  await expect(page.getByText(/Saved\. You can change these/)).toBeVisible();

  const kept = await settings(page);
  expect(kept.guidance).toMatchObject({ value: "exploration", source: "global" });
  expect(kept.explanation_level).toMatchObject({ value: "standard", source: "global" });
  // Not noticed (the example was not open while answering), so left to adapt.
  expect(kept.hints.source).toBe("default");

  await page.getByRole("link", { name: "See your plan" }).click();
  await expect(page).toHaveURL(/\/app\/lessons\?subject=[0-9a-f-]{36}/);

  // What it passed over is said, not claimed as mastered, and what they may know is testable.
  await expect(page.getByText("Passed over", { exact: true })).toHaveCount(2);
  await page.getByRole("button", { name: "Test out" }).click();
  await page.getByLabel("Your answer").fill("no");
  await expectAccessible(page);
  await page.getByRole("button", { name: "Check answer" }).click();
  await expect(page.getByText(/Nothing you've achieved is lost/)).toBeVisible();
  await page.getByRole("button", { name: "Start from the beginning" }).click();
  await expect(page.getByText("Passed over", { exact: true })).toHaveCount(0);
});
