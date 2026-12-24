// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { trackFetches, settled } = require("../support/settle");

// A refresh, a bookmark or a link opens the page its URL names, at once: the
// URL used to be read only after eight loads had all answered, and until then
// the page showed Home.

const PAGES = ["home", "library", "playlists", "lastfm", "selections", "devices", "profile", "admin", "status", "about"];

const PLAYLISTS = [
  { id: 71, title: "Garden mix", source_provider: "trobar", is_own: 1, track_count: 1, matched_count: 1 },
];

/** The app section shown for a tab. */
const section = (page, tab) => page.locator(`section[x-show^="tab==='${tab}'"]`);

const currentTab = (page) =>
  page.evaluate(() => window.Alpine.$data(document.querySelector("[x-data]")).tab);

/** Counts the toasts the page raises, from its first script on. */
async function countToasts(page) {
  await page.addInitScript(() => {
    // @ts-ignore -- read below
    window.__toasts = [];
    // @ts-ignore
    window.addEventListener("trobar-toast", (e) => window.__toasts.push(e.detail));
  });
}

async function stubPlaylists(page) {
  await page.route("**/api/provider/playlists", (r) => r.request().method() === "GET" ? r.fulfill({ json: PLAYLISTS }) : r.fallback());
  await page.route("**/api/provider/playlists/71/tracks", (r) => r.fulfill({ json: { tracks: [
    { entry_id: 1, track_id: 11, artist: "Cassia Wren", title: "Hedgerow", album: "Hedgerow", duration: 245 },
  ] } }));
  await page.route("**/api/provider/playlists/71/devices", (r) => r.fulfill({ json: [] }));
}

for (const tab of PAGES) {
  test(`a refresh on ${tab} stays there`, async ({ page }) => {
    await trackFetches(page);
    await page.goto("/#/home");
    await settled(page);
    await page.evaluate((id) => window.Alpine.$data(document.querySelector("[x-data]")).goToTab(id), tab);
    await expect(page).toHaveURL(new RegExp(`#/${tab}$`));
    // One load that never answers: the page may not wait for it.
    await page.route("**/api/provider/status", () => {});
    await page.reload();
    await expect(section(page, tab)).toBeVisible();
    await expect(page).toHaveURL(new RegExp(`#/${tab}$`));
    if (tab !== "home") await expect(section(page, "home")).toBeHidden();
  });
}

test("the page shows before a slow load answers, and nothing claims to be empty meanwhile", async ({ page }) => {
  /** @type {(() => void)[]} */
  const held = [];
  await page.route("**/api/devices", (r) => { held.push(() => r.fulfill({ json: [] })); });
  await page.goto("/#/devices");
  await expect(section(page, "devices")).toBeVisible();
  await expect(section(page, "home")).toBeHidden();
  await expect(page.locator('[data-loading="devices"]')).toBeVisible();
  await expect(page.locator('[data-empty="devices"]')).toBeHidden();
  await expect.poll(() => held.length).toBeGreaterThan(0);
  held.forEach((answer) => answer());
  await expect(page.locator('[data-empty="devices"]')).toBeVisible();
  await expect(page.locator('[data-loading="devices"]')).toBeHidden();
});

test("Profile waits for the profile, rather than showing an empty form", async ({ page }) => {
  /** @type {(() => void)[]} */
  const held = [];
  await page.route("**/api/profile", (r) => { held.push(() => r.continue()); });
  await page.goto("/#/profile");
  await expect(page.locator('[data-loading="profile"]')).toBeVisible();
  await expect(section(page, "profile")).toBeHidden();
  await expect.poll(() => held.length).toBeGreaterThan(0);
  held.forEach((go) => go());
  await expect(section(page, "profile")).toBeVisible();
  await expect(page.locator('[data-loading="profile"]')).toBeHidden();
});

test("an open playlist is in the URL: a refresh reopens it, Back and Forward move between it and the list", async ({ page }) => {
  await trackFetches(page);
  await stubPlaylists(page);
  await page.goto("/#/playlists");
  await settled(page);
  const pg = page.locator("[data-playlist-page]");
  const list = page.locator("[data-playlists-list-view]");
  await page.getByRole("button", { name: "Open Garden mix" }).click();
  await expect(page).toHaveURL(/#\/playlists\/71$/);
  await page.reload();
  await settled(page);
  await expect(page).toHaveURL(/#\/playlists\/71$/);
  await expect(pg.getByRole("heading", { name: "Garden mix" })).toBeVisible();
  await expect(pg.locator("[data-playlist-page-track]")).toHaveText([/Hedgerow/]);
  await expect(list).toBeHidden();
  await page.goBack();
  await expect(list).toBeVisible();
  await expect(pg).toBeHidden();
  await page.goForward();
  await expect(pg).toBeVisible();
  await pg.locator("[data-playlist-page-back]").click();
  await expect(page).toHaveURL(/#\/playlists$/);
  await expect(list).toBeVisible();
});

test("a link to a playlist that is gone opens the list, with no error", async ({ page }) => {
  await trackFetches(page);
  await countToasts(page);
  await stubPlaylists(page);
  // Not stubbed: the server's own answer for a playlist that doesn't exist.
  const answers = Promise.all(["tracks", "devices"].map((what) =>
    page.waitForResponse((r) => r.url().endsWith(`/api/provider/playlists/987654/${what}`))));
  await page.goto("/#/playlists/987654");
  expect((await answers).map((r) => r.status())).toEqual([404, 404]);
  await settled(page);
  await expect(page.locator("[data-playlists-list-view]")).toBeVisible();
  await expect(page.locator("[data-playlist-page]")).toBeHidden();
  // @ts-ignore
  expect(await page.evaluate(() => window.__toasts)).toEqual([]);
});

test("Status and About, opened directly, load what they show", async ({ page }) => {
  const health = page.waitForRequest("**/api/admin/health");
  await page.goto("/#/status");
  await health;
  await page.goto("/#/home");
  await page.goto("/#/about");
  await page.reload();
  await expect(section(page, "about").locator("span.font-mono").first()).toHaveText(/^\d+\.\d+/);
});

test("Synchro's By item view is still there after a refresh", async ({ page }) => {
  await page.goto("/#/selections");
  await page.locator('[data-sync-view="item"]').click();
  await page.reload();
  await expect(page.locator("[data-sync-by-item]")).toBeVisible();
  await expect(page.locator("[data-sync-by-device]")).toBeHidden();
});

test("a URL cut short in an escape opens Home", async ({ page }) => {
  await page.goto("/#/library/%E0%A4");
  await expect(section(page, "home")).toBeVisible();
  expect(await currentTab(page)).toBe("home");
});
