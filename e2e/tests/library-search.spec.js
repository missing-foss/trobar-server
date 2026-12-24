// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { trackFetches, settled } = require("../support/settle");
const AxeBuilder = require("../support/axe");

// The library search folds the query and each artist name the same way before
// comparing: a keyboard types U+002D and plain letters, while tags written by
// MusicBrainz carry U+2010 HYPHEN and the accents.

const ARTISTS = [
  { artist: "‐M‐", track_count: 60, album_count: 5 }, // ‐M‐, U+2010 on both sides
  { artist: "Beyoncé", track_count: 20, album_count: 2 },
  { artist: "Björk", track_count: 30, album_count: 3 },
  { artist: "Beyonce Tribute Band", track_count: 5, album_count: 1 },
  { artist: "Jean–Michel Jarre", track_count: 12, album_count: 1 }, // en dash
  { artist: "Muse", track_count: 40, album_count: 4 },
];

/** The artists the library list shows for [query], by name as displayed. */
function search(page, query) {
  return page.evaluate(([artists, q]) => {
    const app = window.Alpine.$data(document.querySelector("[x-data]"));
    app.artists = artists;
    app.artistSearch = q;
    return app.filteredArtists().map((a) => a.artist);
  }, [ARTISTS, query]);
}

test.describe("library search folds dashes and accents", () => {
  test.beforeEach(async ({ page }) => {
    await page.goto("/");
    await page.waitForFunction(() => window.Alpine && window.Alpine.$data(document.querySelector("[x-data]")));
  });

  test("a typed hyphen finds a name written with U+2010", async ({ page }) => {
    expect(await search(page, "-m-")).toEqual(["‐M‐"]);
    expect(await search(page, "-M-")).toEqual(["‐M‐"]);
  });

  test("an unaccented query finds the accented name, and the other way round", async ({ page }) => {
    expect(await search(page, "beyonce")).toEqual(["Beyoncé", "Beyonce Tribute Band"]);
    expect(await search(page, "beyoncé")).toEqual(["Beyoncé", "Beyonce Tribute Band"]);
    expect(await search(page, "bjork")).toEqual(["Björk"]);
  });

  test("an en dash in the name matches a typed hyphen", async ({ page }) => {
    expect(await search(page, "jean-michel")).toEqual(["Jean–Michel Jarre"]);
  });

  test("the fold does not widen a query into unrelated names", async ({ page }) => {
    expect(await search(page, "m-x")).toEqual([]);
    expect(await search(page, "mus")).toEqual(["Muse"]);
  });

  test("the names are shown as stored, not folded", async ({ page }) => {
    const shown = await search(page, "");
    expect(shown).toContain("‐M‐");
    expect(shown).toContain("Beyoncé");
  });
});

// Album titles are searched too, and the result is still the artist list.
const WITH_ALBUMS = [
  { artist: "Muse", track_count: 40, album_count: 2, albums: ["Absolution", "Origin of Symmetry"] },
  { artist: "Björk", track_count: 30, album_count: 2, albums: ["Homogenic", "Vespertine"] },
  { artist: "Symmetry Studies", track_count: 8, album_count: 1, albums: ["Études"] },
  // A title that also matches the name: a name hit shows no album line.
  { artist: "Radiohead", track_count: 50, album_count: 2, albums: ["OK Computer", "Radio Silence"] },
];

/** [query]'s result as {artist: the album titles shown under it}. */
function searchWithAlbums(page, query, artists = WITH_ALBUMS) {
  return page.evaluate(([list, q]) => {
    const app = window.Alpine.$data(document.querySelector("[x-data]"));
    app.artists = list;
    app.artistSearch = q;
    return Object.fromEntries(app.filteredArtists().map((a) => [a.artist, app.albumOnlyHits(a)]));
  }, [artists, query]);
}

test.describe("library search matches album titles", () => {
  test.beforeEach(async ({ page }) => {
    await trackFetches(page);
    await page.goto("/");
    await page.waitForFunction(() => window.Alpine && window.Alpine.$data(document.querySelector("[x-data]")));
  });

  test("an artist-name hit lists the artist, with no album line", async ({ page }) => {
    expect(await searchWithAlbums(page, "radio")).toEqual({ Radiohead: [] });
  });

  test("an album-only hit lists the artist, with the matching titles", async ({ page }) => {
    expect(await searchWithAlbums(page, "vesper")).toEqual({ "Björk": ["Vespertine"] });
    // Folded like the names: an unaccented query finds an accented title.
    expect(await searchWithAlbums(page, "etudes")).toEqual({ "Symmetry Studies": ["Études"] });
  });

  test("one query can match a name for one artist and a title for another", async ({ page }) => {
    // "symmetry" is Symmetry Studies' name and one of Muse's albums.
    expect(await searchWithAlbums(page, "symmetry"))
      .toEqual({ Muse: ["Origin of Symmetry"], "Symmetry Studies": [] });
  });

  test("an older server's rows, without albums, match on the name alone", async ({ page }) => {
    const older = WITH_ALBUMS.map(({ albums, ...rest }) => rest);
    expect(await searchWithAlbums(page, "vesper", older)).toEqual({});
    expect(await searchWithAlbums(page, "muse", older)).toEqual({ Muse: [] });
  });

  test("the list shows the matching album under the artist's name", async ({ page }) => {
    await page.goto("/#/library");
    await page.evaluate(() => window.Alpine.$data(document.querySelector("[x-data]")).goToTab("library"));
    await settled(page); // the tab's own artist load settles before the rows are replaced
    await page.evaluate((list) => {
      const app = window.Alpine.$data(document.querySelector("[x-data]"));
      app.artists = list;
      app.artistSearch = "vesper";
    }, WITH_ALBUMS);
    const row = page.locator("button", { hasText: "Björk" });
    await expect(row).toHaveCount(1);
    await expect(row).toContainText("Vespertine");
  });
});


// An artist found by an album's title opens with that album in view and marked.
test.describe("opening an artist found by an album", () => {
  const ALBUMS = Array.from({ length: 40 }, (_, i) => ({ album: "Album " + String(i + 1).padStart(2, "0"), track_count: 9, year: 2000 }));
  const FOUND = "Album 35";

  async function open(page, query, mode) {
    await trackFetches(page);
    await page.route("**/api/library/artists*", (r) => r.fulfill({ json: [
      { artist: "Cassia Wren", track_count: 360, album_count: 40, albums: ALBUMS.map((a) => a.album) }] }));
    await page.route("**/api/library/albums?*", (r) => r.fulfill({ json: ALBUMS }));
    await page.goto("/#/library");
    await settled(page);
    await page.evaluate((m) => { window.Alpine.$data(document.querySelector("[x-data]")).profile.cover_view_mode = m; }, mode);
    await page.getByPlaceholder("Search for an artist or album…").fill(query);
    await page.locator("button", { hasText: "Cassia Wren" }).first().click();
    await expect(page.getByRole("button", { name: /Album 01/ }).filter({ visible: true })).toHaveCount(1);
  }

  for (const mode of ["list", "grid"]) {
    test(`the album is marked and in view, ${mode}`, async ({ page }) => {
      await open(page, "album 35", mode);
      const found = page.locator("[data-album-found]").filter({ visible: true });
      await expect(found).toHaveCount(1);
      await expect(found).toContainText(FOUND);
      const axe = await new AxeBuilder({ page }).include("[data-album-found]").withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(axe.violations.map((v) => v.id)).toEqual([]);
      await expect(found).toBeInViewport({ ratio: 1 });
    });
  }

  test("similar artists arriving late don't push it out of view", async ({ page }) => {
    let release = () => {};
    const held = new Promise((r) => { release = () => r(undefined); });
    await page.route("**/api/library/similar-artists?*", async (r) => {
      await held;
      await r.fulfill({ json: { source: "listenbrainz", artists: Array.from({ length: 60 }, (_, i) => "Similar artist number " + i) } });
    });
    await open(page, "album 35", "list");
    const found = page.locator("[data-album-found]").filter({ visible: true });
    await expect(found).toBeInViewport({ ratio: 1 });
    release();
    await expect(page.getByText("Similar artist number 59")).toHaveCount(1);
    await expect(found).toBeInViewport({ ratio: 1 });
  });

  test("similar artists arriving late don't bring back someone who scrolled away", async ({ page }) => {
    let release = () => {};
    const held = new Promise((r) => { release = () => r(undefined); });
    await page.route("**/api/library/similar-artists?*", async (r) => {
      await held;
      await r.fulfill({ json: { source: "listenbrainz", artists: ["Driftglass"] } });
    });
    await open(page, "album 35", "list");
    const found = page.locator("[data-album-found]").filter({ visible: true });
    await expect(found).toBeInViewport({ ratio: 1 });
    await page.evaluate(() => window.scrollTo(0, 0));
    await expect(found).not.toBeInViewport();
    release();
    await expect(page.getByRole("button", { name: "Driftglass" })).toBeVisible();
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(r)))));
    await expect(found).not.toBeInViewport();
  });

  test("an artist found by name opens at the top, nothing marked", async ({ page }) => {
    await open(page, "cassia", "list");
    await expect(page.locator("[data-album-found]")).toHaveCount(0);
    await expect(page.getByRole("button", { name: /Album 01/ }).filter({ visible: true })).toBeInViewport();
  });

  test("the mark goes when another way leads to the artist", async ({ page }) => {
    await open(page, "album 35", "list");
    await expect(page.locator("[data-album-found]").filter({ visible: true })).toHaveCount(1);
    await page.evaluate(() => window.Alpine.$data(document.querySelector("[x-data]")).selectArtist("Cassia Wren"));
    await expect(page.locator("[data-album-found]")).toHaveCount(0);
  });
});


// The filtered list is remembered for the last list, query and sort: the page
// reads it three times per render. A remembered list must never be a stale
// one, so the rendered list is checked after each input changes.
test.describe("the filtered artist list is remembered, never stale", () => {
  const LIST = [
    { artist: "Muse", track_count: 40, album_count: 4 },
    { artist: "Björk", track_count: 30, album_count: 3 },
    { artist: "Air", track_count: 10, album_count: 6 },
  ];
  const rows = (page) => page.locator("button span.truncate:not(.text-xs)").filter({ hasText: /^(Muse|Björk|Air|Bonobo)$/ });

  test.beforeEach(async ({ page }) => {
    await trackFetches(page);
    await page.goto("/#/library");
    await settled(page);
    await page.evaluate((list) => { window.Alpine.$data(document.querySelector("[x-data]")).artists = list; }, LIST);
  });

  test("the same inputs give the same list without filtering again", async ({ page }) => {
    const same = await page.evaluate(() => {
      const app = window.Alpine.$data(document.querySelector("[x-data]"));
      return app.filteredArtists() === app.filteredArtists();
    });
    expect(same).toBe(true);
  });

  test("typing, sorting and a new list each show at once", async ({ page }) => {
    await expect(rows(page)).toHaveText(["Air", "Björk", "Muse"]);
    await page.getByPlaceholder("Search for an artist or album…").fill("mu");
    await expect(rows(page)).toHaveText(["Muse"]);
    await page.getByPlaceholder("Search for an artist or album…").fill("");
    await page.getByRole("button", { name: "Sort: name" }).click();
    await expect(rows(page)).toHaveText(["Air", "Muse", "Björk"]);
    await page.evaluate(() => {
      const app = window.Alpine.$data(document.querySelector("[x-data]"));
      app.artists = [...app.artists, { artist: "Bonobo", track_count: 9, album_count: 9 }];
    });
    await expect(rows(page)).toHaveText(["Bonobo", "Air", "Muse", "Björk"]);
  });
});
