import { expect, test, type Page } from "@playwright/test";

import { apiGet, lessonOf, signIn } from "./journey";
import { expectAccessible } from "./a11y";

/** W8's journey: a goal that is something to *do* ends in a photo marked criterion by criterion.
 *
 * The stand-in keeps an egg goal through the gate, maps it to one thing to know and one to do,
 * and finds every criterion met but the last (`app/llm/providers/shaped.py`). What this pins is
 * the path between: the starting question skips the skill, the lesson asks for it to be done, a
 * real picture survives upload and re-encoding, and what comes back is evidence rather than a
 * claim of mastery. Whether a real model reads a real egg well is not something it can say. */

/** A picture drawn in the page, so there is a real JPEG to send. */
async function photograph(page: Page, colour: string): Promise<Buffer> {
  const url = await page.evaluate((fill) => {
    const canvas = document.createElement("canvas");
    canvas.width = 640;
    canvas.height = 480;
    const draw = canvas.getContext("2d")!;
    draw.fillStyle = fill;
    draw.fillRect(0, 0, 640, 480);
    return canvas.toDataURL("image/jpeg");
  }, colour);
  return Buffer.from(url.split(",")[1], "base64");
}

async function addPhoto(page: Page, colour: string): Promise<void> {
  await page.getByLabel(/^Add (a|another) photo$/).setInputFiles({
    name: "egg.jpg",
    mimeType: "image/jpeg",
    buffer: await photograph(page, colour),
  });
}

type Mastery = { topics: { kcs: { kc_name: string; status: string }[] }[] };

test("a goal to do something ends in a photo marked against its criteria", async ({ page }) => {
  await signIn(page);
  await page.goto("/app/lessons");
  await page.getByRole("link", { name: "Start your first lesson" }).click();
  await page.getByRole("textbox").fill("I want to poach an egg");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Poach an egg with a runny yolk.")).toBeVisible();
  await page.getByRole("button", { name: "Looks good" }).click();
  await expect(page).toHaveURL(/\/app\/lessons\/session\/[0-9a-f-]{36}\?first=1/);

  // One question to find where to start, about what can be answered in words.
  await expect(page.getByText(/^Question 1, /)).toBeVisible();
  await expect(page.getByText(/explain How heat sets an egg/).first()).toBeVisible();
  await page.getByPlaceholder("Your answer…").fill("The white sets at a lower heat than the yolk.");
  await page.getByRole("button", { name: "Send" }).click();

  const lesson = lessonOf(page);
  await expect(lesson).toBeVisible();
  await page.getByRole("button", { name: "Show me an example" }).click();
  const next = page.getByRole("button", { name: "Continue" });
  while (await next.isVisible()) await next.click();

  const task = page.getByRole("complementary", { name: "Practice question" });
  await expect(task.getByText("The white is fully set")).toBeVisible();
  await addPhoto(page, "ivory");
  await expect(task.getByRole("img", { name: "Photo 1 of your attempt" })).toBeVisible();
  await expectAccessible(page);

  // Left and come back to, the photo is still waiting to be sent.
  await page.reload();
  await task.getByRole("button", { name: "Check my photo" }).click();

  const result = page.getByRole("region", { name: "How your answer was graded" });
  await expect(result.getByText("1 of 2 met")).toBeVisible();
  const showed = result.getByRole("list", { name: "What the photo showed" });
  await expect(showed.getByRole("listitem").nth(0)).toContainText("The white is fully set Met");
  await expect(showed.getByRole("listitem").nth(1)).toContainText(
    "The yolk is still runny Not yet",
  );
  await expectAccessible(page);

  // Evidence, not a certificate; and the same picture is not evidence twice.
  const subject = (await apiGet<{ id: string }[]>(page, "/subjects"))[0];
  const mastery = await apiGet<Mastery>(page, `/subjects/${subject.id}/mastery`);
  const egg = mastery.topics.flatMap((t) => t.kcs).find((k) => k.kc_name === "Poach one egg");
  expect(egg?.status).toBe("in_progress");
  await addPhoto(page, "ivory");
  await expect(task.getByRole("alert")).toContainText("already had that photo marked");

  // It is theirs to delete.
  await page.goto("/app/uploads");
  await expect(page.getByRole("heading", { name: "Photos of your work" })).toBeVisible();
  await expectAccessible(page);
  await page.getByRole("button", { name: /^Delete the photo/ }).click();
  await page.getByRole("button", { name: "Delete photo" }).click();
  await expect(page.getByRole("heading", { name: "Photos of your work" })).toHaveCount(0);
});
