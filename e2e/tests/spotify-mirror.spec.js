// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");

// Mirrors of Spotify playlists: only the ones the member's account made. The
// picker of a followed playlist says why and offers no mirror to switch on,
// only one still on to switch off. The playlist rows are stubs built on a
// real row's shape; the refusal itself is the server's (test_routes).

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const CONFIGURED = { mirror_folder_configured: true, jellyfin_mirror_configured: true };

let template;

test.beforeAll(async ({ request }) => {
  const made = await (await request.post("/api/provider/playlists", { data: { title: "E2E mirror template" } })).json();
  const all = await (await request.get("/api/provider/playlists")).json();
  template = all.find((p) => p.id === made.id);
  await request.delete(`/api/provider/playlists/${made.id}`);
});

async function openPlaylists(page, rows) {
  const list = rows.map((r) => ({ ...template, source_provider: "spotify", is_own: true, shared: 0,
    unresolved_count: 0, track_count: 12, matched_count: 10, ...CONFIGURED, ...r }));
  await page.route("**/api/provider/playlists", (route) =>
    route.request().method() === "GET" ? route.fulfill({ json: list }) : route.continue());
  await page.goto("/#/playlists");
  await page.waitForFunction(() => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(async () => {
    const a = window.Alpine.$data(document.querySelector("[x-data]"));
    a.goToTab("playlists");
    await a.loadPlaylists();
  });
}

async function openPicker(page, title) {
  const holder = page.locator("[data-playlist-actions]")
    .filter({ has: page.locator(`[role="menu"][aria-label="Actions for “${title}”"]`) });
  await holder.getByRole("button", { name: "Actions" }).click();
  await holder.getByRole("menuitem", { name: "Mirror…" }).click();
  const picker = page.locator("#mirror-picker-overlay");
  await expect(picker).toBeVisible();
  return picker;
}

const sinkRows = (picker) => picker.locator("button").filter({ hasNotText: "Close" });

test.describe("Mirrors of Spotify playlists", () => {
  test("a followed playlist's picker says why and offers nothing to switch on", async ({ page }) => {
    await openPlaylists(page, [
      { id: 900101, title: "Road trip", spotify_followed: false },
      { id: 900102, title: "Someone's mix", spotify_followed: true },
    ]);
    let picker = await openPicker(page, "Someone's mix");
    await expect(picker.locator("[data-mirror-spotify-followed]")).toHaveText(
      "Only playlists you made on Spotify can be mirrored: Spotify's terms don't allow copying someone else's playlist to another service.");
    await expect(sinkRows(picker)).toHaveCount(0);
    const results = await new AxeBuilder({ page }).include("#mirror-picker-overlay").withTags(WCAG).analyze();
    expect(results.violations).toEqual([]);
    await picker.getByRole("button", { name: "Close" }).click();

    picker = await openPicker(page, "Road trip");
    await expect(picker.locator("[data-mirror-spotify-followed]")).toBeHidden();
    await expect(sinkRows(picker)).toHaveCount(2);
  });

  test("a followed playlist still mirrored lists that mirror, to switch it off", async ({ page }) => {
    await openPlaylists(page, [
      { id: 900103, title: "Someone's mix", spotify_followed: true, jellyfin_mirror_enabled: true },
    ]);
    const posted = [];
    await page.route("**/api/provider/playlists/900103/mirror", (route) => {
      posted.push(route.request().postDataJSON());
      return route.fulfill({ json: { jellyfin_mirror_enabled: false, mirror_coverage: {}, mirror_overwritten: {} } });
    });
    const picker = await openPicker(page, "Someone's mix");
    await expect(picker.locator("[data-mirror-spotify-followed]")).toBeVisible();
    await expect(sinkRows(picker)).toHaveCount(1);
    await sinkRows(picker).first().click();
    await expect.poll(() => posted).toEqual([{ enabled: false, sink: "jellyfin" }]);
  });
});
