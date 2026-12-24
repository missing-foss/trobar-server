// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");
const { trackFetches, settled } = require("../support/settle");

// An admin says whose a playlist is. The e2e server has one user and no
// source without owners, so the list and the owner route are answered here;
// what the route does is the backend tests' subject.

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const VARIANTS = [
  { brand: "troubadour", mode: "dark" }, { brand: "troubadour", mode: "light" },
  { brand: "garriga", mode: "dark" }, { brand: "garriga", mode: "light" },
  { brand: "peira", mode: "dark" }, { brand: "peira", mode: "light" },
  { brand: "nuech", mode: "dark" }, { brand: "contraste", mode: "dark" },
];
const ID = 990001;
const row = (over = {}) => ({ id: ID, title: "Late night radio", source_provider: "music_assistant", owner_user_id: null,
  owner_username: null, is_own: false, shared: true, owner_settable: true, matched_count: 44, track_count: 44,
  unresolved_count: 0, last_synced_at: null, ...over });

async function serve(page, state) {
  await page.route("**/api/provider/playlists", (r) => r.request().method() === "GET"
    ? r.fulfill({ json: [state.row, ...(state.more || [])] }) : r.continue());
  await page.route("**/api/provider/playlists/*/owner", (r) => {
    if (r.request().method() === "PUT") {
      const body = r.request().postDataJSON();
      state.puts.push(body);
      if (state.refuse) return r.fulfill({ status: 500, json: { error: "E2E: nothing was changed." } });
      const u = state.users.find((x) => x.id === body.owner_user_id);
      state.row = row(u ? { owner_user_id: u.id, owner_username: u.username, shared: false } : {});
      return r.fulfill({ json: { status: "ok", owner_user_id: body.owner_user_id } });
    }
    return r.fulfill({ json: { owner_user_id: state.row.owner_user_id, source_owner: state.sourceOwner || null,
      users: state.users, devices: state.devices } });
  });
}

const fresh = (over = {}) => ({ row: row(), puts: [], users: [{ id: 801, username: "alice" }, { id: 802, username: "bob" }],
  devices: [{ selected_by: 802, device_id: 1, username: "bob" }], ...over });

async function open(page, state) {
  await serve(page, state);
  await trackFetches(page);
  await page.goto("/#/playlists");
  await settled(page);
}

const line = (page) => page.locator(`[data-playlist-id="${ID}"]`);
const pill = (page) => line(page).locator("[data-no-owner]");
const dialog = (page) => page.locator("[data-owner-dialog]");
const option = (page, id) => page.locator(`[data-owner-option="${id}"]`);
const warning = (page) => page.locator("[data-owner-warning]");

test("the pill gives it to a member, after saying who loses it", async ({ page }) => {
  const state = fresh();
  await open(page, state);
  await pill(page).click();
  await expect(dialog(page)).toContainText("Who does “Late night radio” belong to?");
  await expect(page.locator("[data-owner-intro]")).toHaveText(
    "It comes from the household's Music Assistant connection, which doesn't say whose it is.");
  await expect(option(page, 0).getByRole("radio")).toBeChecked();
  await expect(warning(page)).toBeHidden();

  // Bob keeps it on his own device; alice taking it takes it off.
  await option(page, 802).click();
  await expect(warning(page)).toBeHidden();
  await option(page, 801).click();
  await expect(option(page, 801)).toContainText("Private to them until they share it. Admins still see it.");
  await expect(warning(page)).toHaveText("1 device of bob has it. It is removed from it at its next sync.");

  await page.locator("[data-owner-save]").click();
  await expect(dialog(page)).toBeHidden();
  expect(state.puts).toEqual([{ owner_user_id: 801 }]);
  await expect(pill(page)).toBeHidden();
  await expect(line(page)).toContainText("alice");
});

test("Actions gives it back to everyone", async ({ page }) => {
  const state = fresh({ row: row({ owner_user_id: 801, owner_username: "alice", shared: false }) });
  await open(page, state);
  await expect(pill(page)).toBeHidden();
  await line(page).locator("[data-playlist-actions] > button").click();
  await line(page).locator("[data-set-owner]").click();
  await expect(option(page, 801).getByRole("radio")).toBeChecked();
  // Nothing changes hands, so nobody loses it.
  await expect(warning(page)).toBeHidden();
  await option(page, 0).click();
  await expect(warning(page)).toBeHidden();
  await page.locator("[data-owner-save]").click();
  await expect(pill(page)).toBeVisible();
  expect(state.puts).toEqual([{ owner_user_id: null }]);
});

test("saving without a change sends nothing", async ({ page }) => {
  const state = fresh();
  await open(page, state);
  await pill(page).click();
  await page.locator("[data-owner-save]").click();
  await expect(dialog(page)).toBeHidden();
  expect(state.puts).toEqual([]);
});

test("two devices of two members are both counted and named", async ({ page }) => {
  await open(page, fresh({ devices: [{ selected_by: 802, device_id: 1, username: "bob" }, { selected_by: 803, device_id: 1, username: "bob" },
    { selected_by: 803, device_id: 2, username: "carol" }] }));
  await pill(page).click();
  await option(page, 801).click();
  await expect(warning(page)).toHaveText("2 devices of bob and carol have it. It is removed from them at their next sync.");
});

test("an owner without an account here is named", async ({ page }) => {
  await open(page, fresh({ row: row({ source_provider: "subsonic" }), sourceOwner: "zoe" }));
  await pill(page).click();
  await expect(page.locator("[data-owner-intro]")).toHaveText(
    "It comes from the household's Subsonic connection. Its owner there, zoe, isn't linked to an account here.");
});

test("a playlist file is said to be one", async ({ page }) => {
  await open(page, fresh({ row: row({ source_provider: "filesystem" }) }));
  await pill(page).click();
  await expect(page.locator("[data-owner-intro]")).toHaveText(
    "It comes from a playlist file in your music folder, which doesn't say whose it is.");
});

test("a refused change says so and leaves the dialog open", async ({ page }) => {
  await open(page, fresh({ refuse: true }));
  await pill(page).click();
  await option(page, 801).click();
  await page.locator("[data-owner-save]").click();
  await expect(page.getByText("E2E: nothing was changed.")).toBeVisible();
  await expect(dialog(page)).toBeVisible();
});

test("no pill and no action where it can't be set", async ({ page }) => {
  await open(page, fresh({ row: row({ owner_settable: false }) }));
  await expect(line(page)).toBeVisible();
  await expect(pill(page)).toBeHidden();
  await line(page).locator("[data-playlist-actions] > button").click();
  await expect(line(page).getByRole("menu")).toBeVisible();
  await expect(line(page).locator("[data-set-owner]")).toBeHidden();
});

for (const v of VARIANTS) {
  test(`no accessibility violations: ${v.brand} ${v.mode}`, async ({ page }) => {
    await open(page, fresh());
    await page.evaluate((x) => {
      document.documentElement.setAttribute("data-brand", x.brand);
      document.documentElement.setAttribute("data-theme", x.mode);
    }, v);
    const pillScan = await new AxeBuilder({ page }).withTags(WCAG).include("[data-no-owner]").analyze();
    expect(pillScan.violations).toEqual([]);
    await pill(page).click();
    await option(page, 801).click();
    await expect(warning(page)).toBeVisible();
    const results = await new AxeBuilder({ page }).withTags(WCAG).include("[data-owner-dialog]").analyze();
    expect(results.violations).toEqual([]);
  });
}
