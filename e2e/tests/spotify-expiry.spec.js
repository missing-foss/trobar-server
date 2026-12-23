// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("@axe-core/playwright").default;
const { openProfileSections } = require("../support/profile");

// How long a Spotify link lasts (spotify_expiry.py): the Profile card says
// when it was made and when Spotify ends it, warns from 14 days before,
// asks a link made before Trobar kept the date to reconnect once, and once
// the link ended says when its playlists go. The profile is answered here;
// nothing is written, so the shared session is fine.

const DAY = 86400000;
const sql = (ms) => new Date(ms).toISOString().slice(0, 19).replace("T", " ");

const LINK = { linked_at: null, expires_at: null, expiring: false, no_date: false, ended: null };
const BASE = { spotify_connected: true, spotify_display_name: "alice", spotify_experimental_enabled: true,
  spotify_available: true, tidal_connected: false };

async function open(page, extra, link) {
  await page.route("**/api/profile", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), ...BASE, ...extra,
      spotify_link: { ...LINK, ...link } } });
  });
  await page.goto("/#/profile");
  await page.waitForFunction(() => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(() => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("profile");
    d.setSubTab("profile", "account");
  });
  await openProfileSections(page);
  const spotify = page.locator('[data-streaming-card="spotify"]');
  await expect(spotify).toBeVisible();
  return spotify;
}

const header = (page) => page.locator('[data-profile-section="streaming"] h2 button');

const CONNECTED = { linked_at: sql(Date.now() - 2 * DAY), expires_at: sql(Date.now() + 180 * DAY) };
const EXPIRING = { linked_at: sql(Date.now() - 170 * DAY), expires_at: sql(Date.now() + 10 * DAY - 3600000),
  expiring: true };
const ENDED = { ended: { at: sql(Date.now() - DAY), delete_at: sql(Date.now() + 4 * DAY), why: "expired",
  playlists: 14 } };

test.describe("Spotify link expiry", () => {
  test("a fresh link says when it was made and when Spotify ends it, and nothing more", async ({ page }) => {
    const spotify = await open(page, {}, CONNECTED);
    await expect(spotify.locator("[data-spotify-linked-on]")).toHaveText(
      /^Connected on .+\. Spotify ends every connection after 6 months, so Trobar asks you to reconnect before .+\.$/);
    await expect(spotify.locator("[data-spotify-expiring]")).toBeHidden();
    await expect(spotify.locator("[data-spotify-reconnect]")).toBeHidden();
    await expect(spotify.locator("[data-spotify-disconnect]")).toBeVisible();
    await expect(header(page).locator("span.rounded-full")).toHaveCount(0);
  });

  test("from 14 days before the end, the card and its header ask for a reconnect", async ({ page }) => {
    const spotify = await open(page, {}, EXPIRING);
    await expect(spotify.locator("[data-spotify-expiring]")).toContainText(
      /Spotify ends this connection on .+, in 10 days: it lasts 6 months/);
    await expect(spotify.locator("[data-spotify-linked-on]")).toBeHidden();
    await expect(spotify.locator("[data-spotify-reconnect]")).toHaveAttribute("href", "/profile/spotify/connect");
    await expect(spotify.locator("[data-spotify-reconnect]")).toHaveText("Reconnect Spotify");
    await expect(header(page)).toContainText("Spotify: reconnect by");
  });

  test("a link made before the date was kept asks for one reconnect", async ({ page }) => {
    const spotify = await open(page, {}, { no_date: true });
    await expect(spotify.locator("[data-spotify-expiring]")).toContainText("Reconnect once to start a new 6 months");
    await expect(spotify.locator("[data-spotify-reconnect]")).toBeVisible();
    await expect(header(page)).toContainText("Spotify: reconnect once");
  });

  test("with the switch off, no warning and no Reconnect: it couldn't work", async ({ page }) => {
    const spotify = await open(page, { spotify_experimental_enabled: false }, EXPIRING);
    await expect(spotify.locator("[data-spotify-expiring]")).toBeHidden();
    await expect(spotify.locator("[data-spotify-reconnect]")).toBeHidden();
    await expect(spotify.locator("[data-spotify-paused]")).toBeVisible();
  });

  test("an ended link says when its playlists go, and offers Reconnect and Keep copies", async ({ page }) => {
    const spotify = await open(page, { spotify_connected: false }, ENDED);
    await expect(spotify.locator("[data-spotify-status]")).toHaveText("Not connected");
    // The span: its box adds whitespace around it.
    await expect(spotify.locator("[data-spotify-ended] span")).toHaveText(new RegExp(
      "^Spotify ended the connection on .+: connections last 6 months\\. Your 14 Spotify playlists stopped "
      + "syncing, and Trobar deletes them here on .+ unless you reconnect\\. Copies you keep stay\\.$"));
    await expect(spotify.locator("[data-spotify-reconnect]")).toBeVisible();
    await expect(spotify.locator("[data-spotify-keep-all]")).toBeVisible();
    await expect(spotify.locator("[data-spotify-disconnect]")).toBeHidden();
    await expect(header(page)).toContainText("Spotify: connection ended");
    await expect(header(page)).toContainText("Spotify connection ended");
  });

  test("a link refused inside the 6 months says so, one playlist in the singular", async ({ page }) => {
    const spotify = await open(page, { spotify_connected: false },
      { ended: { ...ENDED.ended, why: "refused", playlists: 1 } });
    await expect(spotify.locator("[data-spotify-ended]")).toContainText("Trobar lost access to your Spotify account on");
    await expect(spotify.locator("[data-spotify-ended]")).toContainText(
      "Your 1 Spotify playlist stopped syncing, and Trobar deletes it here on");
  });

  test("a link left without the server's app: no Reconnect, the admin is the way back", async ({ page }) => {
    const spotify = await open(page, { spotify_connected: false, spotify_available: false },
      { ended: { ...ENDED.ended, why: "no_app" } });
    await expect(spotify.locator("[data-spotify-ended]")).toContainText(
      "This server no longer has a Spotify app set up");
    await expect(spotify.locator("[data-spotify-ended]")).toContainText("unless an admin sets the app up again");
    await expect(spotify.locator("[data-spotify-reconnect]")).toBeHidden();
  });

  test("a link whose app Spotify refused: no Reconnect, the admin fixes the app", async ({ page }) => {
    const spotify = await open(page, { spotify_connected: false },
      { ended: { ...ENDED.ended, why: "app_refused" } });
    await expect(spotify.locator("[data-spotify-ended]")).toContainText(
      "Spotify refused this server's Spotify app on");
    await expect(spotify.locator("[data-spotify-ended]")).not.toContainText("no longer has a Spotify app");
    await expect(spotify.locator("[data-spotify-ended]")).toContainText("unless an admin sets the app up again");
    await expect(spotify.locator("[data-spotify-reconnect]")).toBeHidden();
  });

  test("the bell says the same three things", async ({ page }) => {
    const until = sql(Date.now() + 4 * DAY);
    const note = (key, severity, params) => ({ key, instance: "1", kind: "spotify_link", severity, since: null,
      target: { tab: "profile", sub: "account", field: "profile-spotify" }, params });
    await page.route("**/api/notifications", (route) => route.fulfill({ json: { mine: [
      note("account:spotify:rejected", "error", { state: "ended", why: "expired", delete_at: until, count: 2 }),
      note("account:spotify:expiring", "warning", { state: "expiring", expires_at: until }),
      note("account:spotify:no_date", "warning", { state: "no_date" }),
      note("account:spotify:app", "error", { state: "ended", why: "app_refused", delete_at: until, count: 2 }),
    ], server: [] } }));
    await page.goto("/#/home");
    await page.locator("[data-notif-bell]").click();
    const item = (key) => page.locator(`[data-notif-key="${key}"]`);
    await expect(item("account:spotify:rejected")).toContainText("Spotify connection ended");
    await expect(item("account:spotify:rejected")).toContainText("Trobar deletes your Spotify playlists here on");
    await expect(item("account:spotify:expiring")).toContainText("Reconnect Spotify by");
    await expect(item("account:spotify:no_date")).toContainText("Reconnect Spotify once");
    await expect(item("account:spotify:app")).toContainText("Spotify refused this server's Spotify app.");
  });

  for (const [name, extra, link] of [
    ["expiring", {}, EXPIRING],
    ["ended", { spotify_connected: false }, ENDED],
  ]) {
    for (const scheme of ["light", "dark"]) {
      test(`the ${name} card passes axe, ${scheme}`, async ({ page }) => {
        await open(page, extra, link);
        await page.evaluate((m) => document.documentElement.setAttribute("data-theme", m), scheme);
        const results = await new AxeBuilder({ page }).include('[data-streaming-card="spotify"]')
          .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
        expect(results.violations).toEqual([]);
      });
    }
  }
});
