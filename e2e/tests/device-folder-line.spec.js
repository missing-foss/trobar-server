// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { trackFetches, settled } = require("../support/settle");

// The music already in a device's folder, besides Trobar's files, is said
// in words on its card, limit or not. The bar's grey slice has no text, and
// with no limit there is no bar at all.
//
// The page is let settle before the card is looked for: on a busy host its
// first load can take longer than one expect's wait.

for (const L of [
  { locale: "en-GB", line: "0.1 GB already in the folder" },
  { locale: "fr-FR", line: "0.1 Go déjà présents dans le dossier" },
]) {
  test.describe(L.locale, () => {
    test.use({ locale: L.locale, extraHTTPHeaders: { "Accept-Language": L.locale } });

    for (const [foreign, limit] of [[118.5e6, null], [0, null], [118.5e6, 10e9]]) {
      test(`with ${foreign} bytes besides Trobar's and limit ${limit} (${L.locale})`, async ({ page }) => {
        const r = await page.request.post("/api/devices", { data: { name: `folder-line ${foreign} ${limit}`, device_type: "dap" } });
        expect(r.ok()).toBeTruthy();
        const id = (await r.json()).id;
        try {
          await page.route(`**/api/devices/${id}/usage`, (route) => route.fulfill({
            json: { used_bytes: 2.4e9, max_size_bytes: limit, over_limit: false, reported_foreign_bytes: foreign } }));
          await trackFetches(page);
          await page.goto("/#/devices");
          await settled(page);
          const card = page.locator(`[data-testid="device-card"][data-device-id="${id}"]:visible`);
          // The usage line is there, so the card has read the usage.
          await expect(card.getByText("2.4", { exact: false }).first()).toBeVisible();
          const line = card.getByTestId("folder-foreign-line");
          if (foreign > 0) {
            // Visible, not only in the page: x-show only hides the line.
            await expect(line).toBeVisible();
            await expect(line).toHaveText(L.line);
          }
          else await expect(line).toBeHidden();
        } finally {
          await page.request.delete(`/api/devices/${id}`);
        }
      });
    }
  });
}
