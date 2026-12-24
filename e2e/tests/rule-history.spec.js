// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { openProfileSections } = require("../support/profile");
const AxeBuilder = require("../support/axe");

// The rule dialog's "My listening history" side. The e2e server has no
// history service, so the profile's accounts and the count are mocked
// answers whose requests are checked; saving and reopening go through
// mocked routes too, since the real server would ask the services.

const COUNT = "**/api/provider/playlists/rule/count";
const dialog = (page) => page.locator("[data-rule-dialog]");
const count = (page) => page.locator("[data-rule-count]");

async function withAccounts(page, accounts) {
  await page.route("**/api/profile", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const real = await (await route.fetch()).json();
    route.fulfill({ json: { ...real, lastfm_username: "", maloja_url: "", listenbrainz_username: "", ...accounts } });
  });
}

async function openHistory(page) {
  await page.goto("/");
  await page.getByRole("button", { name: "Playlists", exact: true }).first().click();
  await page.locator("[data-new-rule-playlist]").click();
  await dialog(page).locator('[data-rule-kind="history"]').click();
}

test("most played sends the family, the window and the limit", async ({ page }) => {
  const sent = [];
  await page.route(COUNT, (route) => {
    sent.push(route.request().postDataJSON().rule);
    route.fulfill({ json: { matches: 214, tracks: 50 } });
  });
  await withAccounts(page, { maloja_url: "http://maloja.invalid", listenbrainz_username: "alice" });
  await openHistory(page);
  await expect(dialog(page).locator("[data-rule-sources]")).toHaveText(
    "From your Maloja and ListenBrainz accounts on your Profile. A track scrobbled to more than one counts once, "
    + "with the higher count. Tracks not in the library are left out.");
  await dialog(page).locator("[data-rule-limit]").fill("50");
  await expect(count(page)).toContainText("Would hold 50 tracks");
  await expect(count(page)).toContainText("214 played tracks are in the library; the limit keeps the most played.");
  // The mock answers every count the same, so the text above can come from a
  // request sent before the limit was typed: wait for the request itself.
  await expect.poll(() => sent.at(-1)).toEqual({ history: { family: "most_played", days: 90 }, limit: 50 });

  await dialog(page).locator('[data-rule-family="forgotten"]').check();
  await dialog(page).getByRole("combobox", { name: "Period" }).nth(1).selectOption("180");
  await expect.poll(() => sent.at(-1)).toEqual({ history: { family: "forgotten", days: 180 }, limit: 50 });
  await expect(dialog(page).locator("[data-rule-sources]")).toHaveText(
    "From your Maloja and ListenBrainz accounts on your Profile. A track scrobbled to more than one counts once, "
    + "with the higher count. Tracks not in the library are left out.");
});

test("ListenBrainz alone gives forgotten favourites, and its source line names it", async ({ page }) => {
  const sent = [];
  await page.route(COUNT, (route) => {
    sent.push(route.request().postDataJSON().rule);
    route.fulfill({ json: { matches: 3, tracks: 3 } });
  });
  await withAccounts(page, { listenbrainz_username: "alice" });
  await openHistory(page);
  await expect(dialog(page).locator('[data-rule-family="forgotten"]')).toBeEnabled();
  await dialog(page).locator('[data-rule-family="forgotten"]').check();
  await expect(dialog(page).locator("[data-rule-sources]")).toHaveText(
    "From your ListenBrainz account on your Profile. Tracks not in the library are left out.");
  await expect.poll(() => sent.at(-1)).toEqual({ history: { family: "forgotten", days: 365 } });
});

test("Last.fm and ListenBrainz both count for forgotten favourites", async ({ page }) => {
  const sent = [];
  await page.route(COUNT, (route) => {
    sent.push(route.request().postDataJSON().rule);
    route.fulfill({ json: { matches: 9, tracks: 9 } });
  });
  await withAccounts(page, { lastfm_username: "alice-fm", listenbrainz_username: "alice" });
  await openHistory(page);
  await dialog(page).locator('[data-rule-family="forgotten"]').check();
  await expect(dialog(page).locator("[data-rule-sources]")).toHaveText(
    "From your Last.fm and ListenBrainz accounts on your Profile. A track scrobbled to more than one counts once, " +
    "with the higher count. Tracks not in the library are left out.");
  await expect.poll(() => sent.at(-1)).toEqual({ history: { family: "forgotten", days: 365 } });
});

test("Last.fm with more plays than Trobar reads says so, and saving waits", async ({ page }) => {
  await page.route(COUNT, (route) => route.fulfill({
    status: 503, json: { error: "Last.fm has too much to count", code: "history_too_much" } }));
  await withAccounts(page, { lastfm_username: "alice-fm" });
  await openHistory(page);
  await dialog(page).locator('[data-rule-family="forgotten"]').check();
  await dialog(page).locator("[data-rule-name]").fill("Mine");
  await expect(count(page)).toContainText("Last.fm has more plays in this period than Trobar can count.");
  await expect(count(page)).toContainText("Pick a shorter period. A saved playlist keeps its tracks meanwhile.");
  await expect(page.locator("[data-rule-save]")).toBeDisabled();
});

test("Koito gives forgotten favourites beside ListenBrainz, and the source line names both", async ({ page }) => {
  const sent = [];
  await page.route(COUNT, (route) => {
    sent.push(route.request().postDataJSON().rule);
    route.fulfill({ json: { matches: 4, tracks: 4 } });
  });
  await withAccounts(page, { koito_url: "http://koito.invalid", listenbrainz_username: "alice" });
  await openHistory(page);
  await expect(dialog(page).locator("[data-rule-sources]")).toContainText("From your Koito and ListenBrainz accounts");
  await dialog(page).locator('[data-rule-family="forgotten"]').check();
  await expect(dialog(page).locator("[data-rule-sources]")).toHaveText(
    "From your Koito and ListenBrainz accounts on your Profile. A track scrobbled to more than one counts once, "
    + "with the higher count. Tracks not in the library are left out.");
  await expect.poll(() => sent.at(-1)).toEqual({ history: { family: "forgotten", days: 365 } });
});

test("a Koito that asks for a sign-in says so under its URL", async ({ page }) => {
  await withAccounts(page, { koito_url: "http://koito.invalid" });
  await page.route("**/api/koito/status", (route) => route.fulfill({ json: { configured: true, state: "gated" } }));
  await page.goto("/");
  await page.waitForFunction(() => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await openProfileSections(page);
  await page.evaluate(() => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("profile");
    d.setSubTab("profile", "account");
  });
  await expect(page.locator("[data-koito-gated]")).toBeVisible();
  await expect(page.locator("[data-koito-gated]")).toHaveText("This Koito asks for a sign-in: add your Koito API key to read it.");
  await expect(page.locator("[data-koito-refused]")).toBeHidden();
  await expect(page.locator("[data-koito-unreachable]")).toBeHidden();
});

test("a Koito that refuses the saved API key says so under its URL", async ({ page }) => {
  await withAccounts(page, { koito_url: "http://koito.invalid", koito_api_key_state: "set" });
  await page.route("**/api/koito/status", (route) => route.fulfill({ json: { configured: true, state: "refused" } }));
  await page.goto("/");
  await page.waitForFunction(() => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await openProfileSections(page);
  await page.evaluate(() => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("profile");
    d.setSubTab("profile", "account");
  });
  await expect(page.locator("[data-koito-refused]")).toBeVisible();
  await expect(page.locator("[data-koito-refused]")).toHaveText("Koito refused this API key. Check it in Koito, or create a new one.");
  await expect(page.locator("[data-koito-gated]")).toBeHidden();
});

test("with no account, the dialog points to the Profile and can't be saved", async ({ page }) => {
  let asked = false;
  await page.route(COUNT, (route) => { asked = true; route.fulfill({ json: { matches: 0, tracks: 0 } }); });
  await withAccounts(page, {});
  await openHistory(page);
  await dialog(page).locator("[data-rule-name]").fill("Mine");
  await expect(dialog(page).locator("[data-rule-history-none]")).toContainText("No listening history account yet");
  await expect(count(page)).toHaveText("Add an account to see what this would hold.");
  await expect(page.locator("[data-rule-save]")).toBeDisabled();
  expect(asked).toBe(false);
  await dialog(page).getByRole("button", { name: "Open my Profile" }).click();
  await expect(dialog(page)).toBeHidden();
});

test("a source that doesn't answer says so, and saving waits", async ({ page }) => {
  await page.route(COUNT, (route) => route.fulfill({ status: 503, json: { error: "Maloja did not answer" } }));
  await withAccounts(page, { maloja_url: "http://maloja.invalid" });
  await openHistory(page);
  await dialog(page).locator("[data-rule-name]").fill("Mine");
  await expect(count(page)).toContainText("A listening history service didn't answer");
  await expect(count(page)).toContainText("A saved playlist keeps its tracks until it answers.");
  await expect(page.locator("[data-rule-save]")).toBeDisabled();
});

test("a history rule the server couldn't save says so, and can be saved again", async ({ page }) => {
  await page.route(COUNT, (route) => route.fulfill({ json: { matches: 3, tracks: 3 } }));
  await page.route("**/api/provider/playlists/rule", (route) => route.fulfill({
    status: 503, json: { error: "Not saved. Try again.", code: "database_busy" } }));
  await withAccounts(page, { maloja_url: "http://maloja.invalid" });
  await openHistory(page);
  await dialog(page).locator("[data-rule-name]").fill("Mine");
  await expect(count(page)).toContainText("Would hold 3 tracks");
  await page.locator("[data-rule-save]").click();
  await expect(page.getByText("Not saved. Try again.")).toBeVisible();
  await expect(count(page)).not.toContainText("didn't answer");
  await expect(page.locator("[data-rule-save]")).toBeEnabled();
});

test("a count the server was too busy for doesn't blame the service", async ({ page }) => {
  await page.route(COUNT, (route) => route.fulfill({
    status: 503, json: { error: "The server is busy. Try again in a moment.", code: "database_busy" } }));
  await withAccounts(page, { maloja_url: "http://maloja.invalid" });
  await openHistory(page);
  await dialog(page).locator("[data-rule-name]").fill("Mine");
  await expect(page.getByText("The server is busy. Try again in a moment.")).toBeVisible();
  await expect(count(page)).not.toContainText("didn't answer");
  await expect(page.locator("[data-rule-save]")).toBeEnabled();
});

test("a saved history rule reopens on the history side, as saved", async ({ page }) => {
  await page.route(COUNT, (route) => route.fulfill({ json: { matches: 37, tracks: 37 } }));
  await withAccounts(page, { maloja_url: "http://maloja.invalid" });
  await page.route("**/api/provider/playlists/4242/rule", (route) => route.fulfill({
    json: { title: "Forgotten", rule: { history: { family: "forgotten", days: 365 }, limit: 20 } } }));
  await page.goto("/");
  await page.waitForFunction(() => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(() => {
    const root = /** @type {any} */ (document.querySelector("[x-data]"));
    return window.Alpine.$data(root).openRuleEditor({ id: 4242 });
  });
  await expect(dialog(page).locator('[data-rule-kind="history"]')).toHaveAttribute("aria-pressed", "true");
  await expect(dialog(page).locator("[data-rule-name]")).toHaveValue("Forgotten");
  await expect(dialog(page).locator('[data-rule-family="forgotten"]')).toBeChecked();
  await expect(dialog(page).getByRole("combobox", { name: "Period" }).nth(1)).toHaveValue("365");
  await expect(dialog(page).locator("[data-rule-limit]")).toHaveValue("20");
});

for (const mode of ["light", "dark"]) {
  test(`the history side passes axe, ${mode}`, async ({ page }) => {
    await page.route(COUNT, (route) => route.fulfill({ json: { matches: 214, tracks: 50 } }));
    await withAccounts(page, { listenbrainz_username: "alice" });
    await openHistory(page);
    await page.evaluate((m) => document.documentElement.setAttribute("data-theme", m), mode);
    await expect(count(page)).toContainText("Would hold");
    const results = await new AxeBuilder({ page }).include("[data-rule-dialog]")
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
    expect(results.violations).toEqual([]);
  });
}

test.describe("played lately, not yet on a device", () => {
  /** @type {number[]} */
  const made = [];

  test.afterEach(async ({ request }) => {
    for (const id of made.splice(0)) expect((await request.delete(`/api/devices/${id}`)).status(), `device ${id}`).toBeLessThan(300);
  });

  async function device(request, name) {
    const resp = await request.post("/api/devices", { data: { name, device_type: "phone" } });
    expect(resp.ok()).toBeTruthy();
    const d = await resp.json();
    made.push(d.id);
    return d;
  }

  async function reopen(page, rule) {
    await page.route("**/api/provider/playlists/4243/rule", (route) => route.fulfill({
      json: { title: "Not yet on it", rule, owner_user_id: null } }));
    await page.goto("/");
    await page.waitForFunction(() => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
    await page.evaluate(async () => {
      const root = /** @type {any} */ (document.querySelector("[x-data]"));
      const a = window.Alpine.$data(root);
      await a.loadDevices();
      return a.openRuleEditor({ id: 4243 });
    });
  }

  test("it sends the device and names the playlist after it", async ({ page, request }) => {
    const pocket = await device(request, "e2e-pocket");
    const sent = [];
    await page.route(COUNT, (route) => {
      sent.push(route.request().postDataJSON());
      route.fulfill({ json: { matches: 23, tracks: 23 } });
    });
    await withAccounts(page, { maloja_url: "http://maloja.invalid" });
    await openHistory(page);
    await dialog(page).locator('[data-rule-family="not_on_device"]').check();
    await expect(count(page)).toHaveText("Pick a device to see what this would hold.");
    await expect(dialog(page).locator("[data-rule-save]")).toBeDisabled();
    await dialog(page).locator("[data-rule-device]").selectOption(String(pocket.id));
    await expect(dialog(page).locator("[data-rule-name]")).toHaveValue("Not yet on e2e-pocket");
    await expect.poll(() => sent.at(-1)).toEqual({ rule: { history: { family: "not_on_device", days: 30, device: pocket.id } } });
    await expect(count(page)).toContainText("Would hold 23 tracks");
    await expect(dialog(page).locator("[data-rule-device-why]")).toHaveText(
      "Anything an album, an artist or another playlist already puts on it is left out. "
      + "What this playlist puts there stays while it is in the period.");
    // A typed name is kept when the device changes.
    await dialog(page).locator("[data-rule-name]").fill("Commute");
    const other = await device(request, "e2e-car");
    await page.evaluate(() => window.Alpine.$data(/** @type {any} */ (document.querySelector("[x-data]"))).loadDevices());
    await dialog(page).locator("[data-rule-device]").selectOption(String(other.id));
    await expect(dialog(page).locator("[data-rule-name]")).toHaveValue("Commute");
    await expect(dialog(page).locator("[data-rule-save]")).toBeEnabled();
  });

  test("with no device of one's own it is greyed out and says why", async ({ page }) => {
    await page.route("**/api/devices", async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      const resp = await route.fetch();
      await route.fulfill({ response: resp, json: (await resp.json()).map((d) => ({ ...d, is_own: false })) });
    });
    await page.route(COUNT, (route) => route.fulfill({ json: { matches: 3, tracks: 3 } }));
    await withAccounts(page, { maloja_url: "http://maloja.invalid" });
    await openHistory(page);
    await expect(dialog(page).locator('[data-rule-family="not_on_device"]')).toBeDisabled();
    await expect(dialog(page).locator("[data-rule-device-why]")).toHaveText(
      "Needs a device of yours: pair a phone or player first.");
  });

  test("reopened, it counts without its own deliveries", async ({ page, request }) => {
    const pocket = await device(request, "e2e-pocket");
    const sent = [];
    await page.route(COUNT, (route) => {
      sent.push(route.request().postDataJSON());
      route.fulfill({ json: { matches: 5, tracks: 5 } });
    });
    await withAccounts(page, { maloja_url: "http://maloja.invalid" });
    await reopen(page, { history: { family: "not_on_device", days: 90, device: pocket.id } });
    await expect(dialog(page).locator('[data-rule-family="not_on_device"]')).toBeChecked();
    await expect(dialog(page).locator("[data-rule-device]")).toHaveValue(String(pocket.id));
    await expect(dialog(page).locator("[data-rule-device-gone]")).toBeHidden();
    await expect.poll(() => sent.at(-1)).toEqual({
      rule: { history: { family: "not_on_device", days: 90, device: pocket.id } }, playlist_id: 4243 });
  });

  for (const mode of ["light", "dark"]) {
    test(`a removed device asks for another and passes axe, ${mode}`, async ({ page }) => {
      let asked = false;
      await page.route(COUNT, (route) => { asked = true; route.fulfill({ json: { matches: 5, tracks: 5 } }); });
      await withAccounts(page, { maloja_url: "http://maloja.invalid" });
      await reopen(page, { history: { family: "not_on_device", days: 30, device: 987654 } });
      await page.evaluate((m) => document.documentElement.setAttribute("data-theme", m), mode);
      await expect(dialog(page).locator("[data-rule-device-gone]")).toHaveText(
        "The device this playlist was for has been removed. Pick another one; until then the playlist keeps its tracks.");
      await expect(dialog(page).locator("[data-rule-device]")).toHaveValue("");
      await expect(count(page)).toHaveText("Pick a device to see what this would hold.");
      await expect(dialog(page).locator("[data-rule-save]")).toBeDisabled();
      expect(asked).toBe(false);
      const results = await new AxeBuilder({ page }).include("[data-rule-dialog]")
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(results.violations).toEqual([]);
    });
  }
});
