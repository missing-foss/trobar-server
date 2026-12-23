// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { openProfileSections } = require("../support/profile");
const AxeBuilder = require("../support/axe");
const { trackFetches, settled } = require("../support/settle");

// A member's own Plex account on Profile (plex_member.py): allowed at
// plex.tv, then their Plex playlists sync as theirs. The e2e stack has no
// Plex and no plex.tv, so the profile and the Plex routes are mocked answers.

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const PENDING = {
  // expires is read each time the answer is sent, not once when the file loads.
  state: "pending", get expires() { return new Date(Date.now() + 29.5 * 60_000).toISOString(); },
  url: "https://app.plex.tv/auth#?clientID=e2e&code=e2e-code&context[device][product]=Trobar",
};
const CONNECTED = { state: "connected", connected_at: "2026-12-10T10:00:00+00:00", account: "bob" };
const card = (page) => page.locator('[data-streaming-card="plex"]');

// The page as the server would show it. `answers` replaces a Plex route's
// answer by its last path segment ("connect", "link", "plex" for DELETE);
// `calls` collects each Plex route the page calls.
async function plexProfile(page, link, extra = {}, answers = {}) {
  const calls = [];
  let current = link;
  await page.addInitScript(() => {
    // Connect opens a tab during the click; here it is a stand-in that
    // records where it was sent. It starts with an opener, as a real tab
    // does, so the test sees the page cut it.
    // @ts-ignore
    window.__opened = [];
    window.open = () => {
      const tab = { opener: window, closed: false, location: { href: "" }, close() { this.closed = true; } };
      // @ts-ignore
      window.__opened.push(tab);
      // @ts-ignore
      return tab;
    };
  });
  await page.route("**/api/profile", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), plex_available: true,
      plex_link: current, plex_playlists_owned: 4, ...extra } });
  });
  await page.route("**/api/profile/plex**", async (route) => {
    const req = route.request();
    const name = new URL(req.url()).pathname.split("/").pop();
    calls.push({ name, method: req.method() });
    const answer = answers[name];
    if (typeof answer === "function") return answer(route);
    if (answer) return route.fulfill(answer);
    if (name === "plex" && req.method() === "DELETE") {
      current = { state: "none" };
      const profile = await (await page.request.get("/api/profile")).json();
      return route.fulfill({ json: { ...profile, plex_available: true, plex_link: current, plex_playlists_owned: 0, ...extra } });
    }
    return route.fulfill({ json: name === "connect" ? PENDING : current });
  });
  await trackFetches(page);
  await page.goto("/#/home");
  await settled(page);
  await page.evaluate(() => window.Alpine.$data(document.body).goToTab("profile"));
  await page.getByRole("button", { name: "Accounts", exact: true }).click();
  await openProfileSections(page);
  return calls;
}

async function scan(page, mode) {
  await page.evaluate((m) => document.documentElement.setAttribute("data-theme", m), mode);
  const results = await new AxeBuilder({ page }).include('[data-profile-section="streaming"]').withTags(WCAG).analyze();
  expect(results.violations.map((r) => `${r.id} x${r.nodes.length}: ${r.nodes.map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
}

test.describe("Plex on Profile", () => {
  test("not offered when the library source isn't Plex", async ({ page }) => {
    await plexProfile(page, { state: "none" }, { plex_available: false });
    await expect(card(page)).toBeHidden();
    const add = page.locator("[data-streaming-add]");
    if (await add.isVisible()) {
      await add.click();
      await expect(page.locator("[data-streaming-add-dialog]").getByRole("button", { name: /^Plex/ })).toHaveCount(0);
    }
  });

  test("Add a streaming account → Plex asks plex.tv and opens it, and the card waits", async ({ page }) => {
    const calls = await plexProfile(page, { state: "none" });
    await expect(card(page)).toBeHidden();
    await page.locator("[data-streaming-add]").click();
    await page.locator("[data-streaming-add-dialog]").getByRole("button", { name: /^Plex/ }).click();
    await expect(page.getByTestId("plex-member-waiting")).toBeVisible();
    expect(calls.filter((c) => c.name === "connect")).toEqual([{ name: "connect", method: "POST" }]);
    // @ts-ignore
    expect(await page.evaluate(() => window.__opened.map((t) => t.location.href))).toEqual([PENDING.url]);
    expect(await page.evaluate(() => window.__opened.map((t) => t.opener))).toEqual([null]);
    await expect(card(page).locator("[data-plex-member-status]")).toHaveText("Waiting for your approval at plex.tv");
    await expect(page.getByTestId("plex-member-waiting")).toContainText(/The request expires at .* \(in 30 minutes\)\./);
    await expect(card(page).getByRole("link", { name: "Open plex.tv again" })).toHaveAttribute("href", PENDING.url);
  });

  test("a waiting card turns connected by itself", async ({ page }) => {
    let approved = false;
    const calls = await plexProfile(page, PENDING, {}, {
      link: (route) => route.fulfill({ json: approved ? CONNECTED : PENDING }),
    });
    await expect(page.getByTestId("plex-member-waiting")).toBeVisible();
    approved = true;
    await expect(card(page).locator("[data-plex-member-status]")).toHaveText(/^Connected as bob since /, { timeout: 10_000 });
    expect(calls.some((c) => c.name === "link")).toBe(true);
    await expect(page.getByTestId("plex-member-waiting")).toBeHidden();
  });

  test("Cancel drops the request and the card goes", async ({ page }) => {
    const calls = await plexProfile(page, PENDING);
    await card(page).locator("[data-plex-member-cancel]").click();
    await expect(card(page)).toBeHidden();
    expect(calls.filter((c) => c.method === "DELETE")).toHaveLength(1);
  });

  test("connected: who, how many playlists, and Disconnect in the row under the status", async ({ page }) => {
    const calls = await plexProfile(page, CONNECTED);
    await expect(card(page).locator("[data-plex-member-status]")).toHaveText(/^Connected as bob since .*2026$/);
    await expect(card(page)).toContainText("4 of your Plex playlists sync as yours.");
    await expect(page.locator('[data-profile-section="streaming"]')).toContainText("Plex: bob");
    const status = await card(page).locator("[data-plex-member-status]").boundingBox();
    const disconnect = await card(page).locator("[data-plex-member-disconnect]").boundingBox();
    const box = await card(page).boundingBox();
    expect(disconnect.y).toBeGreaterThan(status.y + status.height - 1);
    expect(disconnect.x - box.x).toBeLessThan(40);
    await card(page).locator("[data-plex-member-disconnect]").click();
    await expect(card(page)).toBeHidden();
    expect(calls.filter((c) => c.method === "DELETE")).toHaveLength(1);
  });

  test("connected while the source is no longer Plex: nothing syncs, Disconnect still works", async ({ page }) => {
    await plexProfile(page, CONNECTED, { plex_available: false });
    await expect(card(page).locator("[data-plex-member-paused]")).toBeVisible();
    await expect(card(page).locator("[data-plex-member-connect]")).toBeHidden();
    await expect(card(page).locator("[data-plex-member-disconnect]")).toBeVisible();
  });

  test("ended: says so, offers Connect again and Remove, and the section warns", async ({ page }) => {
    await plexProfile(page, { state: "ended", at: "2026-12-11T10:00:00+00:00" });
    await expect(page.getByTestId("plex-member-ended")).toContainText("Plex no longer accepts Trobar's key for your account.");
    await expect(card(page).locator("[data-plex-member-status]")).toHaveText("Not connected");
    await expect(card(page).locator("[data-plex-member-connect]")).toHaveText("Connect again…");
    await expect(card(page).locator("[data-plex-member-remove]")).toBeVisible();
    await expect(page.locator('[data-profile-section="streaming"] h2')).toContainText("Plex connection ended");
  });

  for (const [state, text] of [
    ["no_server", "has no access to this household's Plex server"],
    ["taken", "already another member's here"],
    ["household", "the Plex account Trobar reads the library with"],
  ]) {
    test(`refused as ${state}: says why, and Remove takes the card away`, async ({ page }) => {
      await plexProfile(page, { state, at: "2026-12-11T10:00:00+00:00" });
      await expect(page.getByTestId("plex-member-refused")).toContainText(text);
      await card(page).locator("[data-plex-member-remove]").click();
      await expect(card(page)).toBeHidden();
    });
  }

  test("a refused Connect shows the server's message and opens nothing", async ({ page }) => {
    await plexProfile(page, { state: "none" }, {}, {
      connect: { status: 502, json: { error: "plex.tv did not answer. Try again in a moment." } },
    });
    await page.locator("[data-streaming-add]").click();
    await page.locator("[data-streaming-add-dialog]").getByRole("button", { name: /^Plex/ }).click();
    await expect(page.getByTestId("plex-member-error")).toHaveText("plex.tv did not answer. Try again in a moment.");
    await expect(card(page).locator("[data-plex-member-connect]")).toHaveText("Connect your Plex account…");
    // @ts-ignore
    expect(await page.evaluate(() => window.__opened.every((t) => t.closed))).toBe(true);
  });

  for (const mode of ["light", "dark"]) {
    test(`the card passes axe in each state, ${mode}`, async ({ page }) => {
      let link = PENDING;
      await plexProfile(page, PENDING, {}, { link: (route) => route.fulfill({ json: link }) });
      for (const next of [PENDING, CONNECTED, { state: "ended", at: "" }, { state: "taken", at: "" }]) {
        link = next;
        await page.evaluate((l) => window.Alpine.$data(document.body).setPlexMember(l), next);
        await expect(card(page)).toBeVisible();
        await scan(page, mode);
      }
    });
  }
});
