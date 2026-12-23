// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");

// A device holding tracks whose files left the library says so on its card,
// and lists them, read-only, when the note is clicked. Seeding such tracks
// needs a file to leave the server's music folder, which this harness can't
// reach, so the count and the list are served here for a real device; the
// server side has its own tests.

test.describe("tracks no longer on the server", () => {
  /** @type {number[]} */
  const made = [];

  test.afterEach(async ({ request }) => {
    for (const id of made.splice(0)) expect((await request.delete(`/api/devices/${id}`)).status(), `device ${id}`).toBeLessThan(300);
  });

  async function device(request, name, device_type) {
    const resp = await request.post("/api/devices", { data: { name, device_type } });
    expect(resp.ok()).toBeTruthy();
    const d = await resp.json();
    made.push(d.id);
    return d;
  }

  async function serveGone(page, counts, paths) {
    await page.route("**/api/devices", async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      const resp = await route.fetch();
      const rows = (await resp.json()).map((d) => ({ ...d, gone_count: counts[d.id] ?? d.gone_count }));
      await route.fulfill({ response: resp, json: rows });
    });
    await page.route(/\/api\/devices\/\d+\/gone-tracks$/, (route) => {
      const id = Number(route.request().url().match(/devices\/(\d+)\//)[1]);
      return route.fulfill({ json: (paths[id] || []).map((path, i) => ({ track_id: i + 1, path })) });
    });
  }

  async function openDevices(page) {
    await page.goto("/#/home");
    await page.evaluate(async () => {
      const a = window.Alpine.$data(document.querySelector("[x-data]"));
      a.goToTab("devices");
      await a.loadDevices();
    });
  }

  const card = (page, d) => page.locator(`[data-testid="device-card"][data-device-id="${d.id}"]`);

  test("the note shows the count and opens the names on the device", async ({ page, request }) => {
    const phone = await device(request, "gone-phone", "phone");
    const clean = await device(request, "gone-clean", "phone");
    const paths = ["Aphelion/Parallax/01 - Apoapsis.flac", "Corvid Choir/Late Light/07 - Feathers.flac"];
    await serveGone(page, { [phone.id]: 2, [clean.id]: 0 }, { [phone.id]: paths });
    await openDevices(page);

    const note = card(page, phone).getByRole("button", { name: "2 no longer on the server" });
    await expect(note).toBeVisible();
    // getByRole leaves out hidden elements, which the note at 0 is.
    await expect(card(page, clean).getByRole("button", { name: /no longer on the server/ })).toHaveCount(0);

    await note.click();
    const panel = card(page, phone).locator("[data-gone-review]");
    await expect(panel).toBeVisible();
    await expect(panel.locator("li")).toHaveText(paths);
    await expect(panel).toContainText("in the Trobar app");
    // Read-only: closing is the only thing to do in it.
    await expect(panel.getByRole("button")).toHaveText(["Close"]);

    await note.click();
    await expect(panel).toBeHidden();
  });

  test("a watch is told what ends them, since its app can't ask", async ({ page, request }) => {
    const watch = await device(request, "gone-watch", "watch");
    await serveGone(page, { [watch.id]: 1 }, { [watch.id]: ["Aphelion/Parallax/02 - Perihelion.mp3"] });
    await openDevices(page);

    await card(page, watch).getByRole("button", { name: "1 no longer on the server" }).click();
    const panel = card(page, watch).locator("[data-gone-review]");
    await expect(panel.locator("p")).toHaveText(/This watch keeps its copies: its app can't ask about them yet/);
    await expect(panel.locator("li")).toHaveText(["Aphelion/Parallax/02 - Perihelion.mp3"]);
  });

  test("a list that fails to load says so instead of looking empty", async ({ page, request }) => {
    const phone = await device(request, "gone-error", "phone");
    await serveGone(page, { [phone.id]: 3 }, {});
    await page.route(/\/api\/devices\/\d+\/gone-tracks$/, (route) => route.fulfill({ status: 500, json: { error: "boom" } }));
    await openDevices(page);

    await card(page, phone).getByRole("button", { name: "3 no longer on the server" }).click();
    const panel = card(page, phone).locator("[data-gone-review]");
    await expect(panel.getByText("Couldn't load — try again.")).toBeVisible();
    await expect(panel.getByText("Nothing to review.")).toBeHidden();
  });
});
