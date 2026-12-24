// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");

// The Synchro tab's By device view: one section per device the viewer owns
// or pinned, opening like Administration's, each listing what the device
// gets. The devices and their contents are set in the page and stubbed:
// what the server puts in /contents is tested in test_routes.

const hoursAgo = (n) => new Date(Date.now() - n * 3600000).toISOString().slice(0, 19).replace("T", " ");

const DEVICES = [
  { id: 901, name: "Player", device_type: "dap", is_own: 1, is_pinned: 0,
    sync_status: { last_synced_at: hoursAgo(2), pending_count: 9 },
    autofit: { enabled: true, percent: 50, albums: 6, tracks: 64, bytes: 2.1e9 } },
  { id: 902, name: "Phone", device_type: "phone", is_own: 1, is_pinned: 0,
    sync_status: { last_synced_at: hoursAgo(30), pending_count: 0 }, autofit: { enabled: false } },
  { id: 903, name: "Kitchen speaker", device_type: "phone", is_own: 0, is_pinned: 1,
    sync_status: { last_synced_at: null, pending_count: 0 }, autofit: { enabled: false } },
  { id: 904, name: "Someone else's", device_type: "phone", is_own: 0, is_pinned: 0,
    sync_status: { last_synced_at: null, pending_count: 0 }, autofit: { enabled: false } },
];

const CONTENTS = {
  901: {
    items: [
      { selection_id: 1, type: "album", target: "Cassia Wren||Hedgerow", title: "Hedgerow", artist: "Cassia Wren",
        tracks: 11, pending: 0, bytes: 412e6, created_by_username: "me", mine: true },
      { selection_id: 2, type: "album", target: "Driftglass||Sea Fog", title: "Sea Fog", artist: "Driftglass",
        tracks: 10, pending: 6, bytes: 388e6, created_by_username: "me", mine: true },
      { selection_id: 3, type: "album", target: "Fennwick Trio||Three Rooms", title: "Three Rooms", artist: "Fennwick Trio",
        tracks: 9, pending: 0, bytes: 301e6, created_by_username: "bob", mine: false },
      { selection_id: 4, type: "playlist", target: "7", title: "Summer", artist: null,
        tracks: 24, pending: 3, bytes: 1.2e9, created_by_username: "me", mine: true },
    ],
    waiting: [{ basket_item_id: 5, type: "album", target: "Kestrel||Vane", title: "Vane", artist: "Kestrel" }],
  },
  902: { items: [], waiting: [] },
  903: { items: [], waiting: [] },
};

async function setup(page, { saved } = {}) {
  const state = { writes: /** @type {any[]} */ ([]), contentsAsked: /** @type {string[]} */ ([]) };
  await page.addInitScript((s) => {
    if (s === undefined) localStorage.removeItem("trobar-sync-devices");
    else localStorage.setItem("trobar-sync-devices", JSON.stringify(s));
  }, saved);
  await page.route("**/api/devices/*/contents", (route) => {
    const id = route.request().url().split("/").slice(-2)[0];
    state.contentsAsked.push(id);
    return route.fulfill({ json: CONTENTS[id] });
  });
  await page.route("**/api/devices/*/usage", (route) => route.fulfill({
    json: { used_bytes: 6.1e9, max_size_bytes: 32e9, reported_free_bytes: 41e9, over_limit: false } }));
  await page.route("**/api/devices", (route) => route.request().method() === "GET"
    ? route.fulfill({ json: DEVICES }) : route.fallback());
  await page.route("**/api/selections/removal-count", (route) => route.fulfill({ json: { tracks: 11, bytes: 412e6 } }));
  await page.route("**/api/selections/toggle-device", (route) => {
    state.writes.push(route.request().postDataJSON());
    return route.fulfill({ json: { status: "ok" } });
  });
  await page.goto("/#/selections");
  await page.waitForFunction(() => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(async () => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    await d.loadDevices();
    await d.loadUsage();
    d.goToTab("selections");
  });
  return state;
}

const section = (page, name) => page.locator("[data-sync-device]", { has: page.getByRole("button", { name: new RegExp("^" + name) }) });

test("By device opens first, on the device synced last, and lists only own and pinned devices", async ({ page }) => {
  await setup(page);
  await expect(page.locator('[data-sync-view="device"]')).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("[data-sync-device]")).toHaveCount(3); // not "Someone else's"
  await expect(page.locator("[data-sync-device]", { hasText: "Someone else's" })).toHaveCount(0);
  await expect(section(page, "Player").getByRole("button").first()).toHaveAttribute("aria-expanded", "true");
  await expect(section(page, "Phone").getByRole("button").first()).toHaveAttribute("aria-expanded", "false");
  await expect(section(page, "Player")).toContainText("last synced 2 hours ago · 9 tracks waiting for the next sync");
  await expect(section(page, "Player")).toContainText("6.1 / 32.0 GB · 41.0 GB free on the device");
  await expect(section(page, "Kitchen speaker")).toContainText("Nothing synced yet");
  const results = await new AxeBuilder({ page }).include("[data-sync-by-device]").analyze();
  expect(results.violations).toEqual([]);
});

test("each item says its size, its state and who may remove it", async ({ page }) => {
  await setup(page);
  const player = section(page, "Player");
  const row = (title) => player.locator("[data-sync-item]", { hasText: title });
  await expect(row("Hedgerow")).toContainText("Cassia Wren · 11 tracks · 412 MB");
  await expect(row("Hedgerow").locator("[data-sync-item-state]")).toHaveText("on the device");
  await expect(row("Sea Fog").locator("[data-sync-item-state]")).toHaveText("6 tracks to go");
  await expect(row("Summer")).toContainText("24 tracks · 1.2 GB");
  await expect(row("Three Rooms")).toContainText("selected by bob");
  await expect(row("Three Rooms").locator("[data-sync-remove]")).toBeHidden();
  await expect(row("Vane").locator("[data-sync-item-state]")).toHaveText("not sent yet: in the basket");
  await expect(row("Vane").locator("[data-sync-remove]")).toBeHidden();
  await expect(row("Hedgerow").locator("[data-sync-remove]")).toBeVisible();
  // Groups by kind, then auto-fill, from the device's card.
  await expect(player.locator("[data-sync-group] > div:first-child")).toHaveText(["Albums", "Playlists", "Auto-fill"]);
  await expect(player.locator("[data-sync-group]").last()).toContainText("6 albums · 2.1 GB of most-played");
  await expect(player.locator("[data-sync-group]").last()).toContainText("64 tracks · up to 50%");
  // A device with nothing on it says so.
  await section(page, "Phone").getByRole("button").first().click();
  await expect(section(page, "Phone").locator("[data-sync-device-empty]")).toBeVisible();
});

test("Remove asks with what it frees, and Cancel keeps it", async ({ page }) => {
  const state = await setup(page);
  const remove = section(page, "Player").locator("[data-sync-item]", { hasText: "Hedgerow" }).locator("[data-sync-remove]");
  /** @type {string[]} */
  const asked = [];
  page.once("dialog", (dialog) => { asked.push(dialog.message()); dialog.dismiss(); });
  await remove.click();
  await expect.poll(() => asked.length).toBe(1);
  expect(asked[0]).toBe("Remove Hedgerow from Player? Its 11 tracks (412 MB) are deleted from Player at its next sync.");
  expect(state.writes).toEqual([]);
  page.once("dialog", (dialog) => dialog.accept());
  await remove.click();
  await expect.poll(() => state.writes).toEqual([
    { type: "album", target: "Cassia Wren||Hedgerow", device_id: 901, checked: false }]);
});

test("sections open and close one by one or all at once, and stay as left", async ({ page }) => {
  const state = await setup(page, { saved: { 902: true } });
  await expect(section(page, "Phone").getByRole("button").first()).toHaveAttribute("aria-expanded", "true");
  await expect(section(page, "Player").getByRole("button").first()).toHaveAttribute("aria-expanded", "false");
  expect(state.contentsAsked).not.toContain("901"); // a closed device isn't asked
  await page.getByRole("button", { name: "Open all" }).click();
  for (const name of ["Player", "Phone", "Kitchen speaker"]) {
    await expect(section(page, name).getByRole("button").first()).toHaveAttribute("aria-expanded", "true");
  }
  await page.getByRole("button", { name: "Close all" }).click();
  await section(page, "Kitchen speaker").getByRole("button").first().click();
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem("trobar-sync-devices") || "null")))
    .toEqual({ 901: false, 902: false, 903: true });
});
