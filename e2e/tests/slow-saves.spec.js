// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");

// Status's Slow saves box, and what a change that couldn't be saved says.
// What the server counts is tested in test_write_lock_guard.py and
// test_notifications.py; here the page answers with fixtures and what's under
// test is how they read.

async function gotoWith(page, body, hash = "status") {
  await page.route("**/api/admin/slow-saves", (route) => route.fulfill({ json: body }));
  await page.goto("/#/" + hash);
  await page.waitForFunction(
    () => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
}

const SINCE = "2026-12-01 10:00:00";
const BUSY = {
  since: SINCE,
  kinds: [
    { kind: "playlist_sync", count: 12, longest: 20, last_at: "2026-12-04 03:10:00" },
    { kind: "request", count: 1, longest: 11, last_at: "2026-12-03 18:00:00" },
  ],
  unsaved: [{ type: "library_scan", finished_at: "2026-12-04 03:30:00" }],
};

test.describe("Slow saves", () => {
  test("each kind of job is counted by its name, with the longest", async ({ page }) => {
    await gotoWith(page, BUSY);
    const box = page.locator("[data-slow-saves]");
    await expect(box.locator("li").nth(0)).toContainText(/^Playlist sync: 12 since .+, the longest 20 s$/);
    await expect(box.locator("li").nth(1)).toContainText("Changes made in Trobar or its apps: 1 since");
    await expect(box).not.toContainText("playlist_sync");
    await expect(box).not.toContainText("#");
  });

  test("a run that was never saved is named, apart from the slow ones", async ({ page }) => {
    await gotoWith(page, BUSY);
    await expect(page.locator("[data-slow-saves] ul.text-red-600 li"))
      .toContainText(/^Library scan: the run of .+ couldn't be saved, after several tries/);
  });

  test("with none, it says since when", async ({ page }) => {
    await gotoWith(page, { since: SINCE, kinds: [], unsaved: [] });
    await expect(page.locator("[data-slow-saves]").getByText(/^None since .+\.$/)).toBeVisible();
    await expect(page.locator("[data-slow-saves] li:visible")).toHaveCount(0);
  });

  test("a change the server couldn't save says so on the page", async ({ page }) => {
    await gotoWith(page, { since: SINCE, kinds: [], unsaved: [] });
    await page.route("**/api/provider/playlists", (route) => route.request().method() === "POST"
      ? route.fulfill({ status: 503, json: { error: "Not saved. Try again." } }) : route.fallback());
    await page.evaluate(() =>
      window.Alpine.$data(document.querySelector("[x-data]")).createTrobarPlaylist("Mine"));
    await expect(page.getByText("Not saved. Try again.")).toBeVisible();
  });
});
