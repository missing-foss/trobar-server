// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");
const { openProfileSections } = require("../support/profile");

// Keep a copy: a member's own Spotify playlists kept as playlists of their
// own, from a playlist's Actions, from the Profile card, and at Disconnect.
// The counts and the playlist rows are stubs; what the page sends is read
// from the requests.

const SUMMARY = { own: 9, own_missing: 31, kept: 0, followed: 5, unknown: 0, total: 14 };
const CONNECTED = { spotify_connected: true, spotify_display_name: "alice", spotify_experimental_enabled: true };

let template;

test.beforeAll(async ({ request }) => {
  const made = await (await request.post("/api/provider/playlists", { data: { title: "E2E keep template" } })).json();
  const all = await (await request.get("/api/provider/playlists")).json();
  template = all.find((p) => p.id === made.id);
  await request.delete(`/api/provider/playlists/${made.id}`);
});

async function routeKeep(page, summary, posted) {
  await page.route("**/api/profile/spotify/keep", async (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: summary });
    posted.push(route.request().postDataJSON());
    return route.fulfill({ json: { kept: 2, playlist_ids: [] } });
  });
}

async function openProfile(page) {
  await page.route("**/api/profile", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), ...CONNECTED } });
  });
  await page.goto("/#/profile");
  await page.waitForFunction(() => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(() => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("profile");
    d.setSubTab("profile", "account");
  });
  await openProfileSections(page);
}

async function openPlaylists(page, rows) {
  const list = rows.map((r) => ({ ...template, source_provider: "spotify", is_own: true, shared: 0,
    unresolved_count: 0, ...r }));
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

async function openActions(page, title) {
  // The menu is hidden until opened, so it is found by its label, not its role.
  const holder = page.locator("[data-playlist-actions]")
    .filter({ has: page.locator(`[role="menu"][aria-label="Actions for \u201c${title}\u201d"]`) });
  await holder.getByRole("button", { name: "Actions" }).click();
  const menu = holder.getByRole("menu");
  await expect(menu).toBeVisible();
  return menu;
}

test.describe("Keep a copy of Spotify playlists", () => {
  test("a playlist the member made offers Keep a copy; one they follow doesn't", async ({ page }) => {
    const posted = [];
    await routeKeep(page, SUMMARY, posted);
    await openPlaylists(page, [
      { id: 900001, title: "Road trip", spotify_own: true, track_count: 42, matched_count: 38 },
      { id: 900002, title: "Someone's mix", spotify_own: false, track_count: 10, matched_count: 10 },
    ]);
    const followed = await openActions(page, "Someone's mix");
    await expect(followed.locator("[data-spotify-keep-one]")).toBeHidden();
    await page.keyboard.press("Escape");

    const menu = await openActions(page, "Road trip");
    await menu.locator("[data-spotify-keep-one]").click();
    const dialog = page.locator("[data-spotify-keep-dialog]");
    await expect(dialog.getByRole("heading")).toHaveText("Keep a copy of “Road trip”?");
    await expect(dialog).toContainText("from this Spotify playlist's 42 tracks");
    await expect(dialog.locator("[data-spotify-keep-missing-choice] legend")).toHaveText("The 4 tracks not in your library");
    await expect(dialog).toContainText("The copy holds the 38 tracks found in your library.");
    await dialog.locator("[data-spotify-keep-leave-out]").check();
    await dialog.locator("[data-spotify-keep-confirm]").click();
    await expect(dialog).toBeHidden();
    expect(posted).toEqual([{ keep_missing: false, playlist_id: 900001 }]);
    await expect(page.getByText("Kept 2 copies in your playlists.")).toBeVisible();
  });

  test("the card keeps copies of all the member's own playlists", async ({ page }) => {
    const posted = [];
    await routeKeep(page, SUMMARY, posted);
    await openProfile(page);
    await page.locator("[data-spotify-keep-all]").click();
    const dialog = page.locator("[data-spotify-keep-dialog]");
    await expect(dialog.getByRole("heading")).toHaveText("Keep copies of my playlists?");
    await expect(dialog).toContainText("from each of the 9 Spotify playlists you made");
    await expect(dialog).toContainText("The 5 playlists you follow but didn't make aren't copied");
    await expect(dialog.locator("[data-spotify-keep-missing-choice] legend")).toHaveText("The 31 tracks not in your library");
    await expect(dialog.locator("[data-spotify-keep-confirm]")).toHaveText("Keep 9 copies");
    await dialog.locator("[data-spotify-keep-confirm]").click();
    await expect(dialog).toBeHidden();
    expect(posted).toEqual([{ keep_missing: true }]);
  });

  test("with nothing of their own, the card's dialog says so and offers no Keep", async ({ page }) => {
    await routeKeep(page, { own: 0, own_missing: 0, kept: 0, followed: 3, unknown: 2, total: 5 }, []);
    await openProfile(page);
    await page.locator("[data-spotify-keep-all]").click();
    const dialog = page.locator("[data-spotify-keep-dialog]");
    await expect(dialog.locator("[data-spotify-keep-none]")).toBeVisible();
    await expect(dialog).toContainText("Trobar hasn't yet read who made 2 of your Spotify playlists");
    await expect(dialog.locator("[data-spotify-keep-confirm]")).toBeHidden();
    await expect(dialog.locator("[data-spotify-keep-missing-choice]")).toBeHidden();
  });

  test("copies kept earlier are counted apart and not offered again", async ({ page }) => {
    const posted = [];
    await routeKeep(page, { ...SUMMARY, own: 2, own_missing: 3, kept: 7 }, posted);
    await openProfile(page);
    await page.locator("[data-spotify-keep-all]").click();
    const dialog = page.locator("[data-spotify-keep-dialog]");
    await expect(dialog.locator("[data-spotify-keep-kept]")).toBeVisible();
    await expect(dialog.locator("[data-spotify-keep-kept]")).toHaveText(
      "You already kept copies of 7 of your playlists: those copies stay, and those playlists aren't copied again.");
    await expect(dialog.locator("[data-spotify-keep-confirm]")).toHaveText("Keep 2 copies");
    await expect(dialog.locator("[data-spotify-keep-none]")).toBeHidden();
  });

  test("with every own playlist kept already, Keep offers nothing and Disconnect keeps nothing twice", async ({ page }) => {
    await routeKeep(page, { own: 0, own_missing: 0, kept: 1, followed: 2, unknown: 0, total: 3 }, []);
    const sent = [];
    await page.route("**/api/profile/spotify", async (route) => {
      sent.push(route.request().postDataJSON());
      await route.fulfill({ json: { spotify_connected: false } });
    });
    await openProfile(page);
    await page.locator("[data-spotify-keep-all]").click();
    const keep = page.locator("[data-spotify-keep-dialog]");
    await expect(keep.locator("[data-spotify-keep-kept]")).toHaveText(
      "You already kept a copy of 1 of your playlists: that copy stays, and the playlist isn't copied again.");
    await expect(keep.locator("[data-spotify-keep-none]")).toBeHidden();
    await expect(keep.locator("[data-spotify-keep-confirm]")).toBeHidden();
    await keep.getByRole("button", { name: "Cancel" }).click();
    await expect(keep).toBeHidden();

    await page.locator("[data-spotify-disconnect]").click();
    const dialog = page.locator("[data-spotify-disconnect-dialog]");
    await expect(dialog.locator("[data-spotify-disconnect-kept]")).toBeVisible();
    await expect(dialog.locator("[data-spotify-disconnect-choice]")).toBeHidden();
    await dialog.locator("[data-spotify-disconnect-confirm]").click();
    expect(sent).toEqual([{ keep_copies: false }]);
  });

  for (const [choice, keep] of [["data-spotify-disconnect-keep", true], ["data-spotify-disconnect-delete", false]]) {
    test(`Disconnect sends the choice: ${choice}`, async ({ page }) => {
      await routeKeep(page, SUMMARY, []);
      const sent = [];
      await page.route("**/api/profile/spotify", async (route) => {
        sent.push(route.request().postDataJSON());
        // The real route, for a member with no link: it checks the body.
        const response = await route.fetch();
        expect(response.status()).toBe(200);
        await route.fulfill({ response, json: { ...(await response.json()), spotify_connected: false } });
      });
      await openProfile(page);
      await page.locator("[data-spotify-disconnect]").click();
      const dialog = page.locator("[data-spotify-disconnect-dialog]");
      await expect(dialog.locator("[data-spotify-disconnect-choice]")).toBeVisible();
      await expect(dialog).toContainText("Keep copies of my own playlists (9)");
      await expect(dialog).toContainText("The 5 playlists you follow but didn't make are deleted");
      await expect(dialog).toContainText("All 14 Spotify playlists go");
      await expect(dialog.locator("[data-spotify-disconnect-keep]")).toBeChecked();
      await dialog.locator(`[${choice}]`).check();
      await dialog.locator("[data-spotify-disconnect-confirm]").click();
      await expect(dialog).toBeHidden();
      expect(sent).toEqual([{ keep_copies: keep }]);
    });
  }

  test("Disconnect with nothing of their own offers no choice and keeps nothing", async ({ page }) => {
    await routeKeep(page, { own: 0, own_missing: 0, kept: 0, followed: 2, unknown: 0, total: 2 }, []);
    const sent = [];
    await page.route("**/api/profile/spotify", async (route) => {
      sent.push(route.request().postDataJSON());
      await route.fulfill({ json: { spotify_connected: false } });
    });
    await openProfile(page);
    await page.locator("[data-spotify-disconnect]").click();
    const dialog = page.locator("[data-spotify-disconnect-dialog]");
    await expect(dialog.locator("[data-spotify-disconnect-confirm]")).toBeEnabled();
    await expect(dialog.locator("[data-spotify-disconnect-choice]")).toBeHidden();
    await dialog.locator("[data-spotify-disconnect-confirm]").click();
    expect(sent).toEqual([{ keep_copies: false }]);
  });

  for (const scheme of ["light", "dark"]) {
    test(`the Keep and Disconnect dialogs pass axe, ${scheme}`, async ({ page }) => {
      await routeKeep(page, SUMMARY, []);
      await openProfile(page);
      await page.evaluate((m) => document.documentElement.setAttribute("data-theme", m), scheme);
      await page.locator("[data-spotify-keep-all]").click();
      await expect(page.locator("[data-spotify-keep-missing-choice]")).toBeVisible();
      let results = await new AxeBuilder({ page }).include("[data-spotify-keep-dialog]")
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(results.violations).toEqual([]);
      await page.locator("[data-spotify-keep-dialog]").getByRole("button", { name: "Cancel" }).click();
      await page.locator("[data-spotify-disconnect]").click();
      await expect(page.locator("[data-spotify-disconnect-choice]")).toBeVisible();
      results = await new AxeBuilder({ page }).include("[data-spotify-disconnect-dialog]")
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(results.violations).toEqual([]);
    });
  }
});
