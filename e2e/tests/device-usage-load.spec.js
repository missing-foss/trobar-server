// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");

// Each device card's storage comes from its own request. Asked one after
// another, a long device list took as long as all of them in a row: the
// cards filled in one at a time, and on a crowded instance the load outlasted
// settled()'s 10 s wait, failing specs that have nothing to do with devices.
// Until a card's answer comes, or when it fails, the card says so: an empty
// storage block reads as a device with no storage.

const EXTRA_DEVICES = 40;
const DELAY_MS = 100; // long enough for the page's requests to overlap

const USAGE = { used_bytes: 2.4e9, max_size_bytes: null, over_limit: false, reported_foreign_bytes: 0 };

/** @param {import("@playwright/test").Page} page */
async function addDevice(page, name) {
  const r = await page.request.post("/api/devices", { data: { name, device_type: "dap" } });
  expect(r.ok()).toBeTruthy();
  return (await r.json()).id;
}

const card = (page, id) => page.locator(`[data-testid="device-card"][data-device-id="${id}"]:visible`);

test("a crowd of devices has its storage asked four at a time", async ({ page }) => {
  test.setTimeout(60_000);
  const id = await addDevice(page, "usage-load-crowd");
  try {
    // The page sees EXTRA_DEVICES copies of the test's own device, without
    // registering them on the shared instance; their other requests are
    // answered as the real one's.
    await page.route("**/api/devices", async (r) => {
      if (r.request().method() !== "GET") return r.fallback();
      const res = await r.fetch();
      const list = await res.json();
      const own = list.find((d) => d.id === id);
      const extras = Array.from({ length: EXTRA_DEVICES }, (_, i) =>
        ({ ...own, id: 900000 + i, name: `usage-load-extra-${i}` }));
      return r.fulfill({ response: res, json: [...list, ...extras] });
    });
    await page.route(/\/api\/devices\/9\d{5}(\/|$)/, (r) => r.fallback({
      url: r.request().url().replace(/\/api\/devices\/9\d{5}/, `/api/devices/${id}`) }));
    // Registered last, so it answers the extras' usage before the rewrite.
    let inFlight = 0;
    let most = 0;
    let answered = 0;
    const asked = new Set();
    await page.route(/\/api\/devices\/9\d{5}\/usage$/, async (r) => {
      const path = new URL(r.request().url()).pathname;
      // The page asks again every 20 s: only the first load counts.
      if (asked.has(path)) return r.fulfill({ json: USAGE });
      asked.add(path);
      inFlight++;
      most = Math.max(most, inFlight);
      await new Promise((resolve) => setTimeout(resolve, DELAY_MS));
      inFlight--;
      await r.fulfill({ json: USAGE });
      answered++;
    });
    await page.goto("/#/devices");
    // Not settled(): how long 40 answers take depends on the runner, and its
    // 10 s were not always enough. How many are asked at once does not.
    await expect.poll(() => answered, { timeout: 40_000 }).toBe(EXTRA_DEVICES);
    expect(most).toBe(4);
    for (const i of [0, EXTRA_DEVICES - 1]) {
      await expect(card(page, 900000 + i).getByText("2.4", { exact: false }).first()).toBeVisible();
      await expect(card(page, 900000 + i).locator("[data-usage-loading]")).toBeHidden();
    }
  } finally {
    await page.request.delete(`/api/devices/${id}`);
  }
});

for (const L of [
  { locale: "en-GB", loading: "Loading storage…", failed: "Couldn't load this device's storage. Trying again shortly." },
  { locale: "fr-FR", loading: "Chargement du stockage…", failed: "Impossible de charger le stockage de cet appareil. Nouvel essai dans un instant." },
]) {
  test.describe(L.locale, () => {
    test.use({ locale: L.locale, extraHTTPHeaders: { "Accept-Language": L.locale } });

    test(`a card says its storage is loading, then that it failed, then shows it (${L.locale})`, async ({ page }) => {
      const id = await addDevice(page, `usage-load-lines ${L.locale}`);
      try {
        // The page sees only the test's own device, read once: a load asks
        // for the storage of every device in turn, and on the shared instance
        // those other specs have made can take longer than the waits below.
        /** @type {Promise<any[]> | undefined} */
        let own;
        await page.route("**/api/devices", async (r) => {
          if (r.request().method() !== "GET") return r.fallback();
          own ??= r.fetch().then((res) => res.json()).then((list) => list.filter((d) => d.id === id));
          return r.fulfill({ json: await own });
        });
        /** @type {(value?: unknown) => void} */
        let release = () => {};
        const held = new Promise((resolve) => { release = resolve; });
        let answer = "fail";
        await page.route(`**/api/devices/${id}/usage`, async (r) => {
          if (answer === "fail") {
            await held;
            return r.fulfill({ status: 500, json: { error: "made-up failure" } });
          }
          if (answer === "fail-now") return r.fulfill({ status: 500, json: { error: "made-up later failure" } });
          return r.fulfill({ json: USAGE });
        });
        await page.goto("/#/devices");
        const c = card(page, id);
        await expect(c.locator("[data-usage-loading]")).toBeVisible();
        await expect(c.locator("[data-usage-loading]")).toHaveText(L.loading);
        await expect(c.locator("[data-usage-failed]")).toBeHidden();

        release();
        await expect(c.locator("[data-usage-failed]")).toBeVisible();
        await expect(c.locator("[data-usage-failed]")).toHaveText(L.failed);
        await expect(c.locator("[data-usage-loading]")).toBeHidden();

        // The next load (a tab shown again does one, like the 20 s poll)
        // brings the storage and the failure line goes.
        answer = "ok";
        await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
        await expect(c.getByText("2.4", { exact: false }).first()).toBeVisible();
        await expect(c.locator("[data-usage-failed]")).toBeHidden();
        await expect(c.locator("[data-usage-loading]")).toBeHidden();

        // A card that already has its storage keeps it when a later load
        // fails, and the failure line stays hidden under it.
        answer = "fail-now";
        await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
        // The page's error toast comes after the card has marked the failure.
        await expect(page.getByText("made-up later failure").first()).toBeVisible();
        await expect(c.getByText("2.4", { exact: false }).first()).toBeVisible();
        await expect(c.locator("[data-usage-failed]")).toBeHidden();
        await expect(c.locator("[data-usage-loading]")).toBeHidden();
      } finally {
        await page.request.delete(`/api/devices/${id}`);
      }
    });
  });
}
