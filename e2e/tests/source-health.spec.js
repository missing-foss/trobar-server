// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");

// Status's Source health list. What the server records is tested in
// test_source_health.py, and the notifications that name an alerting source
// in notifications.spec.js; here the page answers /api/admin/source-health
// with fixtures and what's under test is how the list reads.

const SOURCE = (overrides) => ({
  kind: "linked_account", provider: "tidal", account: "alice", runs: 0, failing_since: null,
  reason: null, last_success_at: "2026-11-01 10:00:00", alerting: false, ...overrides,
});

async function gotoWith(page, sources) {
  await page.route("**/api/admin/source-health", (route) =>
    route.fulfill({ json: { sources, alert_runs: 3, alert_hours: 12 } }));
  await page.goto("/#/status");
  await page.waitForFunction(
    () => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
}

test.describe("Source health", () => {
  test("every source is listed on Status, an alerting one first and marked", async ({ page }) => {
    await gotoWith(page, [
      SOURCE({ runs: 4, failing_since: "2026-08-02 05:35:00", reason: "http_404", alerting: true }),
      SOURCE({ kind: "library_source", provider: "jellyfin", account: null }),
    ]);
    const rows = page.locator("[data-source-health] [data-source-row]");
    await expect(rows).toHaveCount(2);
    await expect(rows.nth(0)).toContainText("Failing");
    await expect(rows.nth(0)).toContainText("alerting");
    await expect(rows.nth(0)).toContainText("4 runs · http_404");
    await expect(rows.nth(1)).toContainText("Library source");
    await expect(rows.nth(1)).toContainText("OK");
  });

  test("a spent Spotify quota reads as words on its row", async ({ page }) => {
    await gotoWith(page, [SOURCE({ provider: "spotify", runs: 2, failing_since: "2026-11-05 06:00:00",
                                   reason: "quota_exceeded" })]);
    const row = page.locator("[data-source-health] [data-source-row]");
    await expect(row).toContainText("2 runs · Spotify's quota for this app is used up");
    await expect(row).not.toContainText("quota_exceeded");
  });

  test("the header no longer carries a line of its own", async ({ page }) => {
    await gotoWith(page, [SOURCE({ runs: 4, failing_since: "2026-08-02 05:35:00", alerting: true })]);
    await expect(page.locator("[data-source-health] [data-source-row]")).toHaveCount(1);
    await expect(page.locator("header")).not.toContainText("has failed since");
  });

  test("a source failing but not yet alerting says when it will", async ({ page }) => {
    await gotoWith(page, [SOURCE({ runs: 1, failing_since: "2026-11-05 06:00:00", reason: "timeout" })]);
    await expect(page.locator("[data-source-health] [data-source-row]")).toContainText("3 runs");
  });
});
