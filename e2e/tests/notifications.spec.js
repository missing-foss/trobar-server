// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");
const { trackFetches, settled } = require("../support/settle");

// The header's bell: shown only while GET /api/notifications has something,
// with the count; the list opens the page that fixes each one, and × dismisses
// it. The list is answered here, so each kind can be shown on the e2e server.

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];

const note = (key, kind, over = {}) => ({
  key, instance: "1", kind, severity: "warning", since: "2026-12-04 08:00:00",
  target: { tab: "home", sub: null, field: null }, params: {}, ...over,
});

// One of every kind the server sends, as notifications.py words its params.
const EVERY_KIND = {
  mine: [
    note("source:a", "source_failing", { severity: "error", params: { source: "member_listing", provider: "jellyfin", runs: 3 } }),
    note("account:tidal:sharing", "account_reconnect", { params: { service: "tidal", why: "sharing" } }),
    note("invitation:tidal:1", "tidal_invitation", { severity: "info", params: { owner: "alice", title: "Road Trip" } }),
    note("device:4:review", "device_review", { severity: "info", params: { device: "Pixel", count: 4 } }),
    note("history:lastfm", "history_source", { severity: "error", params: { service: "lastfm", state: "refused", whose: "own" } }),
    note("history:koito", "history_source", { severity: "error", params: { service: "koito", state: "gated" },
      target: { tab: "profile", sub: "account", field: "profile-koito-key" } }),
    note("history:maloja", "history_source", { params: { service: "maloja", state: "unreachable" } }),
    note("account:spotify:rejected", "account_reconnect", { severity: "error", params: { service: "spotify", why: "rejected" } }),
    note("spotify:mirrors_stopped", "spotify_mirrors_stopped", { severity: "info", params: { count: 2 },
      target: { tab: "playlists", sub: null, field: null } }),
    note("spotify:links_removed", "spotify_links_removed", { severity: "info", params: { count: 2 },
      target: { tab: "playlists", sub: null, field: null } }),
    note("playlists:shared_by_default", "playlists_shared_by_default", { severity: "info", params: { count: 2 },
      target: { tab: "playlists", sub: null, field: null } }),
  ],
  server: [
    note("source:b", "source_failing", { severity: "error", params: { source: "linked_account", provider: "spotify", runs: 5, account: "bob" } }),
    note("lastfm:server_key", "lastfm_server_key_refused", { severity: "error" }),
    note("connection:library_source", "library_source", { params: { provider: "roon", state: "pending_approval" } }),
    note("connection:lidarr", "target_disconnected", { severity: "error", params: { service: "lidarr" } }),
    note("acoustid:key", "acoustid_key_refused", { severity: "error" }),
    note("acoustid:link", "acoustid_link_ended", { severity: "error" }),
    note("job:9", "job_failed", { severity: "error", params: { job_type: "library_scan", error: "OSError: gone" } }),
    note("job:8:stuck", "job_stuck", { severity: "error", params: { job_type: "fingerprint_backfill" } }),
    note("security:break_glass", "no_break_glass"),
  ],
};

/** Answers the list from `state.list`; records dismissals in `state.dismissed`. */
async function fakeNotifications(page, state) {
  await page.route("**/api/notifications**", async (route) => {
    const req = route.request();
    if (new URL(req.url()).pathname === "/api/notifications/dismiss") {
      state.dismissed.push(req.postDataJSON());
      if (state.failDismiss) return route.fulfill({ status: 500, json: { error: "down" } });
      return route.fulfill({ json: { ok: true } });
    }
    state.gets += 1;
    return route.fulfill({ json: state.list });
  });
}

const newState = (list) => ({ list, dismissed: [], gets: 0, failDismiss: false });
const bell = (page) => page.locator("[data-notif-bell]");
const list = (page) => page.locator("[data-notif-list]");
const rows = (page) => page.locator("[data-notif-key]");

async function open(page, hash = "/#/home") {
  await trackFetches(page);
  await page.goto(hash);
  await settled(page);
}

test("nothing to say: no bell", async ({ page }) => {
  await fakeNotifications(page, newState({ mine: [], server: [] }));
  await open(page);
  await expect(page.locator("[data-notif]")).toBeHidden();
});

test("a member's list: the count, one group with no heading", async ({ page }) => {
  await fakeNotifications(page, newState({ mine: EVERY_KIND.mine.slice(1, 4), server: [] }));
  await open(page);
  await expect(page.locator("[data-notif-count]")).toHaveText("3");
  await expect(page.locator("[data-notif-count]")).not.toHaveClass(/bg-red-600/);
  await expect(bell(page)).toHaveAttribute("aria-label", "3 notifications");
  await bell(page).click();
  await expect(list(page)).toBeVisible();
  await expect(rows(page)).toHaveCount(3);
  await expect(list(page).getByText("For you")).toBeHidden();
  await expect(list(page).getByText("alice shares a Tidal playlist with you")).toBeVisible();
  await expect(list(page).getByText("4 entries on Pixel wait for review")).toBeVisible();
});

test("an admin's list: two groups, and the count is red with an error", async ({ page }) => {
  await fakeNotifications(page, newState(EVERY_KIND));
  await open(page);
  await expect(page.locator("[data-notif-count]")).toHaveClass(/bg-red-600/);
  await bell(page).click();
  await expect(page.locator('[data-notif-group="mine"]').getByText("For you")).toBeVisible();
  await expect(page.locator('[data-notif-group="server"]').getByText("For everyone on this server")).toBeVisible();
  await expect(page.locator('[data-notif-group="server"] [data-notif-key="job:9"]')).toContainText("library_scan: OSError: gone");
});

test("every kind has its own words", async ({ page }) => {
  await fakeNotifications(page, newState(EVERY_KIND));
  await open(page);
  await bell(page).click();
  const all = [...EVERY_KIND.mine, ...EVERY_KIND.server];
  await expect(rows(page)).toHaveCount(all.length);
  for (const n of all) {
    const text = (await page.locator(`[data-notif-key="${n.key}"] [data-notif-open]`).innerText()).trim();
    expect(text, n.key).not.toBe(n.kind);
    expect(text, n.key).not.toContain("{");
    expect(text, n.key).not.toContain("undefined");
  }
});

test("a refused link names its service and says to connect it again", async ({ page }) => {
  const refused = EVERY_KIND.mine.find((n) => n.key === "account:spotify:rejected");
  await fakeNotifications(page, newState({ mine: [refused], server: [] }));
  await open(page);
  await bell(page).click();
  const row = page.locator('[data-notif-key="account:spotify:rejected"]');
  await expect(row).toContainText("Spotify");
  await expect(row).toContainText("Connect it again on your Profile.");
});

test.describe("AcoustID's notices open Connect, or the pasted key behind its fold", () => {
  const connect = { tab: "admin", sub: "config", field: "cfg-acoustid-connect" };
  const cases = [
    [note("acoustid:key", "acoustid_key_refused", { severity: "error", target: connect, params: { which: "user", code: 21 } }),
      "AcoustID asks you to connect",
      "Since 1 January AcoustID answers only lookups that carry a connected account's key. Tracks stay unchecked until you connect.",
      "#cfg-acoustid-connect"],
    [note("acoustid:link", "acoustid_link_ended", { severity: "error", target: connect }),
      "AcoustID connection ended",
      "It was disconnected at acoustid.org, or the key went unused for a year. Connect again to keep AcoustID lookups going.",
      "#cfg-acoustid-connect"],
    [note("acoustid:key", "acoustid_key_refused", { severity: "error", params: { which: "user", code: 6 },
      target: { tab: "admin", sub: "config", field: "cfg-acoustid-user-key" } }),
      "AcoustID refuses the user key", "Tracks stay unchecked until the key is fixed.", "#cfg-acoustid-user-key"],
  ];
  // One page load per test: three in one ran past the time limit on a busy host.
  for (const [n, title, detail, field] of cases) {
    test(title, async ({ page }) => {
      await fakeNotifications(page, newState({ mine: [], server: [n] }));
      await open(page);
      await page.evaluate(() => window.Alpine.$data(document.querySelector("[x-data]")).setAllSections("config", false));
      await bell(page).click();
      const row = page.locator(`[data-notif-key="${n.key}"]`);
      await expect(row).toContainText(title);
      await expect(row).toContainText(detail);
      await row.locator("[data-notif-open]").click();
      // The pasted key sits behind "Paste a key instead…": opening the notice opens it.
      await expect(page.locator(field)).toBeFocused();
    });
  }
});

test("opening one goes to its field, its section opened", async ({ page }) => {
  await fakeNotifications(page, newState({ mine: [EVERY_KIND.mine[5]], server: [] }));
  // A Koito notification comes only with a Koito set up, so its card shows.
  await page.route("**/api/profile", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), koito_url: "http://koito.invalid:4110" } });
  });
  await open(page);
  // Closed, so opening the notification has to open it.
  await page.evaluate(() => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.sections = { ...d.sections, profile: { signin: false, streaming: false, scrobblers: false, plays: false } };
  });
  await bell(page).click();
  await page.locator('[data-notif-key="history:koito"] [data-notif-open]').click();
  await expect(list(page)).toBeHidden();
  await expect(page.locator("#profile-section-scrobblers")).toBeVisible();
  await expect(page.locator("#profile-koito-key")).toBeFocused();
});

test("dismissing hides it and tells the server; the last one hides the bell", async ({ page }) => {
  const state = newState({ mine: EVERY_KIND.mine.slice(2, 4), server: [] });
  await fakeNotifications(page, state);
  await open(page);
  await bell(page).click();
  await page.locator('[data-notif-key="invitation:tidal:1"] [data-notif-dismiss]').click();
  await expect(rows(page)).toHaveCount(1);
  await expect.poll(() => state.dismissed).toEqual([{ key: "invitation:tidal:1", instance: "1" }]);
  await page.locator('[data-notif-key="device:4:review"] [data-notif-dismiss]').click();
  await expect(page.locator("[data-notif]")).toBeHidden();
});

test("a dismissal the server refuses shows it again", async ({ page }) => {
  const state = newState({ mine: [EVERY_KIND.mine[2]], server: [] });
  state.failDismiss = true;
  await fakeNotifications(page, state);
  await open(page);
  await bell(page).click();
  await page.locator('[data-notif-key="invitation:tidal:1"] [data-notif-dismiss]').click();
  await expect.poll(() => state.dismissed.length).toBe(1);
  await expect(page.locator("[data-notif-count]")).toHaveText("1");
});

test("the list is read again every minute and on coming back to the tab", async ({ page }) => {
  await page.clock.install();
  const state = newState({ mine: [], server: [] });
  await fakeNotifications(page, state);
  await open(page);
  await expect(page.locator("[data-notif]")).toBeHidden();
  state.list = { mine: [EVERY_KIND.mine[2]], server: [] };
  await page.clock.runFor(61_000);
  await expect(page.locator("[data-notif-count]")).toHaveText("1");
  state.list = { mine: EVERY_KIND.mine.slice(2, 4), server: [] };
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(page.locator("[data-notif-count]")).toHaveText("2");
});

test("at 390 wide the list fits the screen", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await fakeNotifications(page, newState(EVERY_KIND));
  await open(page);
  await bell(page).click();
  const box = await list(page).boundingBox();
  expect(box).toBeTruthy();
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(390);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test("the open list has no WCAG A/AA violations", async ({ page }) => {
  await fakeNotifications(page, newState(EVERY_KIND));
  await open(page);
  await bell(page).click();
  const results = await new AxeBuilder({ page }).include("[data-notif]").withTags(WCAG).analyze();
  expect(results.violations.map((r) => `${r.id} x${r.nodes.length}`)).toEqual([]);
});
