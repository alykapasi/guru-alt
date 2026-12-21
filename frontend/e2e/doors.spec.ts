import { expect, test } from "@playwright/test";

import { expectAccessible } from "./a11y";
import { seedSubjectWithPlan, signIn } from "./journey";

/** Many ways in (W9): from Today straight into teaching an idea back, which is marked like any
 * written answer and changes where the idea stands. What no component test can see is that the
 * choice survives the trip through a new chat and comes back as evidence. */
test("a learner teaches an idea back from Today and sees what it showed", async ({ page }) => {
  await signIn(page);
  await seedSubjectWithPlan(page, "Learn some mechanics");
  await page.goto("/app/lessons");
  await expectAccessible(page);
  await page.getByRole("button", { name: /Let me teach it/ }).click();

  await expect(page).toHaveURL(/\/app\/chat\/[0-9a-f-]{36}\?door=teach_back/);
  await expect(page.getByText("Let me teach it back to you.")).toBeVisible();
  await expect(page.getByRole("button", { name: /skip/i })).toBeVisible(); // a question is open

  const box = page.getByRole("textbox", { name: "Message" });
  await box.fill("It is the factor by which its eigenvector is scaled, as when A doubles v.");
  await box.press("Enter");
  const result = page.getByRole("region", { name: "How your answer was graded" });
  await expect(result.getByText("was not checked yet")).toBeVisible();
  await expectAccessible(page);
});

test("a new chat offers ways to begin, and the box works without them", async ({ page }) => {
  await signIn(page);
  await page.goto("/app/chat");
  await expectAccessible(page);
  await page.getByRole("button", { name: /Explain this/ }).click();
  const box = page.getByPlaceholder("What should I explain?");
  await expect(box).toBeFocused();
  await expectAccessible(page);
  await box.fill("Why does ice float?");
  await box.press("Enter");
  await expect(page.getByText("Hello from the fake tutor.")).toBeVisible();
});
