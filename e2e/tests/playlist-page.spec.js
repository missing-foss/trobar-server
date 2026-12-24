// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");

// A playlist's own page, opened from its name in the Playlists list. The list,
// the entries and where it syncs are stubbed: what the server puts in
// /devices is tested in test_routes (PlaylistDevicesTests).

const PLAYLISTS = [
  { id: 71, title: "Garden mix", source_provider: "trobar", is_own: 1, track_count: 3, matched_count: 3 },
  { id: 72, title: "From the shop", source_provider: "tidal", is_own: 0, owner_username: "bob",
    track_count: 3, matched_count: 2 },
  { id: 73, title: "Made on the go", source_provider: "device", source_device_name: "Ana's player", source_device_type: "dap",
    source_device_icon: "dap-buttons", is_own: 1, track_count: 1, matched_count: 0 },
];
const TRACKS = {
  71: [
    { entry_id: 1, track_id: 11, artist: "Cassia Wren", title: "Hedgerow", album: "Hedgerow", duration: 245 },
    { entry_id: 2, track_id: 12, artist: "Driftglass", title: "Sea Fog", album: "Studies", duration: 61 },
    { entry_id: 3, track_id: 13, artist: "Fennwick Trio", title: "Rooms", album: "Three Rooms", duration: 300 },
  ],
  72: [
    { entry_id: 4, track_id: 14, artist: "Kestrel & Vane", title: "Vane", album: "Weathervane", duration: 200 },
    { entry_id: 5, track_id: null, artist: "Nobody Here", title: "Elsewhere", album: "Gone", duration: null },
    { entry_id: 6, track_id: 15, artist: "Ilse", title: "North", album: "Maps", duration: 180 },
  ],
  73: [{ entry_id: 7, track_id: null, artist: "", title: "01 Song", album: null, duration: null }],
};
const DEVICES = {
  71: [
    { device_id: 901, name: "Phone", device_type: "phone", icon: "phone", tracks: 3, pending: 0, mine: true, selected_by: [] },
    { device_id: 902, name: "Player", device_type: "dap", icon: "dap-buttons", tracks: 3, pending: 2, mine: true, selected_by: [] },
  ],
  72: [{ device_id: 902, name: "Player", device_type: "dap", icon: "dap-buttons", tracks: 2, pending: 0, mine: false, selected_by: ["bob"] }],
  73: [],
};

async function setup(page) {
  const state = { writes: /** @type {any[]} */ ([]), devices: JSON.parse(JSON.stringify(DEVICES)) };
  await page.route("**/api/provider/playlists", (r) => r.request().method() === "GET" ? r.fulfill({ json: PLAYLISTS }) : r.fallback());
  await page.route("**/api/provider/playlists/*/tracks", (r) => r.fulfill({ json: { tracks: TRACKS[r.request().url().split("/").slice(-2)[0]] } }));
  await page.route("**/api/provider/playlists/*/devices", (r) => r.fulfill({ json: state.devices[r.request().url().split("/").slice(-2)[0]] }));
  await page.route("**/api/selections/removal-count", (r) => r.fulfill({ json: { tracks: 3, bytes: 9e6 } }));
  await page.route("**/api/selections/toggle-device", (r) => {
    const body = r.request().postDataJSON();
    state.writes.push(body);
    state.devices[71] = state.devices[71].filter((d) => d.device_id !== body.device_id);
    return r.fulfill({ json: { status: "ok" } });
  });
  await page.goto("/#/playlists");
  await page.waitForFunction(() => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(async () => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("playlists");
    await d.loadPlaylists();
  });
  return state;
}

test("the name opens the page: source, tracks in order, where it syncs; Back returns", async ({ page }) => {
  await setup(page);
  await page.getByRole("button", { name: "Open Garden mix" }).click();
  const pg = page.locator("[data-playlist-page]");
  await expect(pg.getByRole("heading", { name: "Garden mix" })).toBeVisible();
  await expect(page.locator("[data-playlists-list-view]")).toBeHidden();
  await expect(pg.locator("[data-playlist-page-source]")).toHaveText("Made in Trobar");
  await expect(pg.locator("[data-playlist-page-track]")).toHaveText([/Hedgerow.*4:05/s, /Sea Fog.*1:01/s, /Rooms.*5:00/s]);
  const devices = pg.locator("[data-playlist-page-device]");
  await expect(devices).toHaveCount(2);
  await expect(devices.nth(0).locator("[data-playlist-page-device-state]")).toHaveText("on the device");
  await expect(devices.nth(1).locator("[data-playlist-page-device-state]")).toHaveText("2 tracks to go");
  // Its own actions, with the list menu's rules: Edit and Delete for one's own Trobar playlist.
  const actions = pg.locator("[data-playlist-page-actions]");
  await expect(actions.getByRole("button", { name: "Edit", exact: true })).toBeVisible();
  await expect(actions.getByRole("button", { name: "Delete…" })).toBeVisible();
  const results = await new AxeBuilder({ page }).include("[data-playlist-page]").analyze();
  expect(results.violations).toEqual([]);
  await pg.locator("[data-playlist-page-back]").click();
  await expect(page.locator("[data-playlists-list-view]")).toBeVisible();
  await expect(pg).toBeHidden();
});

test("a playlist made on a player names it, and a track with no artist says so", async ({ page }) => {
  await setup(page);
  await page.getByRole("button", { name: "Open Made on the go" }).click();
  const pg = page.locator("[data-playlist-page]");
  await expect(pg.locator("[data-playlist-page-source]")).toHaveText("From Ana's player");
  await expect(pg.locator("[data-playlist-page-nowhere]")).toHaveText(
    "It's already on Ana's player, where it was made. No other device gets it yet.");
  await expect(pg.locator("[data-playlist-page-track]")).toContainText("unknown artist");
});

test("another service's playlist: read-only, owner named, a missing track greyed, someone else's device locked", async ({ page }) => {
  await setup(page);
  await page.getByRole("button", { name: "Open From the shop" }).click();
  const pg = page.locator("[data-playlist-page]");
  await expect(pg.locator("[data-playlist-page-source]")).toHaveText("Tidal · owned by bob · read-only here: its content follows Tidal");
  await expect(pg.locator("[data-playlist-page-track]", { hasText: "Elsewhere" }).locator("[data-playlist-page-missing]")).toBeVisible();
  await expect(pg.locator("[data-playlist-page-track]", { hasText: "Vane" }).locator("[data-playlist-page-missing]")).toBeHidden();
  const player = pg.locator("[data-playlist-page-device]");
  await expect(player).toContainText("selected by bob");
  await expect(player.locator("[data-playlist-page-remove]")).toBeHidden();
  const actions = pg.locator("[data-playlist-page-actions]");
  await expect(actions.getByRole("button", { name: "Edit", exact: true })).toBeHidden();
  await expect(actions.getByRole("button", { name: "Delete…" })).toBeHidden();
});

test("Remove asks with the count, and Cancel keeps it", async ({ page }) => {
  const state = await setup(page);
  await page.getByRole("button", { name: "Open Garden mix" }).click();
  const remove = page.locator("[data-playlist-page-device]", { hasText: "Phone" }).locator("[data-playlist-page-remove]");
  /** @type {string[]} */
  const asked = [];
  page.once("dialog", (d) => { asked.push(d.message()); d.dismiss(); });
  await remove.click();
  await expect.poll(() => asked.length).toBe(1);
  expect(asked[0]).toContain("Remove Garden mix from Phone? Its 3 tracks are deleted from Phone at its next sync");
  expect(state.writes).toEqual([]);
  page.once("dialog", (d) => d.accept());
  await remove.click();
  await expect.poll(() => state.writes).toEqual([{ type: "playlist", target: "71", device_id: 901, checked: false }]);
  await expect(page.locator("[data-playlist-page-device]")).toHaveCount(1); // reloaded
});

test("a playlist synced nowhere says so, and Add to a device opens the picker", async ({ page }) => {
  const state = await setup(page);
  state.devices[71] = [];
  await page.getByRole("button", { name: "Open Garden mix" }).click();
  await expect(page.locator("[data-playlist-page-nowhere]")).toBeVisible();
  await page.getByRole("button", { name: "Add to a device…" }).click();
  await expect.poll(() => page.evaluate(() => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    return [d.picker.open, d.picker.type, d.picker.target];
  })).toEqual([true, "playlist", "71"]);
});
