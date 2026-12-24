// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");
const { trackFetches, settled } = require("../support/settle");

// The review of one's own shared playlists: the notice under the bell and the
// line on the Playlists page open it. The playlists are real ones, made here
// and deleted after; whose devices they are on is answered here (the e2e
// server has one user), and so is the bell.

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const VARIANTS = [
  { brand: "troubadour", mode: "dark" }, { brand: "troubadour", mode: "light" },
  { brand: "garriga", mode: "dark" }, { brand: "garriga", mode: "light" },
  { brand: "peira", mode: "dark" }, { brand: "peira", mode: "light" },
  { brand: "nuech", mode: "dark" }, { brand: "contraste", mode: "dark" },
];
const TITLES = ["Review: road trip", "Review: kitchen", "Review: rainy window"];
const NOTE = { key: "playlists:shared_by_default", instance: "1", kind: "playlists_shared_by_default", severity: "info",
  since: null, target: { tab: "playlists", sub: null, field: null }, params: { count: 3 } };

/** @type {number[]} */
let made = [];

test.beforeEach(async ({ page, request }) => {
  made = [];
  for (const title of TITLES) {
    const r = await request.post("/api/provider/playlists", { data: { title } });
    expect(r.ok()).toBe(true);
    const id = (await r.json()).id;
    made.push(id);
    expect((await request.patch("/api/provider/playlists/" + id, { data: { shared: true } })).ok()).toBe(true);
  }
  // Only the ones made here, so no other spec's playlist is listed or turned.
  await page.route("**/api/provider/playlists/shared", async (route) => {
    const resp = await route.fetch();
    const rows = (await resp.json()).filter((p) => made.includes(p.id));
    for (const p of rows) p.on_devices_of = p.id === made[2] ? [] : ["bob"];
    return route.fulfill({ response: resp, json: rows });
  });
});

test.afterEach(async ({ request }) => {
  for (const id of made) await request.delete("/api/provider/playlists/" + id);
});

async function fakeBell(page, state) {
  await page.route("**/api/notifications**", (route) => {
    if (route.request().method() === "POST") {
      state.dismissed.push(route.request().postDataJSON());
      state.mine = [];
      return route.fulfill({ json: { ok: true } });
    }
    return route.fulfill({ json: { mine: state.mine, server: [] } });
  });
}

async function open(page, hash = "/#/playlists") {
  await trackFetches(page);
  await page.goto(hash);
  await settled(page);
}

const dialog = (page) => page.locator("[data-shared-review]");
const row = (page, i) => page.locator(`[data-shared-review-row="${made[i]}"]`);
const sharedNow = async (request) => {
  const all = await (await request.get("/api/provider/playlists")).json();
  return made.map((id) => all.find((p) => p.id === id).shared);
};

test("the notice opens the review, and keeping them shared ends it", async ({ page, request }) => {
  const state = { mine: [NOTE], dismissed: [] };
  await fakeBell(page, state);
  await open(page, "/#/home");
  await page.locator("[data-notif-bell]").click();
  await page.getByText("3 of your playlists are visible to the other accounts").click();
  await expect(dialog(page)).toBeVisible();
  await expect(page).toHaveURL(/#\/playlists/);
  await expect(dialog(page).locator("[data-shared-review-row]")).toHaveCount(3);
  await page.locator("[data-shared-review-keep]").click();
  await expect(dialog(page)).toBeHidden();
  await expect.poll(() => state.dismissed).toEqual([{ key: NOTE.key, instance: "1" }]);
  await expect(page.locator("[data-notif]")).toBeHidden();
  expect(await sharedNow(request)).toEqual([true, true, true]);
});

test("closing the dialog without choosing keeps the notice", async ({ page }) => {
  const state = { mine: [NOTE], dismissed: [] };
  await fakeBell(page, state);
  await open(page);
  await page.locator("[data-shared-review-open]").click();
  await expect(dialog(page)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog(page)).toBeHidden();
  await expect(page.locator("[data-notif]")).toBeVisible();
  expect(state.dismissed).toEqual([]);
});

test("one pill, then all: who loses them is said first", async ({ page, request }) => {
  await fakeBell(page, { mine: [], dismissed: [] });
  await open(page);
  await expect(page.locator("[data-shared-line]")).toContainText(/\d+ of your playlists are shared/);
  await page.locator("[data-shared-review-open]").click();
  await expect(row(page, 0)).toContainText("On a device of bob");
  await expect(row(page, 2).getByText("On a device of")).toBeHidden();
  const warning = page.locator("[data-shared-review-warning]");
  await expect(warning).toHaveText("2 of them are on a device of bob. If you make them private, they are removed from it at its next sync.");

  // The row stays, turned; the warning counts what is left.
  await row(page, 0).getByRole("button", { name: "Review: road trip: Shared" }).click();
  await expect(row(page, 0).getByRole("button", { name: "Review: road trip: Private" })).toBeVisible();
  await expect(warning).toHaveText("1 of them is on a device of bob. If you make it private, it is removed from it at its next sync.");
  expect(await sharedNow(request)).toEqual([false, true, true]);

  await page.locator("[data-shared-review-all]").click();
  await expect(dialog(page)).toBeHidden();
  expect(await sharedNow(request)).toEqual([false, false, false]);
});

test("the last one turned private leaves only Close", async ({ page }) => {
  await fakeBell(page, { mine: [], dismissed: [] });
  await open(page);
  await page.locator("[data-shared-review-open]").click();
  for (const i of [0, 1, 2]) {
    await row(page, i).getByRole("button").click();
    await expect(row(page, i).getByRole("button")).toHaveText("Private");
  }
  await expect(page.locator("[data-shared-review-all]")).toBeHidden();
  await expect(page.locator("[data-shared-review-warning]")).toBeHidden();
  // A slip undone: shared again, but no longer on bob's device.
  await row(page, 0).getByRole("button").click();
  await expect(row(page, 0).getByRole("button")).toHaveText("Shared");
  await expect(row(page, 0).getByText("On a device of")).toBeHidden();
  await expect(page.locator("[data-shared-review-all]")).toBeVisible();
  await row(page, 0).getByRole("button").click();
  await dialog(page).getByRole("button", { name: "Close" }).click();
  await expect(dialog(page)).toBeHidden();
});

test("on several people's devices, each is named", async ({ page }) => {
  await fakeBell(page, { mine: [], dismissed: [] });
  await page.route("**/api/provider/playlists/shared", (r) => r.fulfill({ json: [
    { id: made[0], title: TITLES[0], on_devices_of: ["bob", "carol"] }, { id: made[1], title: TITLES[1], on_devices_of: ["bob"] }] }));
  await open(page);
  await page.locator("[data-shared-review-open]").click();
  await expect(row(page, 0)).toContainText("On devices of bob and carol");
  await expect(page.locator("[data-shared-review-warning]")).toHaveText(
    "2 of them are on devices of bob and carol. If you make them private, they are removed from them at their next sync.");
});

test("a refused bulk change says so and leaves the dialog open", async ({ page, request }) => {
  await fakeBell(page, { mine: [], dismissed: [] });
  await page.route("**/api/provider/playlists/shared/private", (r) => r.fulfill({ status: 500, json: { error: "E2E: nothing was changed." } }));
  await open(page);
  await page.locator("[data-shared-review-open]").click();
  await page.locator("[data-shared-review-all]").click();
  await expect(page.getByText("E2E: nothing was changed.")).toBeVisible();
  await expect(dialog(page)).toBeVisible();
  expect(await sharedNow(request)).toEqual([true, true, true]);
});

test("nothing shared: no line", async ({ page }) => {
  await fakeBell(page, { mine: [], dismissed: [] });
  await page.route("**/api/provider/playlists", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const resp = await route.fetch();
    return route.fulfill({ response: resp, json: (await resp.json()).map((p) => ({ ...p, shared: false })) });
  });
  await open(page);
  await expect(page.locator(`[data-playlist-id="${made[0]}"]`)).toBeAttached();
  await expect(page.locator("[data-shared-line]")).toBeHidden();
});

for (const v of VARIANTS) {
  test(`no accessibility violations: ${v.brand} ${v.mode}`, async ({ page }) => {
    await fakeBell(page, { mine: [], dismissed: [] });
    await open(page);
    await page.evaluate((x) => {
      document.documentElement.setAttribute("data-brand", x.brand);
      document.documentElement.setAttribute("data-theme", x.mode);
    }, v);
    await page.locator("[data-shared-review-open]").click();
    await row(page, 0).getByRole("button").click();
    await expect(row(page, 0).getByRole("button")).toHaveText("Private");
    const results = await new AxeBuilder({ page }).withTags(WCAG).include("[data-shared-review]").analyze();
    expect(results.violations).toEqual([]);
  });
}
