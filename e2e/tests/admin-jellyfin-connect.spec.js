// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");

// Administration > Configuration > Library source, Jellyfin: Quick Connect
// and each state of the link. The e2e instance has no Jellyfin server, so the
// Jellyfin routes are answered here; everything the page does with those
// answers is the page's own code. Nothing is saved.

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const URL_TYPED = "http://jellyfin.example:8096";

const CONNECTED = { state: "connected", connected_at: "2026-12-11T10:00:00Z", account: "alice" };
// Made per test: a worker can start a test long after loading this file.
const pending = () => ({ state: "pending", code: "418093", expires: new Date(Date.now() + 10 * 60_000).toISOString() });

// The page as the server would show it with this link state. `calls` collects
// each Jellyfin route the page calls, with its body.
async function jellyfinPage(page, link, answers = {}) {
  const calls = [];
  await page.route("**/api/admin/config", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    const config = await response.json();
    // `answers.apiKey`, when given, says what the server holds as the pasted
    // key at the moment of each read.
    const apiKey = answers.apiKey ? answers.apiKey() : "";
    await route.fulfill({
      response,
      json: { ...config, provider: "jellyfin", jellyfin_url: URL_TYPED, jellyfin_api_key: apiKey,
              jellyfin_username: apiKey ? "alice" : "", jellyfin_link: link },
    });
  });
  await page.route("**/api/provider/status", (route) =>
    route.fulfill({ json: { provider: "jellyfin", state: answers.providerState || "paired" } }));
  await page.route("**/api/admin/jellyfin/**", async (route) => {
    const req = route.request();
    const name = new URL(req.url()).pathname.split("/").pop();
    calls.push({ name, method: req.method(), body: req.postDataJSON() });
    const answer = answers[name];
    if (typeof answer === "function") return answer(route);
    return route.fulfill(answer || { json: link });
  });
  await page.goto("/#/admin");
  await page.waitForFunction(
    () => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(async () => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("admin");
    d.setSubTab("admin", "config");
    await Promise.all([d.loadAdminConfig(), d.loadProviderStatus()]);
    d.setAllSections("config", false);
    d.toggleSection("config", "library");
  });
  await expect(page.getByTestId("jellyfin-source")).toBeVisible();
  return calls;
}

async function scan(page, mode) {
  await page.evaluate((m) => document.documentElement.setAttribute("data-theme", m), mode);
  const results = await new AxeBuilder({ page }).include("#cfg-section-library").withTags(WCAG).analyze();
  expect(results.violations.map((r) => `${r.id} x${r.nodes.length}: ${r.nodes.map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
}

test.describe("Jellyfin Quick Connect", () => {
  // A config read the page starts after the last check can still be in
  // flight through a route here when the test ends: let it go.
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("not connected: Connect shows the code, and the page follows the approval", async ({ page }) => {
    let approved = false;
    const calls = await jellyfinPage(page, { state: "none" }, {
      connect: { json: pending() },
      link: (route) => route.fulfill({ json: approved ? CONNECTED : pending() }),
    });
    const connect = page.locator("#cfg-jellyfin-connect");
    await expect(connect).toHaveText("Connect with Quick Connect…");
    await expect(page.getByTestId("jellyfin-paste")).toHaveJSProperty("open", false);
    await connect.click();
    const waiting = page.getByTestId("jellyfin-waiting");
    await expect(waiting).toBeVisible();
    await expect(page.getByTestId("jellyfin-code")).toHaveText("418 093");
    await expect(waiting).toContainText("(in 10 minutes)");
    await expect(waiting.getByRole("link", { name: "Open Jellyfin's Quick Connect page" }))
      .toHaveAttribute("href", URL_TYPED + "/web/#/quickconnect");
    expect(calls.find((c) => c.name === "connect").body).toEqual({ url: URL_TYPED });
    await expect(page.getByTestId("source-link-status")).toHaveText("Waiting for you to approve the code");
    await expect(page.getByTestId("jellyfin-paste")).toBeHidden();
    approved = true;
    await expect(page.getByTestId("jellyfin-disconnect")).toBeVisible({ timeout: 10_000 });
    await expect(page.getByTestId("source-link-status")).toHaveText(/^Connected on .*2026 as alice$/);
    await expect(connect).toBeHidden();
  });

  test("Quick Connect off on the server: the amber notice, and no error line", async ({ page }) => {
    await jellyfinPage(page, { state: "none" }, {
      connect: { status: 409, json: { error: "quick_connect_off", state: "none" } },
    });
    await page.locator("#cfg-jellyfin-connect").click();
    await expect(page.getByTestId("jellyfin-qc-off")).toContainText("Enable Quick Connect");
    await expect(page.getByTestId("jellyfin-error")).toBeHidden();
    await expect(page.getByTestId("jellyfin-waiting")).toBeHidden();
  });

  test("a refused Connect shows why", async ({ page }) => {
    await jellyfinPage(page, { state: "none" }, {
      connect: { status: 502, json: { error: "Jellyfin did not answer at this URL. Check it and try again." } },
    });
    await page.locator("#cfg-jellyfin-connect").click();
    await expect(page.getByTestId("jellyfin-error")).toHaveText("Jellyfin did not answer at this URL. Check it and try again.");
    await expect(page.getByTestId("jellyfin-qc-off")).toBeHidden();
  });

  test("waiting: Cancel forgets the code and Connect comes back", async ({ page }) => {
    const calls = await jellyfinPage(page, pending(), { disconnect: { json: { state: "none" } } });
    await page.getByTestId("jellyfin-cancel").click();
    await expect(page.locator("#cfg-jellyfin-connect")).toBeVisible();
    expect(calls.filter((c) => c.name !== "link").map((c) => `${c.method} ${c.name}`)).toEqual(["POST disconnect"]);
  });

  test("connected: who, the device note, members off, and Disconnect", async ({ page }) => {
    const calls = await jellyfinPage(page, CONNECTED, { disconnect: { json: { state: "none" } } });
    await expect(page.locator("#cfg-jellyfin-connect")).toBeHidden();
    await expect(page.getByTestId("jellyfin-source"))
      .toContainText("Trobar shows as a device of alice under Dashboard › Devices.");
    await expect(page.getByTestId("jellyfin-members-off")).toBeVisible();
    await expect(page.getByText("Map Trobar users to Jellyfin accounts")).toBeHidden();
    await page.getByTestId("jellyfin-disconnect").click();
    await expect(page.locator("#cfg-jellyfin-connect")).toBeVisible();
    expect(calls.map((c) => `${c.method} ${c.name}`)).toEqual(["POST disconnect"]);
    await expect(page.getByText("Map Trobar users to Jellyfin accounts")).toBeVisible();
  });

  test("connected but the server does not answer: the plain state is shown, not 'Connected'", async ({ page }) => {
    await jellyfinPage(page, CONNECTED, { providerState: "disconnected" });
    await expect(page.getByTestId("jellyfin-disconnect")).toBeVisible();
    await expect(page.getByTestId("source-link-status")).toBeHidden();
  });

  test("ended: the red notice, Connect again, and the paste field stays closed", async ({ page }) => {
    await jellyfinPage(page, { state: "ended", at: "2026-12-11T10:00:00Z" });
    await expect(page.getByTestId("jellyfin-ended")).toBeVisible();
    await expect(page.locator("#cfg-jellyfin-connect")).toHaveText("Connect again…");
    await expect(page.getByTestId("jellyfin-paste")).toHaveJSProperty("open", false);
  });

  test("a pasted key: the paste field is open and Connect is offered", async ({ page }) => {
    await jellyfinPage(page, { state: "pasted" }, { apiKey: () => "pasted-e2e-key" });
    await expect(page.getByTestId("jellyfin-paste")).toHaveJSProperty("open", true);
    await expect(page.locator("#cfg-jellyfin-api-key")).toHaveValue("pasted-e2e-key");
    await expect(page.locator("#cfg-jellyfin-connect")).toHaveText("Connect with Quick Connect…");
    await expect(page.getByText("Map Trobar users to Jellyfin accounts")).toBeVisible();
  });

  test("a pasted key, then Connect: a later Save does not send the old key back", async ({ page }) => {
    // Connecting replaces the pasted key on the server. If the form kept the
    // old one, the next Save of any setting would PUT it, and the server
    // would take it as a new paste and drop the connection.
    let approved = false;
    await jellyfinPage(page, { state: "pasted" }, {
      apiKey: () => (approved ? "" : "pasted-e2e-key"),
      connect: { json: pending() },
      link: (route) => route.fulfill({ json: approved ? CONNECTED : pending() }),
    });
    await expect(page.locator("#cfg-jellyfin-api-key")).toHaveValue("pasted-e2e-key");
    await page.locator("#cfg-jellyfin-connect").click();
    await expect(page.getByTestId("jellyfin-waiting")).toBeVisible();
    approved = true;
    await expect(page.getByTestId("jellyfin-disconnect")).toBeVisible({ timeout: 10_000 });
    const put = [];
    await page.route("**/api/admin/config", async (route) => {
      if (route.request().method() !== "PUT") return route.fallback();
      const body = route.request().postDataJSON();
      put.push(body);
      await route.fulfill({ json: { ...body, jellyfin_link: CONNECTED } });
    });
    // Disconnect shows as soon as the link reads connected, and the form
    // takes the cleared key from a configuration read that follows it.
    // Save once that read has landed, as a person would: saving before it
    // tests the race, not the form.
    await expect(page.locator("#cfg-jellyfin-api-key")).toHaveValue("");
    await page.locator("#admin-config-form").evaluate((f) => f.requestSubmit());
    await expect.poll(() => put.length).toBe(1);
    expect(put[0].jellyfin_api_key ?? "").toBe("");
  });

  // One scan per test: each state in one theme.
  test("accessibility: waiting, light", async ({ page }) => {
    await jellyfinPage(page, pending());
    await expect(page.getByTestId("jellyfin-waiting")).toBeVisible();
    await scan(page, "light");
  });

  test("accessibility: connected, dark", async ({ page }) => {
    await jellyfinPage(page, CONNECTED);
    await expect(page.getByTestId("jellyfin-disconnect")).toBeVisible();
    await scan(page, "dark");
  });

  test("accessibility: ended, dark", async ({ page }) => {
    await jellyfinPage(page, { state: "ended", at: "2026-12-11T10:00:00Z" });
    await expect(page.getByTestId("jellyfin-ended")).toBeVisible();
    await scan(page, "dark");
  });

  test("accessibility: Quick Connect off, light", async ({ page }) => {
    await jellyfinPage(page, { state: "none" }, {
      connect: { status: 409, json: { error: "quick_connect_off", state: "none" } },
    });
    await page.locator("#cfg-jellyfin-connect").click();
    await expect(page.getByTestId("jellyfin-qc-off")).toBeVisible();
    await scan(page, "light");
  });
});
