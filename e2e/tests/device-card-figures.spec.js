// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { trackFetches, settled } = require("../support/settle");

// A device's card doesn't contradict itself: what it holds is told apart
// from what waits, a device that is off isn't syncing, and a file the library
// doesn't have is named.

const GB = 1e9;
const daysAgo = (n) => new Date(Date.now() - n * 864e5).toISOString().slice(0, 19).replace("T", " ");
const BASE = { id: 9201, name: "Player", device_type: "dap", is_own: true, autofit: { enabled: false }, max_size_bytes: null,
  last_seen_at: daysAgo(6), syncing: false, unknown_track_count: 0, unknown_track_path: null, gone_count: 0,
  sync_status: { last_synced_at: daysAgo(6), pending_count: 1 } };
const USAGE = { used_bytes: 1.7 * GB, on_device_bytes: 1.3 * GB, waiting_bytes: 0.25 * GB, own_file_bytes: 0.15 * GB, max_size_bytes: null,
  over_limit: false, folder_over_limit: false, reported_foreign_bytes: 0, reported_free_bytes: 127 * GB,
  reported_total_bytes: 128.5 * GB, device_used_bytes: 1.5 * GB };

async function card(page, device = {}, usage = {}) {
  await trackFetches(page);
  await page.route("**/api/devices", (r) => (r.request().method() === "GET" ? r.fulfill({ json: [{ ...BASE, ...device }] }) : r.fallback()));
  await page.route("**/api/devices/9201/usage", (r) => r.fulfill({ json: { ...USAGE, ...usage } }));
  await page.goto("/#/devices");
  await settled(page);
  const c = page.locator('[data-testid="device-card"][data-device-id="9201"]:visible');
  await expect(c).toBeVisible();
  return c;
}

test("a device last seen days ago has a track waiting, not a sync running", async ({ page }) => {
  const c = await card(page);
  await expect(c).toContainText("Synced 6 days ago · 1 track waiting for the next sync");
  await expect(c).not.toContainText("Syncing");
});

test("a device that has just called with a queue is syncing", async ({ page }) => {
  await expect(await card(page, { syncing: true, last_seen_at: daysAgo(0) })).toContainText("Syncing… 1 track left");
});

test("what it holds, what waits and hand-copied music are three figures", async ({ page }) => {
  const c = await card(page);
  await expect(c).toContainText("1.3 GB used · 250 MB still to send");
  await expect(c.getByTestId("folder-foreign-line")).toHaveText("0.1 GB already in the folder");
});

test("with a limit, hand-copied music has its share of the bar", async ({ page }) => {
  const c = await card(page, { max_size_bytes: 10 * GB }, { max_size_bytes: 10 * GB, own_file_bytes: 2 * GB, reported_foreign_bytes: 1 * GB });
  await expect(c.getByRole("img", { name: /already in the folder/ })).toHaveAttribute("aria-label",
    "3.0 GB already in the folder, 1.6 GB manual picks, 5.5 GB headroom");
});

test("a hand-copied track auto-fit chose is in the grey share only", async ({ page }) => {
  const c = await card(page,
    { max_size_bytes: 10 * GB, autofit: { enabled: true, percent: 50, bytes: 3 * GB, tracks: 3, albums: 2, period: "overall" } },
    { max_size_bytes: 10 * GB, used_bytes: 4 * GB, on_device_bytes: 2 * GB, waiting_bytes: 0, own_file_bytes: 2 * GB, autofit_own_bytes: 2 * GB });
  await expect(c.getByRole("img", { name: /already in the folder/ })).toHaveAttribute("aria-label",
    "2.0 GB already in the folder, 1.0 GB manual picks, 1.0 GB auto-fit (up to 50%), 6.0 GB headroom");
});

test("the auto-fit slider leaves room for hand-copied music", async ({ page }) => {
  // 10 GB: 1 foreign, 3 copied by hand of which 1 is also picked, 2 picked in all.
  await page.route("**/api/devices/9201/autofit/preview", (r) => r.fulfill({ json: { max_size_bytes: 10 * GB, manual_bytes: 2 * GB,
    own_bytes: 3 * GB, manual_own_bytes: 1 * GB, foreign_bytes: 1 * GB, foreign_bytes_known: true, avg_track_bytes: 0.01 * GB } }));
  const c = await card(page,
    { max_size_bytes: 10 * GB, autofit: { enabled: true, percent: 100, bytes: 0, tracks: 0, albums: 0, period: "overall" } },
    { max_size_bytes: 10 * GB });
  await expect(c.getByRole("img", { name: /auto-fit \(up to 100%\)/ })).toHaveAttribute("aria-label",
    "4.0 GB already in the folder, 1.0 GB manual picks, 5.0 GB auto-fit (up to 100%), 0.0 GB headroom");
});

test("the only file the library doesn't have is named, several are counted", async ({ page }) => {
  let c = await card(page, { unknown_track_count: 1, unknown_track_path: "Ana/Live/03 - Encore.mp3" });
  await expect(c.locator("[data-unknown-note]")).toHaveText("On device, not in library: 03 - Encore.mp3");
  await page.unrouteAll();
  await page.goto("about:blank");
  c = await card(page, { unknown_track_count: 3 });
  await expect(c.locator("[data-unknown-note]")).toHaveText("3 on device, not in library");
});
