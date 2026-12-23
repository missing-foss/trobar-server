// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { openProfileSections } = require("../support/profile");
const { trackFetches, settled } = require("../support/settle");

// The Koito URL and key carry help text under them; in Koito's card they line
// up at the top with each other, and the card holds no other service's field.

async function openAccounts(page) {
  await trackFetches(page);
  await page.goto("/#/home");
  await settled(page);
  await page.evaluate(() => window.Alpine.$data(document.body).goToTab("profile"));
  await page.getByRole("button", { name: "Accounts", exact: true }).click();
  await openProfileSections(page);
  const card = page.locator('[data-scrobbler-card="koito"]');
  if (!(await card.isVisible())) {
    await page.locator("[data-scrobbler-add]").click();
    await page.locator("[data-scrobbler-add-dialog]").getByRole("button", { name: /^Koito/ }).click();
  }
  await expect(card).toBeVisible();
  return card;
}

test("in Koito's card, the URL and key start on the same line", async ({ page }) => {
  const card = await openAccounts(page);
  const url = await page.locator("#profile-koito-url").boundingBox();
  const key = await page.locator("#profile-koito-key").boundingBox();
  expect(url && key).toBeTruthy();
  expect(Math.abs(url.y - key.y)).toBeLessThanOrEqual(1);
  const labels = await card.locator("label").allTextContents();
  expect(labels.map((l) => l.trim())).toEqual(["Koito URL", "Koito API key"]);
});
