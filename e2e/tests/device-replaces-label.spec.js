// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");

// The button that makes a device take over another's music says so in
// full: "Replaces…" alone read as a label cut off, in French above all
// ("Remplace…"). It shows once there are two devices.

for (const L of [
  { locale: "en-GB", label: "Replaces a device…" },
  { locale: "fr-FR", label: "Remplace un appareil…" },
]) {
  test.describe(L.locale, () => {
    test.use({ locale: L.locale, extraHTTPHeaders: { "Accept-Language": L.locale }, viewport: { width: 390, height: 900 } });

    test(`the Replaces button reads in full (${L.locale})`, async ({ page }) => {
      const ids = [];
      for (const name of ["replaces-label old", "replaces-label new"]) {
        const r = await page.request.post("/api/devices", { data: { name, device_type: "sdcard" } });
        expect(r.ok()).toBeTruthy();
        ids.push((await r.json()).id);
      }
      try {
        await page.goto("/#/devices");
        // By id: every card's hidden picker lists the other devices' names.
        const card = page.locator(`[data-testid="device-card"][data-device-id="${ids[1]}"]:visible`);
        const button = card.getByRole("button", { name: L.label, exact: true });
        await expect(button).toBeVisible();
        // Nothing of the label is clipped at a phone's width.
        expect(await button.evaluate((b) => b.scrollWidth <= b.clientWidth)).toBe(true);
      } finally {
        for (const id of ids) await page.request.delete(`/api/devices/${id}`);
      }
    });
  });
}
