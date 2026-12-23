// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");

// A device card's header keeps its text readable at every window width. Its
// text column (name, type, last seen, sync) once shrank to one word per line
// between the width where the card stacks and the width its controls need,
// and the words ran under the controls. Here two cards are measured from a
// phone's width to a wide screen, in English and in French (the longer
// strings).

const WIDTHS = [...new Set([
  ...Array.from({ length: 28 }, (_, i) => 360 + i * 40), // 360 .. 1440
  639, 640, 641, 767, 768, 769, 1023, 1024, 1025,
])].sort((a, b) => a - b);
// Below this a line such as « Lecteur audio dédié · Vu il y a 2 minutes »
// breaks after nearly every word.
const MIN_TEXT_PX = 200;

// Two cards, both registered by the test. The crowded one is someone else's,
// with a transcoding chip, the Hidizs badge and both amber notices: its
// controls never fit beside the text. The quiet one is the user's own, with a
// long name and two chips and no notices: its controls do fit beside the text,
// so its name line is the one that gets tight. Two devices also show
// "Replaces a device…".
const CROWDED = "Kitchen shelf player";
const QUIET = "Alice's long-distance walking player";
// Two minutes ago, as the server writes it (SQLite's datetime('now'), UTC).
const twoMinutesAgo = () => new Date(Date.now() - 120_000).toISOString().slice(0, 19).replace("T", " ");
async function dress(page, crowded, quiet) {
  await page.route("**/api/devices", async (r) => {
    if (r.request().method() !== "GET") return r.fallback();
    const res = await r.fetch();
    const list = (await res.json()).map((d) => {
      const common = { transcode_format: "mp3_320", player_profile: "hidizs", last_seen_at: twoMinutesAgo() };
      if (d.id === crowded.id) return { ...d, ...common, is_own: 0, owner_username: "bob", unknown_track_count: 3, gone_count: 2 };
      if (d.id === quiet.id) return { ...d, ...common, is_own: 1, unknown_track_count: 0, gone_count: 0 };
      return d;
    });
    return r.fulfill({ response: res, json: list });
  });
}

/** At the current width: what is wrong with the card's header, as text. */
function measureHeader(card, minText) {
  const text = card.querySelector("[data-device-card-text]");
  const controls = card.querySelector("[data-device-card-controls]");
  const box = text.getBoundingClientRect();
  const row = text.parentElement.getBoundingClientRect();
  const out = [];
  // Every visible fragment of text in the column, as the browser laid it out.
  const words = [];
  const walk = document.createTreeWalker(text, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    if (!n.textContent.trim() || !n.parentElement.getClientRects().length) continue;
    const range = document.createRange();
    range.selectNodeContents(n);
    for (const r of range.getClientRects()) if (r.width > 0) words.push({ r, s: n.textContent.trim() });
  }
  if (!words.length) out.push("no text measured in the text column");
  const pieces = [...controls.querySelectorAll("button, input, select, label, span")]
    .filter((el) => el.getClientRects().length)
    .map((el) => ({ r: el.getBoundingClientRect(), s: (el.textContent || el.getAttribute("aria-label") || el.tagName).trim() }))
    .filter((p) => p.r.width > 0 && p.r.height > 0);
  const hit = (a, b) => a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1;
  for (const w of words) {
    const p = pieces.find((q) => hit(w.r, q.r));
    if (p) out.push(`"${w.s}" overlaps "${p.s}"`);
  }
  for (const w of words) if (w.r.right > box.right + 1) out.push(`"${w.s}" runs past the text column`);
  if (box.width < Math.min(minText, row.width) - 1) {
    out.push(`text column ${Math.round(box.width)} px wide in a ${Math.round(row.width)} px row`);
  }
  return [...new Set(out)].slice(0, 4);
}

for (const locale of ["en-GB", "fr-FR"]) {
  test.describe(locale, () => {
    test.use({ locale, extraHTTPHeaders: { "Accept-Language": locale }, viewport: { width: 1280, height: 900 } });

    test(`the card's text stays readable at every width (${locale})`, async ({ page }) => {
      // Each width lays out the whole device list again, and in the full
      // suite the shared instance holds every other spec's devices too.
      test.setTimeout(120_000);
      const ids = [];
      try {
        for (const name of [CROWDED, QUIET]) {
          const res = await page.request.post("/api/devices", { data: { name, device_type: "dap" } });
          expect(res.ok()).toBeTruthy();
          ids.push((await res.json()).id);
        }
        await dress(page, { id: ids[0] }, { id: ids[1] });
        await page.goto("/#/devices");
        // By id: other cards list these names in a hidden picker.
        const cards = ids.map((id) => page.locator(`[data-testid="device-card"][data-device-id="${id}"]`));
        await expect(cards[0].locator('span[x-text="d.name"]')).toHaveText(CROWDED);
        await expect(cards[1].locator('span[x-text="d.name"]')).toHaveText(QUIET);
        // Everything that crowds each header is there before it is measured:
        // two notices, Edit, Re-pair, Replaces, Remove from my list, Delete;
        // on the user's own card, Edit, Re-pair, Replaces and Delete.
        await expect(cards[0].locator("[data-device-card-controls] button:visible")).toHaveCount(7);
        await expect(cards[1].locator("[data-device-card-controls] button:visible")).toHaveCount(4);
        for (const c of cards) await expect(c.locator("[data-player-profile-badge]")).toBeVisible();
        const seen = locale === "fr-FR" ? /il y a 2 minutes/ : /2 minutes ago/;
        for (const c of cards) await expect(c.locator("[data-device-card-text]")).toContainText(seen);
        const found = [];
        for (const width of WIDTHS) {
          await page.setViewportSize({ width, height: 900 });
          await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
          for (const [i, c] of cards.entries()) {
            const wrong = await c.evaluate(measureHeader, MIN_TEXT_PX);
            if (wrong.length) found.push(`${width} px, ${i ? "quiet" : "crowded"} card: ${wrong.join("; ")}`);
          }
        }
        expect(found).toEqual([]);
      } finally {
        for (const id of ids) await page.request.delete(`/api/devices/${id}`);
      }
    });
  });
}
