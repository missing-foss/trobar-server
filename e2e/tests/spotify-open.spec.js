// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("@axe-core/playwright").default;

// A playlist from Spotify links back to it there: the row's Spotify icon,
// and an "Open in Spotify" action on the playlist's page. The rows are stubs
// built on a real row's shape; which rows get a link is the server's
// (test_routes).

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const URL = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M";

let template;

test.beforeAll(async ({ request }) => {
  const made = await (await request.post("/api/provider/playlists", { data: { title: "E2E open template" } })).json();
  const all = await (await request.get("/api/provider/playlists")).json();
  template = all.find((p) => p.id === made.id);
  await request.delete(`/api/provider/playlists/${made.id}`);
});

async function openPlaylists(page, rows) {
  const list = rows.map((r) => ({ ...template, is_own: true, shared: 0,
    unresolved_count: 0, track_count: 12, matched_count: 10, ...r }));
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

test.describe("Open in Spotify", () => {
  test("a Spotify playlist's row and page link to it on Spotify; others don't", async ({ page }) => {
    await openPlaylists(page, [
      { id: 900201, title: "Road trip", source_provider: "spotify", spotify_url: URL },
      { id: 900202, title: "Kitchen", source_provider: "trobar", spotify_url: null },
    ]);
    const rowLinks = page.locator("[data-playlist-spotify-link]:visible");
    await expect(rowLinks).toHaveCount(1);
    const link = page.getByRole("link", { name: "Open in Spotify" });
    await expect(link).toHaveCount(1);
    await expect(link).toHaveAttribute("href", URL);
    await expect(link).toHaveAttribute("target", "_blank");
    await expect(link).toHaveAttribute("rel", "noopener noreferrer");
    const results = await new AxeBuilder({ page }).include("[data-playlist-spotify-link]").withTags(WCAG).analyze();
    expect(results.violations).toEqual([]);

    await page.getByRole("button", { name: "Open Road trip" }).click();
    const action = page.locator("[data-playlist-page-actions]").getByRole("link", { name: "Open in Spotify" });
    await expect(action).toBeVisible();
    await expect(action).toHaveAttribute("href", URL);
    await page.locator("[data-playlist-page-back]").click();

    await page.getByRole("button", { name: "Open Kitchen" }).click();
    await expect(page.locator("[data-playlist-page-actions]").getByRole("link", { name: "Open in Spotify" })).toHaveCount(0);
  });
});
