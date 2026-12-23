// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");

// The suggestion to write playlists for a Hidizs player sits on its own row
// of the device's card: under the card's header (name, buttons), as wide as
// the card, not squeezed into the header's left column beside the buttons.

test.use({ viewport: { width: 1280, height: 900 } });

test("the Hidizs suggestion has its own row under the card's header", async ({ page }) => {
  const r = await page.request.post("/api/devices", { data: { name: "hidizs-row Player", device_type: "dap" } });
  expect(r.ok()).toBeTruthy();
  const id = (await r.json()).id;
  try {
    await page.route("**/api/devices", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      const resp = await route.fetch();
      const list = await resp.json();
      for (const d of list) if (d.id === id) { d.detected_profile = "hidizs"; d.player_profile = null; }
      return route.fulfill({ response: resp, json: list });
    });
    await page.goto("/#/devices");
    const card = page.locator(`[data-testid="device-card"][data-device-id="${id}"]:visible`);
    const notice = card.locator("[data-player-profile-suggestion]");
    await expect(notice).toBeVisible();
    const deleteButton = card.getByRole("button", { name: "Delete", exact: true });
    await expect(deleteButton).toBeVisible();

    // One read of one layout, once the list above has stopped moving: in
    // the full suite this card sits under many others, and separate
    // boundingBox() calls can each see a different layout.
    const top = () => card.evaluate((el) => el.getBoundingClientRect().top);
    let last = NaN;
    await expect.poll(async () => {
      const now = await top();
      const settled = now === last;
      last = now;
      return settled;
    }, { intervals: [100], timeout: 10_000 }).toBe(true);
    const { c, n, del } = await card.evaluate((el) => {
      const box = (e) => { const r = e.getBoundingClientRect(); return { y: r.top, height: r.height, width: r.width }; };
      const button = [...el.querySelectorAll("button")].find((b) => b.textContent.trim() === "Delete" && b.offsetParent);
      return { c: box(el), n: box(el.querySelector("[data-player-profile-suggestion]")), del: box(button) };
    });
    // Below the header's buttons, not beside them.
    expect(n.y).toBeGreaterThanOrEqual(del.y + del.height);
    // As wide as the card's content: the card's padding is 12 px a side.
    expect(n.width).toBeGreaterThan(c.width - 2 * 12 - 4);
  } finally {
    await page.request.delete(`/api/devices/${id}`);
  }
});
