// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");

// Saving both Spotify credentials gives the install a Spotify app, and its
// Spotify playlist links are then removed with their playlists, at once and
// for good. The Spotify card says how many under the credentials while there
// are any, and Save asks first with the server's numbers. The e2e server has
// no Spotify link, so the config's numbers and the server's refusal (409) are
// answered here.

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];

async function gotoSpotifyCard(page, toRemove) {
  await page.route("**/api/admin/config", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    const resp = await route.fetch();
    const json = await resp.json();
    return route.fulfill({ response: resp, json: { ...json, spotify_links_to_remove: toRemove } });
  });
  await page.goto("/#/admin");
  await page.waitForFunction(
    () => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(async () => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("admin");
    d.setSubTab("admin", "config");
    await d.loadAdminConfig();
    d.setAllSections("config", false);
    d.toggleSection("config", "sources");
    // The card an admin opens with Add source, before anything is saved.
    d.sourceAdding = "spotify";
  });
  await expect(page.locator('[data-source-card="spotify"]')).toBeVisible();
}

function recordPuts(page) {
  const bodies = [];
  page.route("**/api/admin/config", async (route) => {
    if (route.request().method() !== "PUT") return route.fallback();
    const body = route.request().postDataJSON();
    bodies.push(body);
    return body.spotify_remove_links === true
      ? route.fulfill({ json: { ...body, spotify_links_to_remove: { links: 0, playlists: 0 } } })
      : route.fulfill({ status: 409, json: { error: "confirm", code: "spotify_links_confirm", links: 3, playlists: 2 } });
  });
  return bodies;
}

const saveButton = (page) => page.locator('button[form="admin-config-form"]');
const warning = (page) => page.locator("[data-spotify-links-warning]");

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("with no Spotify link the card shows no warning", async ({ page }) => {
  await gotoSpotifyCard(page, { links: 0, playlists: 0 });
  await expect(warning(page)).toBeHidden();
});

test("the card says how many links and playlists saving removes", async ({ page }) => {
  await gotoSpotifyCard(page, { links: 2, playlists: 1 });
  await expect(warning(page)).toBeVisible();
  await expect(warning(page)).toContainText("Saving both credentials removes 2 Spotify playlist links that members added.");
  await expect(warning(page)).toContainText("1 playlist made from Spotify links goes too");
  await expect(warning(page)).toContainText("This can't be undone.");
});

test("a link that made no playlist yet is counted without a playlist line", async ({ page }) => {
  await gotoSpotifyCard(page, { links: 1, playlists: 0 });
  await expect(warning(page)).toContainText("removes 1 Spotify playlist link that members added.");
  await expect(warning(page)).not.toContainText("made from Spotify links");
});

test("Save asks first with the server's numbers; Cancel saves nothing, confirm saves", async ({ page }) => {
  await gotoSpotifyCard(page, { links: 2, playlists: 1 });
  const puts = recordPuts(page);
  const dialog = page.locator("[data-spotify-links-dialog]");

  await saveButton(page).click();
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText("Remove every Spotify playlist link?");
  // The numbers the refusal carried, not the ones the page loaded with.
  await expect(dialog).toContainText("removes 3 Spotify playlist links");
  await expect(dialog).toContainText("2 playlists made from Spotify links go too");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  expect(puts).toHaveLength(1);
  expect(puts[0]).not.toHaveProperty("spotify_remove_links");

  await saveButton(page).click();
  await expect(dialog).toBeVisible();
  await page.locator("[data-spotify-links-confirm]").click();
  await expect(dialog).toBeHidden();
  await expect(page.locator('[x-show="adminConfigSaved"]')).toBeVisible();
  expect(puts).toHaveLength(3);
  expect(puts[2].spotify_remove_links).toBe(true);
  expect(puts[2]).not.toHaveProperty("spotify_disconnect_everyone");
  // Saved: the links are going, so the card stops warning.
  await expect(warning(page)).toBeHidden();
});

for (const scheme of ["light", "dark"]) {
  test(`the warning passes axe, ${scheme}`, async ({ page }) => {
    await gotoSpotifyCard(page, { links: 2, playlists: 1 });
    await page.evaluate((m) => document.documentElement.setAttribute("data-theme", m), scheme);
    await expect(warning(page)).toBeVisible();
    const results = await new AxeBuilder({ page }).include("[data-spotify-links-warning]").withTags(WCAG).analyze();
    expect(results.violations).toEqual([]);
  });

  test(`the dialog passes axe, ${scheme}`, async ({ page }) => {
    await gotoSpotifyCard(page, { links: 2, playlists: 1 });
    recordPuts(page);
    await page.evaluate((m) => document.documentElement.setAttribute("data-theme", m), scheme);
    await saveButton(page).click();
    await expect(page.locator("[data-spotify-links-dialog]")).toBeVisible();
    const results = await new AxeBuilder({ page }).include("[data-spotify-links-dialog]").withTags(WCAG).analyze();
    expect(results.violations).toEqual([]);
  });
}
