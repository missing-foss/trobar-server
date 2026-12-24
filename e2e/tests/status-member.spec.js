// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");

// Status, as a member sees it: their own devices' syncs and their own
// accounts, from GET /api/status/mine, and nothing server-wide. The answer is
// mocked: what the server puts in it is tested in test_routes.

const minutesAgo = (n) => new Date(Date.now() - n * 60000).toISOString().slice(0, 19).replace("T", " ");

async function gotoStatus(page, mine) {
  await page.route("**/api/profile", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const res = await route.fetch();
    route.fulfill({ response: res, json: { ...(await res.json()), is_admin: false } });
  });
  await page.route("**/api/status/mine", (route) => route.fulfill({ json: mine }));
  await page.goto("/");
  await page.waitForFunction(() => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(() => window.Alpine.$data(document.querySelector("[x-data]")).goToTab("status"));
}

test("a member sees their own syncs and accounts, each worded", async ({ page }) => {
  await gotoStatus(page, {
    syncs: [
      { id: 1, name: "Alice's phone", last_synced_at: minutesAgo(12), pending_count: 0 },
      { id: 2, name: "Alice's card", last_synced_at: minutesAgo(2 * 24 * 60), pending_count: 3 },
      { id: 3, name: "New player", last_synced_at: null, pending_count: 0 },
    ],
    accounts: [
      { service: "tidal", state: "ok" },
      { service: "lastfm", state: "refused", whose: "own" },
      { service: "koito", state: "gated" },
    ],
  });
  const mine = page.locator("[data-status-mine]");
  await expect(mine).toBeVisible();
  // Nothing server-wide: neither of an admin's pills, Health or Background tasks.
  const status = page.locator("[data-status]");
  await expect(status.getByRole("button", { name: "Health" })).toHaveCount(0);
  await expect(status.getByRole("button", { name: /Background tasks/ })).toHaveCount(0);

  const rows = mine.locator("div.flex.flex-wrap");
  await expect(rows.nth(0)).toContainText("Alice's phone");
  await expect(rows.nth(0)).toContainText("synced 12 minutes ago");
  await expect(rows.nth(0)).toContainText("up to date");
  await expect(rows.nth(1)).toContainText("last synced 2 days ago");
  await expect(rows.nth(1)).toContainText("3 tracks waiting for the next sync");
  await expect(rows.nth(2)).toContainText("Nothing synced yet");

  await expect(rows.nth(3)).toContainText("Tidal");
  await expect(rows.nth(3)).toContainText("connected");
  await expect(rows.nth(3).getByRole("button")).toBeHidden();
  await expect(rows.nth(4)).toContainText("refused: this key needs Last.fm Pro");
  await expect(rows.nth(5)).toContainText("asks for a sign-in: add your API key");

  await rows.nth(5).getByRole("button", { name: "Open in Profile" }).click();
  await expect(page.locator("section[x-show^=\"tab==='profile'\"]")).toBeVisible();
});

test("a member with no device and no account gets a line for each", async ({ page }) => {
  await gotoStatus(page, { syncs: [], accounts: [] });
  await expect(page.locator("[data-status-mine-no-devices]")).toBeVisible();
  await expect(page.locator("[data-status-mine-no-devices]")).toHaveText("No device of yours yet.");
  await expect(page.locator("[data-status-mine-no-accounts]")).toBeVisible();
});

test("a Tidal link that needs reconnecting says so, with a way to Profile", async ({ page }) => {
  await gotoStatus(page, { syncs: [], accounts: [{ service: "tidal", state: "reconnect" }] });
  const row = page.locator("[data-status-mine] div.flex.flex-wrap", { hasText: "Tidal" });
  await expect(row).toContainText("connected, read only: reconnect to share playlists");
  await expect(row.getByRole("button", { name: "Open in Profile" })).toBeVisible();
});
