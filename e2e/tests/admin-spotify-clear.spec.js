// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");

// Emptying the app's Spotify credentials disconnects every member and deletes
// their Spotify playlists, so Administration must never do it by accident:
// Save waits for the config to load (a failed load leaves the page's blank
// defaults), and an emptied credential is confirmed in a dialog first. The
// server's refusal (409) is answered here: the e2e server has no member
// linked to Spotify, so it would just save.

async function gotoConfig(page) {
  await page.goto("/#/admin");
  await page.waitForFunction(
    () => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(async () => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("admin");
    d.setSubTab("admin", "config");
    await d.loadAdminConfig();
  });
}

const saveButton = (page) => page.locator('button[form="admin-config-form"]');

function recordPuts(page, answer) {
  const bodies = [];
  page.route("**/api/admin/config", async (route) => {
    if (route.request().method() !== "PUT") return route.fallback();
    bodies.push(route.request().postDataJSON());
    return answer(route, bodies.length);
  });
  return bodies;
}

// As the server does with a member linked: refused until confirmed.
const confirmFirst = (route) => route.request().postDataJSON().spotify_disconnect_everyone === true
  ? route.fulfill({ json: route.request().postDataJSON() })
  : route.fulfill({ status: 409, json: { error: "confirm", code: "spotify_disconnect_confirm" } });

test("after a failed load, Save sends nothing", async ({ page }) => {
  await page.route("**/api/admin/config", (route) => route.request().method() === "GET"
    ? route.fulfill({ status: 500, json: { error: "down" } }) : route.fallback());
  const puts = recordPuts(page, (route) => route.fulfill({ json: {} }));
  await gotoConfig(page);
  await expect(saveButton(page)).toBeDisabled();
  // Enter in a field submits the form whatever the button says.
  await page.locator("#admin-config-form").evaluate((form) => form.requestSubmit());
  await page.waitForTimeout(500);
  expect(puts).toEqual([]);
});

test("an emptied Spotify credential is confirmed first, and Cancel saves nothing", async ({ page }) => {
  const puts = recordPuts(page, confirmFirst);
  await gotoConfig(page);
  await expect(saveButton(page)).toBeEnabled();
  const dialog = page.locator("[data-spotify-clear-dialog]");

  await saveButton(page).click();
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText("Disconnect every member from Spotify?");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  expect(puts).toHaveLength(1);
  expect(puts[0]).not.toHaveProperty("spotify_disconnect_everyone");

  await saveButton(page).click();
  await expect(dialog).toBeVisible();
  await page.locator("[data-spotify-clear-confirm]").click();
  await expect(dialog).toBeHidden();
  await expect(page.locator('[x-show="adminConfigSaved"]')).toBeVisible();
  expect(puts).toHaveLength(3);
  expect(puts[2].spotify_disconnect_everyone).toBe(true);
});

for (const scheme of ["light", "dark"]) {
  test(`the dialog passes axe, ${scheme}`, async ({ page }) => {
    recordPuts(page, confirmFirst);
    await gotoConfig(page);
    await page.evaluate((m) => document.documentElement.setAttribute("data-theme", m), scheme);
    await saveButton(page).click();
    await expect(page.locator("[data-spotify-clear-dialog]")).toBeVisible();
    const results = await new AxeBuilder({ page }).include("[data-spotify-clear-dialog]")
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
    expect(results.violations).toEqual([]);
  });
}
