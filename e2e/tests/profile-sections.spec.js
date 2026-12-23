// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");

// Profile > Accounts is grouped into collapsible sections, like
// Administration's. What needs a browser: that a first visit opens only the
// sections carrying a warning, that a warning arriving later opens its
// section too, and that the open/closed state is kept per user on the
// server, so it follows the person to another browser.
//
// Each test signs in as a user of its own: the shared session's user is
// used by specs running beside this one, and some of them open sections.

const SECTIONS = ["signin", "streaming", "scrobblers", "plays"];
const PASSWORD = "e2e-password-not-a-secret";

const header = (page, id) => page.locator(`[data-profile-section="${id}"] h2 button`);
const body = (page, id) => page.locator(`#profile-section-${id}`);

async function signIn(browser, username) {
  const context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  const login = await context.request.post("/login", { form: { username, password: PASSWORD } });
  expect(new URL(login.url()).pathname).not.toBe("/login");
  return context;
}

async function gotoAccount(page) {
  await page.goto("/#/profile");
  await page.waitForFunction(
    () => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(async () => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("profile");
    d.setSubTab("profile", "account");
    await d.loadProfile();
  });
  await expect(header(page, "signin")).toBeVisible();
}

// The real profile, with a Tidal link that needs reconnecting.
async function withTidalWarning(page) {
  await page.route("**/api/profile", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    const resp = await route.fetch();
    const json = await resp.json();
    await route.fulfill({
      response: resp,
      json: { ...json, tidal_connected: true, tidal_display_name: "Alice", tidal_needs_reconnect: true },
    });
  });
}

async function stored(page) {
  return page.evaluate(async () => (await (await fetch("/api/profile")).json()).profile_sections);
}

test.describe("Profile sections", () => {
  let user;
  let context;
  test.beforeEach(async ({ request, browser }) => {
    const username = `sections-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const resp = await request.post("/api/admin/users", { data: { username, password: PASSWORD } });
    expect(resp.ok()).toBeTruthy();
    user = (await resp.json()).find((u) => u.username === username);
    context = await signIn(browser, username);
  });
  test.afterEach(async ({ request }) => {
    if (context) await context.close();
    if (user) await request.delete(`/api/admin/users/${user.id}`);
  });

  test("a first visit opens only the sections with a warning", async () => {
    const page = await context.newPage();
    await withTidalWarning(page);
    await gotoAccount(page);
    await expect(body(page, "streaming")).toBeVisible();
    await expect(header(page, "streaming")).toHaveAttribute("aria-expanded", "true");
    for (const id of ["signin", "scrobblers", "plays"]) {
      await expect(body(page, id)).toBeHidden();
      await expect(header(page, id)).toHaveAttribute("aria-expanded", "false");
    }
    // A warning that arrives after the page opens its section as well.
    await page.evaluate(() => {
      const d = window.Alpine.$data(document.querySelector("[x-data]"));
      d.profile = { ...d.profile, lastfm_session_state: "unreadable" };
    });
    await expect(body(page, "scrobblers")).toBeVisible();
  });

  test("the first change keeps what the page showed, and is stored for this user", async () => {
    const page = await context.newPage();
    await withTidalWarning(page);
    await gotoAccount(page);
    expect(await stored(page)).toBeNull();
    const saved = page.waitForResponse((r) => r.url().endsWith("/api/profile/sections") && r.request().method() === "PATCH");
    await header(page, "plays").click();
    expect((await saved).status()).toBe(200);
    expect(await stored(page)).toEqual({ signin: false, streaming: true, scrobblers: false, plays: true });
  });

  test("the state follows the person to another browser", async ({ browser }) => {
    const page = await context.newPage();
    await gotoAccount(page);
    const saved = page.waitForResponse((r) => r.url().endsWith("/api/profile/sections"));
    await header(page, "scrobblers").click();
    await saved;
    // Another browser: its own context, nothing in its localStorage.
    const other = await signIn(browser, user.username);
    const page2 = await other.newPage();
    await gotoAccount(page2);
    await expect(body(page2, "scrobblers")).toBeVisible();
    for (const id of ["signin", "streaming", "plays"]) await expect(body(page2, id)).toBeHidden();
    await other.close();
  });

  test("two quick clicks are both kept", async () => {
    const page = await context.newPage();
    await gotoAccount(page);
    const first = page.waitForResponse((r) => r.url().endsWith("/api/profile/sections"));
    await header(page, "signin").click();
    await first;
    // Two changes in flight at once, the first held in the page until the
    // second has been answered, so it lands last: both must stay. The page
    // counts the answered requests itself: two responses matched by content
    // could be the same one twice, and the held request still in flight.
    await page.evaluate(() => {
      const real = window.fetch;
      let release;
      const released = new Promise((r) => { release = r; });
      let seen = 0;
      window.sectionsAnswered = 0;
      window.fetch = async (url, init) => {
        if (!String(url).endsWith("/api/profile/sections")) return real(url, init);
        seen += 1;
        if (seen === 1) {
          await released;
          const held = await real(url, init);
          window.sectionsAnswered += 1;
          return held;
        }
        const resp = await real(url, init);
        window.sectionsAnswered += 1;
        release();
        return resp;
      };
    });
    await header(page, "plays").click();
    await header(page, "streaming").click();
    await page.waitForFunction(() => window.sectionsAnswered === 2);
    expect(await stored(page)).toEqual({ signin: true, streaming: true, scrobblers: false, plays: true });
  });

  test("the page with a section open passes axe", async () => {
    const page = await context.newPage();
    await withTidalWarning(page);
    await gotoAccount(page);
    await expect(body(page, "streaming")).toBeVisible();
    const results = await new AxeBuilder({ page }).include("[data-profile-section]").withTags(["wcag2a", "wcag2aa"]).analyze();
    expect(results.violations).toEqual([]);
  });
});
