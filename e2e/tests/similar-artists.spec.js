// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { trackFetches, settled } = require("../support/settle");

// Similar artists on an artist page, as the page words each answer of
// /api/library/similar-artists (what the server puts in it is tested in
// test_similar_artists), and the admin box's two switches.

async function openArtist(page, answer, { member = false } = {}) {
  if (member) {
    await page.route("**/api/profile", async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      const res = await route.fetch();
      route.fulfill({ response: res, json: { ...(await res.json()), is_admin: false } });
    });
  }
  await page.route("**/api/library/similar-artists*", (route) => route.fulfill({ json: answer }));
  await page.route("**/api/library/albums?*", (route) => route.fulfill({ json: [] }));
  await trackFetches(page);
  await page.goto("/#/library");
  await settled(page);
  await page.evaluate(() => window.Alpine.$data(document.querySelector("[x-data]")).selectArtist("Alice Band"));
}

const lines = ["[data-similar-lb-off]", "[data-similar-no-mbid]", "[data-similar-mb-unknown]"];

async function onlyLine(page, shown) {
  for (const sel of lines) {
    if (sel === shown) await expect(page.locator(sel)).toBeVisible();
    else await expect(page.locator(sel)).toBeHidden();
  }
}

test("a list from ListenBrainz says so", async ({ page }) => {
  await openArtist(page, { artists: ["Bob Trio", "Carol"], source: "listenbrainz", reason: "" });
  await expect(page.locator('[data-similar-source="listenbrainz"]')).toBeVisible();
  await expect(page.locator('[data-similar-source="lastfm"]')).toBeHidden();
  await expect(page.getByRole("button", { name: "Bob Trio" })).toBeVisible();
  await onlyLine(page, null);
});

test("a list from Last.fm says so", async ({ page }) => {
  await openArtist(page, { artists: ["Bob Trio"], source: "lastfm", reason: "" });
  await expect(page.locator('[data-similar-source="lastfm"]')).toBeVisible();
  await expect(page.locator('[data-similar-source="listenbrainz"]')).toBeHidden();
});

test("ListenBrainz off and nothing from Last.fm: said, with where an admin turns it on", async ({ page }) => {
  await openArtist(page, { artists: [], source: "", reason: "lb_off" });
  await onlyLine(page, "[data-similar-lb-off]");
  await expect(page.locator("[data-similar-lb-off]")).toContainText("ListenBrainz isn't asked on this server");
  await expect(page.locator("[data-similar-lb-off-admin]")).toBeVisible();
  await expect(page.locator("[data-similar-lb-off-admin]")).toContainText("Administration, Listening, Similar artists");
});

test("a member gets the line without the admin's pointer", async ({ page }) => {
  await openArtist(page, { artists: [], source: "", reason: "lb_off" }, { member: true });
  await expect(page.locator("[data-similar-lb-off]")).toBeVisible();
  // Hidden, not removed: toContainText would still find its text.
  await expect(page.locator("[data-similar-lb-off-admin]")).toBeHidden();
});

test("no MusicBrainz id, and MusicBrainz knows no such artist, each say so", async ({ page }) => {
  await openArtist(page, { artists: [], source: "", reason: "no_mbid" });
  await onlyLine(page, "[data-similar-no-mbid]");
  await page.unrouteAll({ behavior: "ignoreErrors" });
  await openArtist(page, { artists: [], source: "", reason: "mb_unknown" });
  await onlyLine(page, "[data-similar-mb-unknown]");
});

test("the MusicBrainz switch can be changed only while ListenBrainz is on", async ({ page }) => {
  await trackFetches(page);
  await page.goto("/");
  await settled(page);
  await page.evaluate(async () => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("admin");
    d.setSubTab("admin", "config");
    if (!d.sectionOpen("config", "listening")) d.toggleSection("config", "listening");
  });
  const lb = page.locator("[data-listenbrainz-similar-artists]");
  const mb = page.locator("[data-musicbrainz-artist-lookup]");
  await expect(lb).not.toBeChecked(); // off by default
  await expect(mb).toBeDisabled();
  await lb.check();
  await expect(mb).toBeEnabled();
});
