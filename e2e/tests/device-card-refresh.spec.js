// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { trackFetches, settled } = require("../support/settle");

// A device's card is read again every 20 s, its storage lines included,
// and at once when the tab shows again: the poll stops while the tab is
// hidden, and the card's "Seen …" and "Synced …" are worked out only when
// it renders. The device is a real one; its last-seen time and its usage
// are answered here, from `state`.

const sqlite = (ms) => new Date(ms).toISOString().slice(0, 19).replace("T", " ");

async function setUp(page, state) {
  const r = await page.request.post("/api/devices", { data: { name: "refresh card", device_type: "dap" } });
  expect(r.ok()).toBeTruthy();
  const id = (await r.json()).id;
  await page.route("**/api/devices", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    const response = await route.fetch();
    const devices = await response.json();
    for (const d of devices) if (d.id === id) d.last_seen_at = state.lastSeen;
    return route.fulfill({ response, json: devices });
  });
  await page.route(`**/api/devices/${id}/usage`, (route) => route.fulfill({
    json: { used_bytes: 1.7e9, max_size_bytes: null, over_limit: false, reported_free_bytes: state.free } }));
  return id;
}

async function open(page, id) {
  await trackFetches(page);
  await page.goto("/#/devices");
  await settled(page);
  return page.locator(`[data-testid="device-card"][data-device-id="${id}"]:visible`);
}

test("the storage lines are read again with the card every 20 s", async ({ page }) => {
  await page.clock.install();
  const state = { lastSeen: null, free: 124.8e9 };
  const id = await setUp(page, state);
  try {
    const card = await open(page, id);
    await expect(card.getByText("Actual free space on device: 124.8 GB")).toBeVisible();
    state.free = 126.9e9;
    await page.clock.runFor(21_000);
    // The refresh is a real request to the server; a loaded host can take
    // longer than the default 5 s to answer it.
    await expect(card.getByText("Actual free space on device: 126.9 GB")).toBeVisible({ timeout: 15_000 });
  } finally {
    await page.request.delete(`/api/devices/${id}`);
  }
});

test("coming back to the tab reads the card again at once", async ({ page }) => {
  await page.clock.install();
  const now = Date.now();
  const state = { lastSeen: sqlite(now - 23 * 60_000), free: 124.8e9 };
  const id = await setUp(page, state);
  try {
    const card = await open(page, id);
    await expect(card.getByText("Seen 23 minutes ago")).toBeVisible();
    await expect(card.getByText("Actual free space on device: 124.8 GB")).toBeVisible();
    // The page's clock stops here, so its 20 s refresh cannot stand in for
    // the one the event asks for, however long the server takes to answer.
    await page.clock.pauseAt(Date.now() + 1_000);
    state.lastSeen = sqlite(Date.now());
    state.free = 126.9e9;
    // Headless pages report "visible"; the listener only needs the event.
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    // The page asks for every device's storage, other specs' too, so a
    // loaded host can take longer than the default 5 s.
    await expect(card.getByText("Seen just now")).toBeVisible({ timeout: 15_000 });
    await expect(card.getByText("Actual free space on device: 126.9 GB")).toBeVisible({ timeout: 15_000 });
  } finally {
    await page.request.delete(`/api/devices/${id}`);
  }
});
