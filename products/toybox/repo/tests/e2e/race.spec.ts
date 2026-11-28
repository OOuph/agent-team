import { expect, test } from "@playwright/test";

test("a race with a seed shows the winner and three lanes", async ({ page }) => {
  await page.goto("/");
  await page.fill("#seed", "5");
  await page.click("#start");
  await expect(page.locator("#status")).toContainText("Winner:");
  await expect(page.locator("#status")).toContainText("seed 5");
  await expect(page.locator("#track li")).toHaveCount(3);
  await expect(page.locator("#track li.winner")).toHaveCount(1);
});

test("a bad seed shows the server's error", async ({ page }) => {
  await page.goto("/");
  await page.fill("#seed", "abc");
  await page.click("#start");
  await expect(page.locator("#status")).toContainText("Error:");
});
