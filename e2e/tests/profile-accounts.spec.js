// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");
const { openProfileSections } = require("../support/profile");

// Profile > Accounts (#682): each section shows only what is set up, a line
// saying what it is for, and Add...; a card added there is empty until its
// first field is saved, and Remove before then drops it. Runs on a user of
// its own: saving and removing accounts would change the shared one.

const PASSWORD = "e2e-password-not-a-secret";
const UNSET = {
  lastfm_username: null, lastfm_api_key: null, lastfm_session_state: "none",
  listenbrainz_username: null, listenbrainz_token_state: "none",
  maloja_url: null, maloja_api_key_state: "none", koito_url: null, koito_api_key_state: "none",
  tidal_connected: false, tidal_available: false, spotify_connected: false, spotify_experimental_enabled: false,
  subsonic_available: false, subsonic_username: null,
};

async function open(page, extra) {
  if (extra) {
    await page.route("**/api/profile", async (route) => {
      const response = await route.fetch();
      await route.fulfill({ response, json: { ...(await response.json()), ...UNSET, ...extra } });
    });
  }
  await page.goto("/#/profile");
  await page.waitForFunction(() => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(() => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("profile");
    d.setSubTab("profile", "account");
  });
  await openProfileSections(page);
}

const card = (page, id) => page.locator(`[data-scrobbler-card="${id}"]`);
// Alpine reveals an x-show element in an animation frame. Delaying every
// frame puts that reveal after $nextTick, the order that once left an added
// card's field unfocused under load in CI.
const slowFrames = (context) => context.addInitScript(() => {
  const frame = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = (cb) => setTimeout(() => frame(cb), 50);
});
const choices = async (page, dialog) =>
  (await page.locator(`${dialog} button span.font-medium`).allTextContents()).map((s) => s.trim());

test.describe("Profile accounts", () => {
  let user;
  let context;
  test.beforeEach(async ({ request, browser }) => {
    const username = `accounts-${Date.now()}`;
    const resp = await request.post("/api/admin/users", { data: { username, password: PASSWORD } });
    expect(resp.ok()).toBeTruthy();
    user = (await resp.json()).find((u) => u.username === username);
    context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
    const login = await context.request.post("/login", { form: { username, password: PASSWORD } });
    expect(new URL(login.url()).pathname).not.toBe("/login");
  });
  test.afterEach(async ({ request }) => {
    // A route handler can still be in route.fetch() when a test ends: Remove
    // saves the profile (PUT /api/profile) after the DELETE the test waits
    // for. Let it finish, or closing the context disposes its response.
    for (const page of context.pages()) await page.unrouteAll({ behavior: "wait" });
    await context.close();
    await request.delete(`/api/admin/users/${user.id}`);
  });

  test("nothing set up: each section says what it is for and offers Add", async () => {
    const page = await context.newPage();
    await open(page, { tidal_available: true });
    await expect(page.locator("[data-streaming-empty]")).toHaveText("No streaming account yet.");
    await expect(page.locator("[data-scrobblers-empty]")).toHaveText("No scrobbler account yet.");
    await expect(page.locator("[data-scrobbler-card]:visible")).toHaveCount(0);
    await expect(page.locator("[data-streaming-card]:visible")).toHaveCount(0);
    await page.locator("[data-scrobbler-add]").click();
    expect(await choices(page, "[data-scrobbler-add-dialog]")).toEqual(["Last.fm", "ListenBrainz", "Maloja", "Koito"]);
    await page.locator("[data-scrobbler-add-dialog]").getByRole("button", { name: "Cancel" }).click();
    await page.locator("[data-streaming-add]").click();
    // Only what the admin turned on: Tidal here, not Spotify or Navidrome.
    expect(await choices(page, "[data-streaming-add-dialog]")).toEqual(["Tidal"]);
  });

  test("with no streaming service turned on, there is nothing to add", async () => {
    const page = await context.newPage();
    await open(page, {});
    await expect(page.locator("[data-streaming-empty]")).toBeVisible();
    await expect(page.locator("[data-streaming-add]")).toBeHidden();
  });

  test("the streaming dialog lists what the admin turned on, less what is connected", async () => {
    const page = await context.newPage();
    await open(page, { tidal_available: true, tidal_connected: true, tidal_display_name: "alice",
      spotify_experimental_enabled: true, subsonic_available: true });
    await expect(page.locator('[data-streaming-card="tidal"]')).toBeVisible();
    await page.locator("[data-streaming-add]").click();
    expect(await choices(page, "[data-streaming-add-dialog]")).toEqual(["Spotify (experimental)", "Navidrome"]);
  });

  test("an added card is empty and focused; Remove before saving drops it and sends nothing", async () => {
    await slowFrames(context);
    const page = await context.newPage();
    await open(page);
    const puts = [];
    page.on("request", (r) => { if (r.method() !== "GET" && r.url().includes("/api/profile")) puts.push(r.url()); });
    await page.locator("[data-scrobbler-add]").click();
    await page.locator("[data-scrobbler-add-dialog]").getByRole("button", { name: /^ListenBrainz/ }).click();
    await expect(card(page, "listenbrainz")).toBeVisible();
    await expect(page.locator("#profile-listenbrainz-username")).toBeFocused();
    await expect(page.locator("#profile-listenbrainz-username")).toHaveValue("");
    await expect(page.locator("[data-scrobblers-empty]")).toBeHidden();
    await card(page, "listenbrainz").getByRole("button", { name: "Remove" }).first().click();
    await expect(card(page, "listenbrainz")).toBeHidden();
    await expect(page.locator("[data-scrobblers-empty]")).toBeVisible();
    expect(puts).toEqual([]);
  });

  test("an added Navidrome card focuses its username field", async () => {
    await slowFrames(context);
    const page = await context.newPage();
    await open(page, { subsonic_available: true });
    await page.locator("[data-streaming-add]").click();
    await page.locator("[data-streaming-add-dialog]").getByRole("button", { name: /^Navidrome/ }).click();
    await expect(page.locator("#profile-subsonic-username")).toBeVisible();
    await expect(page.locator("#profile-subsonic-username")).toBeFocused();
  });

  test("a card shows once saved, stays while its field is cleared, and Remove clears and saves", async () => {
    const page = await context.newPage();
    await open(page);
    await page.locator("[data-scrobbler-add]").click();
    await page.locator("[data-scrobbler-add-dialog]").getByRole("button", { name: /^ListenBrainz/ }).click();
    await page.locator("[data-scrobbler-add]").click();
    await page.locator("[data-scrobbler-add-dialog]").getByRole("button", { name: /^Koito/ }).click();
    await expect(card(page, "koito")).toBeVisible();
    await page.locator("#profile-listenbrainz-username").fill("bob-e2e");
    await page.locator("[data-scrobbler-accounts]").getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.locator("[data-scrobbler-accounts]").getByText("Saved ✓")).toBeVisible();
    await expect(card(page, "listenbrainz")).toContainText("bob-e2e");
    // Koito was added but nothing saved in it: it goes.
    await expect(card(page, "koito")).toBeHidden();
    // No longer offered.
    await page.locator("[data-scrobbler-add]").click();
    expect(await choices(page, "[data-scrobbler-add-dialog]")).toEqual(["Last.fm", "Maloja", "Koito"]);
    await page.locator("[data-scrobbler-add-dialog]").getByRole("button", { name: "Cancel" }).click();
    // Clearing the field while typing keeps the card.
    await page.locator("#profile-listenbrainz-username").fill("");
    await expect(card(page, "listenbrainz")).toBeVisible();
    await page.locator("#profile-listenbrainz-username").fill("bob-e2e");
    // After a reload too.
    await open(page);
    await expect(card(page, "listenbrainz")).toBeVisible();
    page.once("dialog", (d) => d.accept());
    await card(page, "listenbrainz").getByRole("button", { name: "Remove" }).first().click();
    await expect(card(page, "listenbrainz")).toBeHidden();
    expect((await (await page.request.get("/api/profile")).json()).listenbrainz_username).toBeFalsy();
  });

  test("Remove on a saved card clears its stored token or key on the server", async () => {
    const page = await context.newPage();
    const req = context.request;
    expect((await req.put("/api/profile", { data: { listenbrainz_username: "bob-e2e",
      maloja_url: "http://maloja.invalid:42010", koito_url: "http://koito.invalid:4110" } })).ok()).toBeTruthy();
    expect((await req.put("/api/profile/send-credentials", { data: {
      listenbrainz_token: "e2e-not-a-token", maloja_api_key: "e2e-not-a-key" } })).ok()).toBeTruthy();
    expect((await req.put("/api/profile/koito-key", { data: { api_key: "e2e-not-a-key" } })).ok()).toBeTruthy();
    const stored = async () => {
      const p = await (await req.get("/api/profile")).json();
      return { lb: p.listenbrainz_token_state, maloja: p.maloja_api_key_state, koito: p.koito_api_key_state,
        user: p.listenbrainz_username || null, malojaUrl: p.maloja_url || null, koitoUrl: p.koito_url || null };
    };
    expect(await stored()).toEqual({ lb: "set", maloja: "set", koito: "set",
      user: "bob-e2e", malojaUrl: "http://maloja.invalid:42010", koitoUrl: "http://koito.invalid:4110" });
    await open(page);
    page.on("dialog", (d) => d.accept());
    for (const id of ["listenbrainz", "maloja", "koito"]) {
      await card(page, id).getByRole("button", { name: "Remove" }).first().click();
      // Each Remove waits for the server's answer; a loaded host can take
      // longer than the default 5 s.
      await expect(card(page, id)).toBeHidden({ timeout: 15_000 });
    }
    await expect(page.locator("[data-scrobblers-empty]")).toBeVisible();
    expect(await stored()).toEqual({ lb: "none", maloja: "none", koito: "none", user: null, malojaUrl: null, koitoUrl: null });
  });

  test("Remove on a connected Last.fm card ends its session", async () => {
    const page = await context.newPage();
    const ended = [];
    await page.route("**/api/profile/lastfm-session", async (route) => {
      const response = await route.fetch();
      await route.fulfill({ response, json: { ...(await response.json()), ...UNSET } });
      // Recorded once answered: the poll below must not let the test end
      // (and afterEach close the context) while this handler still waits.
      ended.push(route.request().method());
    });
    await open(page, { lastfm_username: "alice", lastfm_session_state: "set", lastfm_session_name: "alice" });
    page.on("dialog", (d) => d.accept());
    await card(page, "lastfm").getByRole("button", { name: "Remove" }).first().click();
    await expect.poll(() => ended).toEqual(["DELETE"]);
  });

  // Spotify's terms: a member can disconnect at any time, and what Trobar
  // read from the account is then deleted. So the card stays while connected
  // with the admin's switch off, and Disconnect says what goes before it goes.
  const SPOTIFY = { spotify_connected: true, spotify_display_name: "alice", spotify_experimental_enabled: false };

  async function routeSpotifyDisconnect(page, sent) {
    await page.route("**/api/profile/spotify", async (route) => {
      // The real route: it answers whatever the server's Spotify switch says.
      const response = await route.fetch();
      sent.push(`${route.request().method()} ${response.status()}`);
      await route.fulfill({ response, json: { ...(await response.json()), ...UNSET } });
    });
  }

  test("a connected Spotify card stays with the switch off, and Disconnect asks first", async () => {
    const page = await context.newPage();
    const sent = [];
    await routeSpotifyDisconnect(page, sent);
    await open(page, SPOTIFY);
    const spotify = page.locator('[data-streaming-card="spotify"]');
    await expect(spotify).toBeVisible();
    await expect(spotify.locator("[data-spotify-paused]")).toHaveText(
      "Spotify is turned off on this server, so nothing syncs. You can still disconnect.");
    const dialog = page.locator("[data-spotify-disconnect-dialog]");
    await spotify.locator("[data-spotify-disconnect]").click();
    await expect(dialog).toContainText("your Spotify playlists here, their copies on your devices, and their mirrors");
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toBeHidden();
    expect(sent).toEqual([]);
    await spotify.locator("[data-spotify-disconnect]").click();
    await page.locator("[data-spotify-disconnect-confirm]").click();
    await expect(dialog).toBeHidden();
    await expect(spotify).toBeHidden();
    expect(sent).toEqual(["DELETE 200"]);
  });

  test("the paused line shows only with the switch off", async () => {
    const page = await context.newPage();
    await open(page, { ...SPOTIFY, spotify_experimental_enabled: true });
    await expect(page.locator('[data-streaming-card="spotify"]')).toBeVisible();
    await expect(page.locator("[data-spotify-paused]")).toBeHidden();
  });

  for (const scheme of ["light", "dark"]) {
    test(`the Disconnect Spotify dialog passes axe, ${scheme}`, async () => {
      const page = await context.newPage();
      await open(page, SPOTIFY);
      await page.evaluate((m) => document.documentElement.setAttribute("data-theme", m), scheme);
      await page.locator("[data-spotify-disconnect]").click();
      await expect(page.locator("[data-spotify-disconnect-dialog]")).toBeVisible();
      const results = await new AxeBuilder({ page }).include("[data-spotify-disconnect-dialog]")
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(results.violations).toEqual([]);
    });
  }

  for (const scheme of ["light", "dark"]) {
    test(`cards and the Add dialog pass axe, ${scheme}`, async () => {
      const page = await context.newPage();
      await open(page, { tidal_available: true, tidal_connected: true, tidal_display_name: "alice",
        lastfm_username: "alice", listenbrainz_username: "alice", listenbrainz_token_state: "set" });
      await expect(card(page, "listenbrainz")).toBeVisible();
      await page.evaluate((m) => document.documentElement.setAttribute("data-theme", m), scheme);
      let results = await new AxeBuilder({ page }).include("[data-profile-section=\"streaming\"]")
        .include("[data-profile-section=\"scrobblers\"]").withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(results.violations).toEqual([]);
      await page.locator("[data-scrobbler-add]").click();
      results = await new AxeBuilder({ page }).include("[data-scrobbler-add-dialog]").withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(results.violations).toEqual([]);
    });
  }
});
