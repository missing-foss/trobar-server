// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { trackFetches, settled } = require("../support/settle");

// Every control in a device card is at least 24px tall (WCAG 2.5.8, target
// size minimum): the row's Edit, Re-pair, Delete and the rest were 20px. A
// checkbox inside its <label> counts the label, which is what takes the click.
// Adds one device, like accessibility.spec.js's devices scan; nothing here
// counts devices. The device reports one file the library doesn't have, so
// its card shows "1 on device, not in library": that button exists only in
// this state, which this spec makes itself rather than relying on whatever
// another spec running alongside has left on the server.

test("every control in a device card is at least 24px tall", async ({ page }) => {
  await trackFetches(page);
  await page.goto("/#/home");
  const created = await page.request.post("/api/devices", { data: { name: "target-size-device" } });
  expect(created.ok()).toBeTruthy();
  const device = await created.json();
  // A playlist made on the card whose only entry matches nothing: one
  // unknown track for this device.
  const uploaded = await page.request.post("/api/device/playlists", {
    headers: { Authorization: `Bearer ${device.token}` },
    data: { playlists: [{ path: "Playlists/Target size.m3u", entries: ["Side Loaded/Live/01 - Encore.mp3"] }] },
  });
  expect((await uploaded.json()).unknown).toBe(1);
  await page.evaluate(async () => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("devices");
    await d.loadDevices();
  });
  await settled(page);
  // The name also sits in closed menus and selects: wait for a visible copy.
  await expect.poll(() => page.evaluate(() => [...document.querySelectorAll("main *")]
    .some((e) => e.children.length === 0 && e.textContent.trim() === "target-size-device"
      && e.getClientRects().length > 0))).toBe(true);
  const small = await page.evaluate(() => {
    const main = document.querySelector("main");
    return [...main.querySelectorAll("button, input, select, a[href]")]
      .filter((e) => e.getClientRects().length > 0)
      .map((e) => {
        const target = e.matches('input[type="checkbox"], input[type="radio"]') && e.closest("label") || e;
        const r = target.getBoundingClientRect();
        return { what: (e.textContent || e.getAttribute("aria-label") || e.type || "").trim().slice(0, 30), h: r.height };
      })
      .filter((x) => x.h < 24);
  });
  // The state this spec is for: its own card shows the unknown-track button.
  expect(await page.evaluate(() => [...document.querySelectorAll("main button")]
    .some((e) => e.getClientRects().length > 0 && /not in library/.test(e.textContent)))).toBe(true);
  expect(small).toEqual([]);
  expect((await page.request.delete(`/api/devices/${device.id}`)).ok()).toBeTruthy();
});
