// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");

// Administration > Configuration shows only the playlist sources and mirror
// targets that are set up. The rest are one "Add…" away, in a dialog that
// says what each gives and needs. The e2e server starts with none set up; a
// set-up one is a mocked config answer.

async function gotoConfig(page, overrides = {}) {
  await page.route("**/api/admin/config", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), ...overrides } });
  });
  await page.goto("/#/admin");
  await page.waitForFunction(() => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(async () => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("admin");
    d.setSubTab("admin", "config");
    await d.loadAdminConfig();
  });
}

async function openSection(page, id) {
  const header = page.locator(`[data-config-section="${id}"] h2 button`);
  if ((await header.getAttribute("aria-expanded")) !== "true") await header.click();
  await expect(page.locator(`#cfg-section-${id}`)).toBeVisible();
}

const SOURCES = ["local", "music_assistant", "tidal", "spotify"];
const MIRRORS = ["folder", "subsonic", "jellyfin", "emby", "plex"];

test.describe("playlist sources", () => {
  test("none set up: one line and Add; adding one shows its card", async ({ page }) => {
    await gotoConfig(page);
    await openSection(page, "sources");
    await expect(page.locator("[data-sources-empty]")).toBeVisible();
    for (const id of SOURCES) await expect(page.locator(`[data-source-card="${id}"]`)).toBeHidden();

    await page.locator("[data-source-add]").click();
    const dialog = page.locator("[data-source-add-dialog]");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("button")).toHaveCount(SOURCES.length + 1); // + Cancel
    await dialog.getByRole("button", { name: /^Tidal/ }).click();
    await expect(dialog).toBeHidden();
    await expect(page.locator('[data-source-card="tidal"]')).toBeVisible();
    await expect(page.locator("[data-sources-empty]")).toBeHidden();
  });

  test("a set-up source shows, and the dialog no longer offers it", async ({ page }) => {
    await gotoConfig(page, { music_assistant_url: "http://192.168.1.10:8095" });
    await openSection(page, "sources");
    await expect(page.locator('[data-source-card="music_assistant"]')).toBeVisible();
    for (const id of SOURCES.filter((s) => s !== "music_assistant")) {
      await expect(page.locator(`[data-source-card="${id}"]`)).toBeHidden();
    }
    await page.locator("[data-source-add]").click();
    const dialog = page.locator("[data-source-add-dialog]");
    await expect(dialog.getByRole("button", { name: /^Music Assistant/ })).toHaveCount(0);
    await expect(dialog.getByRole("button")).toHaveCount(SOURCES.length); // 3 + Cancel
  });

  test("the Tidal card's note no longer points above", async ({ page }) => {
    await gotoConfig(page, { tidal_client_id: "invented-client" });
    await openSection(page, "sources");
    const card = page.locator('[data-source-card="tidal"]');
    await expect(card).toContainText("Unlike the library source, this doesn't connect a shared library");
    await expect(card).not.toContainText("above");
  });
});

test.describe("mirror targets", () => {
  test("none set up: one line and Add; adding one shows its fields", async ({ page }) => {
    await gotoConfig(page);
    await openSection(page, "playlists");
    await expect(page.locator("[data-mirror-targets-empty]")).toBeVisible();
    for (const id of MIRRORS) await expect(page.locator(`[data-mirror-target="${id}"]`)).toBeHidden();

    await page.locator("[data-mirror-add]").click();
    const dialog = page.locator("[data-mirror-add-dialog]");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("button")).toHaveCount(MIRRORS.length + 1); // + Cancel
    await dialog.getByRole("button", { name: /^Plex/ }).click();
    await expect(dialog).toBeHidden();
    await expect(page.locator('[data-mirror-target="plex"]')).toBeVisible();
    await expect(page.locator("#cfg-mirror-plex-url")).toBeVisible();
    await expect(page.locator("[data-mirror-targets-empty]")).toBeHidden();
  });

  test("a set-up target shows alone, and the dialog no longer offers it", async ({ page }) => {
    await gotoConfig(page, { mirror_jellyfin_url: "http://192.168.1.10:8096" });
    await openSection(page, "playlists");
    await expect(page.locator('[data-mirror-target="jellyfin"]')).toBeVisible();
    for (const id of MIRRORS.filter((m) => m !== "jellyfin")) {
      await expect(page.locator(`[data-mirror-target="${id}"]`)).toBeHidden();
    }
    await expect(page.locator('[data-mirror-target="jellyfin"]')).not.toContainText("above");
    await page.locator("[data-mirror-add]").click();
    const dialog = page.locator("[data-mirror-add-dialog]");
    await expect(dialog.getByRole("button", { name: /^Jellyfin/ })).toHaveCount(0);
    await expect(dialog.getByRole("button")).toHaveCount(MIRRORS.length); // 4 + Cancel
  });

  test("with every target set up, there is nothing left to add", async ({ page }) => {
    await gotoConfig(page, {
      mirror_folder: "/mirrors", mirror_subsonic_url: "http://192.168.1.10:4533",
      mirror_jellyfin_url: "http://192.168.1.10:8096", mirror_emby_url: "http://192.168.1.11:8096",
      mirror_plex_url: "http://192.168.1.10:32400",
    });
    await openSection(page, "playlists");
    for (const id of MIRRORS) await expect(page.locator(`[data-mirror-target="${id}"]`)).toBeVisible();
    await expect(page.locator("[data-mirror-add]")).toBeHidden();
  });
});
