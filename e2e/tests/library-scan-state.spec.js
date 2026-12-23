// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { trackFetches, settled } = require("../support/settle");

// #846: while a library scan is pending, the Library header says so in words,
// queued or running and since when, above the progress bar, and still does
// after a reload. The library here is NOT empty: an empty one has its own
// "Scanning your music…" state, and a full one used to show only the greyed
// button. Scan status and artists are answered here, so the shared e2e server
// never scans.

const LIST = [
  { artist: "Muse", track_count: 40, album_count: 4 },
  { artist: "Air", track_count: 10, album_count: 1 },
];

/** Answers the scan status from `state.now`, which the test changes. */
async function fakeScan(page, first) {
  const state = { now: first };
  await page.route("**/api/library/scan/status", (route) =>
    route.fulfill({ contentType: "application/json", body: JSON.stringify(state.now) }));
  await page.route("**/api/library/artists", (route) =>
    route.fulfill({ contentType: "application/json", body: JSON.stringify(LIST) }));
  return state;
}

async function gotoLibrary(page) {
  await trackFetches(page);
  await page.goto("/#/library");
  await settled(page);
}

// A time from another day, so the line carries the date: fixed, in UTC.
const EARLIER = "2026-10-24 18:00:00";
const sqliteNow = () => new Date().toISOString().slice(0, 19).replace("T", " ");

const QUEUED = { running: true, state: "queued", queued_at: EARLIER, started_at: null,
  progress: null, last_result: null, last_scan_at: null };
const RUNNING = { running: true, state: "running", queued_at: EARLIER, started_at: EARLIER,
  progress: { done: 1912, total: 5030 }, last_result: null, last_scan_at: null };
const DONE = { running: false, state: null, queued_at: null, started_at: null, progress: null,
  last_result: { added: 3, updated: 0, removed: 0, unchanged: 5027 }, last_scan_at: EARLIER };

test.describe("English", () => {
  test.use({ locale: "en-US", timezoneId: "UTC", extraHTTPHeaders: { "Accept-Language": "en-US" } });

  test("a scan found pending on load is said in words, queued then running, and survives a reload", async ({ page }) => {
    const scan = await fakeScan(page, QUEUED);
    await gotoLibrary(page);
    const header = page.locator("[data-library-header]");
    const line = header.locator("[data-library-scan-state]");
    await expect(line).toHaveText(
      "Scan waiting since 10/24/2026 06:00 PM: it starts once the background jobs ahead of it have finished.");
    await expect(header.getByRole("button", { name: "Scanning…" })).toBeDisabled();
    // Queued has no progress yet, so no bar.
    await expect(header.getByRole("progressbar")).toBeHidden();

    scan.now = RUNNING;
    await expect(line).toHaveText("Scanning the library since 10/24/2026 06:00 PM.");
    await expect(header.getByRole("progressbar")).toContainText("1,912 of 5,030 files");

    await page.reload();
    await settled(page);
    await expect(line).toHaveText("Scanning the library since 10/24/2026 06:00 PM.");
    await expect(header.getByRole("progressbar")).toContainText("1,912 of 5,030 files");

    scan.now = DONE;
    await expect(line).toBeHidden();
    await expect(header.getByRole("button", { name: "Rescan", exact: true })).toBeEnabled();
  });

  test("a scan started today gives the time of day alone", async ({ page }) => {
    await fakeScan(page, { ...RUNNING, started_at: sqliteNow() });
    await gotoLibrary(page);
    await expect(page.locator("[data-library-scan-state]"))
      .toHaveText(/^Scanning the library since \d{2}:\d{2} (AM|PM)\.$/);
  });

  test("an empty library waiting for its scan says it is scanning, not nothing at all", async ({ page }) => {
    await fakeScan(page, QUEUED);
    await page.route("**/api/library/artists", (route) =>
      route.fulfill({ contentType: "application/json", body: "[]" }));
    await gotoLibrary(page);
    const scanning = page.locator('[data-empty="library-scanning"]');
    await expect(scanning).toBeVisible();
    await expect(scanning).toContainText("Scanning your music…");
    await expect(page.locator('[data-empty="library-unscanned"]')).toBeHidden();
    await expect(page.locator('[data-empty="library-nothing-found"]')).toBeHidden();
  });

  test("a status without the state fields still says a scan is running", async ({ page }) => {
    await fakeScan(page, { running: true, progress: null, last_result: null, last_scan_at: null });
    await gotoLibrary(page);
    await expect(page.locator("[data-library-scan-state]")).toHaveText("Scanning the library.");
  });
});

test.describe("French", () => {
  test.use({ locale: "fr-FR", timezoneId: "UTC", extraHTTPHeaders: { "Accept-Language": "fr-FR" } });

  test("the same lines in French", async ({ page }) => {
    const scan = await fakeScan(page, QUEUED);
    await gotoLibrary(page);
    const line = page.locator("[data-library-scan-state]");
    await expect(line).toHaveText(
      "Analyse en attente depuis 24/10/2026 18:00\u00a0: elle démarre dès que les tâches de fond passées avant elle sont terminées.");
    scan.now = RUNNING;
    await expect(line).toHaveText("Analyse de la bibliothèque en cours depuis 24/10/2026 18:00.");
  });
});
