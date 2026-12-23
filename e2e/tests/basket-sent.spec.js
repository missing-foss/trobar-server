// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { trackFetches, settled } = require("../support/settle");

// The basket follows an item until it's on the device: "Add & keep browsing"
// leaves it under Waiting to send, "Add & send now" puts it under Sent with
// its tracks to go, and the badge counts only what waits.

function app(page, body) {
  // eslint-disable-next-line no-new-func
  return page.evaluate((b) => new Function("app", b)(window.Alpine.$data(document.querySelector("[x-data]"))), body);
}

test.beforeEach(async ({ page }) => {
  await page.request.delete("/api/basket");
});

test("both picker buttons, and where each item then shows", async ({ page }) => {
  // The e2e library holds no tracks, so the server has nothing to count
  // under Sent (test_routes' BasketSentTests covers what it counts). Its
  // answer here is stubbed, and it names the item only once the page has
  // really sent it: the stub follows the real fan-out request.
  const device = await (await page.request.post("/api/devices", { data: { name: "basket-699-device" } })).json();
  let fannedOut = false;
  let arrived = false;
  const entry = (pending) => [{ selection_id: 1, device_id: device.id, type: "artist", target: "E2E Sent Artist",
    title: "E2E Sent Artist", source_provider: null, pending, total: 30 }];
  // Like the server: once every track is on the device, the entry comes back
  // only when the page asks for it by `also`, with nothing pending.
  await page.route("**/api/basket/sent*", (route) => {
    if (!fannedOut) return route.fulfill({ json: [] });
    if (!arrived) return route.fulfill({ json: entry(12) });
    const also = new URL(route.request().url()).searchParams.get("also") || "";
    return route.fulfill({ json: also.split(",").includes(`1:${device.id}`) ? entry(0) : [] });
  });
  page.on("request", (r) => { if (r.url().includes("/api/basket/fan-out") && r.method() === "POST") fannedOut = true; });

  await trackFetches(page);
  await page.goto("/#/home");
  await settled(page);

  // Add & keep browsing: staged, not sent.
  await app(page, "app.openDevicePicker('artist', 'E2E Kept Artist', 'library');");
  await page.getByRole("checkbox", { name: "basket-699-device" }).check();
  await page.getByRole("button", { name: "Add & keep browsing" }).click();
  await expect.poll(() => app(page, "return app.picker.open;")).toBe(false);
  expect(fannedOut).toBe(false); // the control: nothing sent yet

  // Add & send now: it sends the whole section, the kept item with it.
  await app(page, "app.openDevicePicker('artist', 'E2E Sent Artist', 'library');");
  await page.getByRole("checkbox", { name: "basket-699-device" }).check();
  await Promise.all([
    page.waitForResponse((r) => r.url().includes("/api/basket/fan-out") && r.request().method() === "POST"),
    page.getByRole("button", { name: /^Add & send now/ }).click(),
  ]);
  await expect.poll(() => app(page, "return app.picker.open;")).toBe(false);

  await page.locator('[title="Basket"]').click();
  const section = page.locator("[data-basket-device]", { hasText: "basket-699-device" }).locator("..");
  const sent = section.locator("[data-basket-sent-item]", { hasText: "E2E Sent Artist" });
  await expect(sent).toContainText("12 tracks to go");
  await expect(section.locator("[data-basket-waiting]")).toBeHidden(); // all of it was sent
  // The badge counts what waits to be sent only: nothing, so no number.
  await expect(page.locator('[title="Basket"] span')).toBeHidden();

  // Every track arrives: reopening the panel passes the entry back as
  // `also`, and the row says so once.
  arrived = true;
  await page.locator('[title="Basket"]').click(); // close
  await Promise.all([
    page.waitForResponse((r) => r.url().includes("/api/basket/sent") && r.url().includes("also=")),
    page.locator('[title="Basket"]').click(),
  ]);
  await expect(sent.locator("[data-basket-sent-state]")).toHaveText("on the device");

  await page.request.delete(`/api/devices/${device.id}`);
});

test("Add & keep browsing leaves the item under Waiting to send, counted on the badge", async ({ page }) => {
  const device = await (await page.request.post("/api/devices", { data: { name: "basket-699-kept" } })).json();
  await page.route("**/api/basket/sent*", (route) => route.fulfill({ json: [] }));
  await trackFetches(page);
  await page.goto("/#/home");
  await settled(page);
  await app(page, "app.openDevicePicker('artist', 'E2E Kept Only', 'library');");
  await page.getByRole("checkbox", { name: "basket-699-kept" }).check();
  await page.getByRole("button", { name: "Add & keep browsing" }).click();
  await expect.poll(() => app(page, "return app.picker.open;")).toBe(false);
  await page.locator('[title="Basket"]').click();
  const section = page.locator("[data-basket-device]", { hasText: "basket-699-kept" }).locator("..");
  await expect(section.locator("[data-basket-waiting]")).toBeVisible();
  await expect(section).toContainText("E2E Kept Only");
  await expect(section.locator("[data-basket-sent]")).toBeHidden();
  await expect(page.locator('[title="Basket"] span')).toHaveText("1");
  await page.request.delete(`/api/devices/${device.id}`);
});
