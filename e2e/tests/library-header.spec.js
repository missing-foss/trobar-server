// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { trackFetches, settled } = require("../support/settle");

// The Library's header line: its title and counts on the left, Rescan and
// Full rescan on the right, above both the artist column and the detail
// panel. The artist column keeps only its search and, under it, its sort.

const LIST = [
  { artist: "Muse", track_count: 40, album_count: 4 },
  { artist: "Björk", track_count: 30, album_count: 3 },
  { artist: "Air", track_count: 10, album_count: 1 },
];

test.beforeEach(async ({ page }) => {
  await trackFetches(page);
  await page.goto("/#/library");
  await settled(page);
  await page.evaluate((list) => { window.Alpine.$data(document.querySelector("[x-data]")).artists = list; }, LIST);
});

test("the header counts artists, albums and tracks, and stays the library's during a search", async ({ page }) => {
  const counts = page.locator("[data-library-header] [data-library-counts]");
  await expect(counts).toHaveText("3 artists · 8 albums · 80 tracks");
  await page.getByPlaceholder("Search for an artist or album…").fill("mu");
  await expect(page.locator("button", { hasText: "Björk" })).toHaveCount(0); // the list did follow
  await expect(counts).toHaveText("3 artists · 8 albums · 80 tracks");
});

test("Rescan and Full rescan are in the header, above both columns", async ({ page }) => {
  const header = page.locator("[data-library-header]");
  await expect(header.getByRole("button", { name: "Rescan", exact: true })).toBeVisible();
  await expect(header.getByRole("button", { name: "Full rescan" })).toBeVisible();
  const headerBox = await header.boundingBox();
  const searchBox = await page.getByPlaceholder("Search for an artist or album…").boundingBox();
  expect(headerBox && searchBox && headerBox.y + headerBox.height <= searchBox.y).toBe(true);
});

test("the sort sits under the full-width search field", async ({ page }) => {
  const search = await page.getByPlaceholder("Search for an artist or album…").boundingBox();
  const sort = await page.locator("[data-artist-sort]").boundingBox();
  expect(search && sort && sort.y >= search.y + search.height).toBe(true);
});
