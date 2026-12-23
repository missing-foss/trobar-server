// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");

// Administration > Configuration > Library source, Plex: the Connect button
// and each state of the link. The e2e instance has no Plex server and no
// plex.tv, so the Plex routes are answered here; everything the page does
// with those answers is the page's own code. Nothing is saved.

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];

const CONNECTED = {
  state: "connected", connected_at: "2026-12-11T10:00:00Z", account: "alice", server_name: "Living room",
};
const PENDING = {
  state: "pending", expires: new Date(Date.now() + 15 * 60_000).toISOString(),
  url: "https://app.plex.tv/auth#?clientID=e2e&code=e2e-code&context[device][product]=Trobar",
};
const CHOOSE = {
  state: "choose", account: "alice", expires: new Date(Date.now() + 30 * 60_000).toISOString(),
  servers: [
    { id: "srv-a", name: "Living room", owned: true, owner: "" },
    { id: "srv-b", name: "Bob's music", owned: false, owner: "bob" },
  ],
};

// The page as the server would show it with this link state. `calls` collects
// each Plex route the page calls, with its body.
async function plexPage(page, link, answers = {}) {
  const calls = [];
  await page.addInitScript(() => {
    // Connect opens a tab during the click; here it is a stand-in that
    // records where it was sent.
    // @ts-ignore
    window.__opened = [];
    window.open = () => {
      const tab = { opener: null, closed: false, location: { href: "" }, close() { this.closed = true; } };
      // @ts-ignore
      window.__opened.push(tab);
      // @ts-ignore
      return tab;
    };
  });
  await page.route("**/api/admin/config", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    const config = await response.json();
    // `answers.plexToken`, when given, says what the server holds as the
    // pasted token at the moment of each read.
    const plexToken = answers.plexToken ? answers.plexToken() : "";
    await route.fulfill({ response, json: { ...config, provider: "plex", plex_url: "http://plex.example:32400", plex_token: plexToken, plex_link: link } });
  });
  await page.route("**/api/provider/status", (route) =>
    route.fulfill({ json: { provider: "plex", state: answers.providerState || "paired" } }));
  await page.route("**/api/admin/plex/**", async (route) => {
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
  await expect(page.getByTestId("plex-source")).toBeVisible();
  return calls;
}

async function scanSection(page, section, mode) {
  await page.evaluate((m) => document.documentElement.setAttribute("data-theme", m), mode);
  const results = await new AxeBuilder({ page }).include(`[data-config-section="${section}"]`).withTags(WCAG).analyze();
  expect(results.violations.map((r) => `${r.id} x${r.nodes.length}: ${r.nodes.map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
}

async function scan(page, mode) {
  await page.evaluate((m) => document.documentElement.setAttribute("data-theme", m), mode);
  const results = await new AxeBuilder({ page }).include("#cfg-section-library").withTags(WCAG).analyze();
  expect(results.violations.map((r) => `${r.id} x${r.nodes.length}: ${r.nodes.map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
}

test.describe("Connect Plex", () => {
  // A config read the page starts after the last check (the state a write
  // sends back reloads it) can still be in flight through a route here when
  // the test ends: let it go rather than fail the test on it.
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("not connected: Connect asks plex.tv, sends the tab there, and the page follows the approval", async ({ page }) => {
    let approved = false;
    const calls = await plexPage(page, { state: "none" }, {
      connect: { json: PENDING },
      link: (route) => route.fulfill({ json: approved ? CONNECTED : PENDING }),
    });
    const connect = page.locator("#cfg-plex-connect");
    await expect(connect).toHaveText("Connect Plex…");
    await expect(page.getByTestId("plex-paste")).toHaveJSProperty("open", false);
    await connect.click();
    await expect(page.getByTestId("plex-waiting")).toBeVisible();
    expect(calls.find((c) => c.name === "connect").body).toEqual({ url: "http://plex.example:32400" });
    // @ts-ignore
    expect(await page.evaluate(() => window.__opened.map((t) => t.location.href))).toEqual([PENDING.url]);
    await expect(page.getByTestId("source-link-status")).toHaveText("Waiting for your approval at plex.tv");
    await expect(page.getByTestId("plex-paste")).toBeHidden();
    approved = true;
    await expect(page.getByTestId("plex-disconnect")).toBeVisible({ timeout: 10_000 });
    await expect(page.getByTestId("source-link-status")).toContainText("as alice, to the Plex server “Living room”");
    await expect(connect).toBeHidden();
  });

  test("a refused Connect shows why, and the tab it opened is closed", async ({ page }) => {
    await plexPage(page, { state: "none" }, {
      connect: { status: 502, json: { error: "plex.tv did not answer. Try again in a moment." } },
    });
    await page.locator("#cfg-plex-connect").click();
    await expect(page.getByTestId("plex-error")).toHaveText("plex.tv did not answer. Try again in a moment.");
    // @ts-ignore
    expect(await page.evaluate(() => window.__opened.map((t) => t.closed))).toEqual([true]);
    await expect(page.getByTestId("plex-waiting")).toBeHidden();
  });

  test("several servers and none at the URL: the admin picks one", async ({ page }) => {
    const calls = await plexPage(page, CHOOSE, { choose: { json: CONNECTED } });
    const choose = page.getByTestId("plex-choose");
    await expect(choose).toBeVisible();
    await expect(choose).toContainText("shared with you by bob");
    await expect(page.getByTestId("source-link-status")).toHaveText("Allowed at plex.tv as alice: which server?");
    await choose.getByRole("radio", { name: /Bob's music/ }).check();
    await page.getByTestId("plex-use-server").click();
    await expect(page.getByTestId("plex-disconnect")).toBeVisible();
    expect(calls.find((c) => c.name === "choose").body).toEqual({ server: "srv-b" });
  });

  test("an expired choice says so and shows the state the server sends back", async ({ page }) => {
    await plexPage(page, CHOOSE, {
      choose: { status: 409, json: { error: "That choice has expired. Connect again.", state: "none" } },
    });
    await page.getByTestId("plex-use-server").click();
    await expect(page.getByTestId("plex-error")).toHaveText("That choice has expired. Connect again.");
    await expect(page.getByTestId("plex-choose")).toBeHidden();
    await expect(page.locator("#cfg-plex-connect")).toHaveText("Connect Plex…");
  });

  test("connected: Disconnect forgets the key and Connect comes back", async ({ page }) => {
    const calls = await plexPage(page, CONNECTED, { disconnect: { json: { state: "none" } } });
    await expect(page.locator("#cfg-plex-connect")).toBeHidden();
    await page.getByTestId("plex-disconnect").click();
    await expect(page.locator("#cfg-plex-connect")).toBeVisible();
    expect(calls.map((c) => `${c.method} ${c.name}`)).toEqual(["POST disconnect"]);
  });

  test("connected but the server does not answer: the plain state is shown, not 'Connected'", async ({ page }) => {
    await plexPage(page, CONNECTED, { providerState: "unreachable" });
    await expect(page.getByTestId("plex-disconnect")).toBeVisible();
    await expect(page.getByTestId("source-link-status")).toBeHidden();
  });

  test("ended: the red notice, Connect again, and the paste field stays closed", async ({ page }) => {
    await plexPage(page, { state: "ended", at: "2026-12-11T10:00:00Z" });
    await expect(page.getByTestId("plex-ended")).toBeVisible();
    await expect(page.locator("#cfg-plex-connect")).toHaveText("Connect again…");
    await expect(page.getByTestId("plex-no-server")).toBeHidden();
    await expect(page.getByTestId("plex-paste")).toHaveJSProperty("open", false);
  });

  test("no server: the amber notice and Connect again", async ({ page }) => {
    await plexPage(page, { state: "no_server", at: "2026-12-11T10:00:00Z" });
    await expect(page.getByTestId("plex-no-server")).toBeVisible();
    await expect(page.locator("#cfg-plex-connect")).toHaveText("Connect again…");
  });

  test("a pasted token: the paste field is open and Connect is offered", async ({ page }) => {
    await plexPage(page, { state: "pasted" });
    await expect(page.getByTestId("plex-paste")).toHaveJSProperty("open", true);
    await expect(page.locator("#cfg-plex-connect")).toHaveText("Connect Plex…");
  });

  test("a pasted token, then Connect: a later Save does not send the old paste back", async ({ page }) => {
    // Connecting replaces the pasted token on the server. If the form kept
    // the old paste, the next Save of any setting would PUT it, and the
    // server would take it as a new paste and forget the connected key.
    let approved = false;
    await plexPage(page, { state: "pasted" }, {
      plexToken: () => (approved ? "" : "pasted-e2e-token"),
      connect: { json: PENDING },
      link: (route) => route.fulfill({ json: approved ? CONNECTED : PENDING }),
    });
    await expect(page.locator("#cfg-plex-token")).toHaveValue("pasted-e2e-token");
    await page.locator("#cfg-plex-connect").click();
    await expect(page.getByTestId("plex-waiting")).toBeVisible();
    approved = true;
    await expect(page.getByTestId("plex-disconnect")).toBeVisible({ timeout: 10_000 });
    // Nothing is saved: the PUT is caught and answered with what was sent.
    const put = [];
    await page.route("**/api/admin/config", async (route) => {
      if (route.request().method() !== "PUT") return route.fallback();
      const body = route.request().postDataJSON();
      put.push(body);
      await route.fulfill({ json: { ...body, plex_link: CONNECTED } });
    });
    // Disconnect shows as soon as the link reads connected, and the form
    // takes the cleared token from a configuration read that follows it.
    // Save once that read has landed, as a person would: saving before it
    // tests the race, not the form.
    await expect(page.locator("#cfg-plex-token")).toHaveValue("");
    await page.locator("#admin-config-form").evaluate((f) => f.requestSubmit());
    await expect.poll(() => put.length).toBe(1);
    expect(put[0].plex_token ?? "").toBe("");
  });

  // One scan per test: each state in one theme.
  test("accessibility: waiting, light", async ({ page }) => {
    await plexPage(page, PENDING);
    await expect(page.getByTestId("plex-waiting")).toBeVisible();
    await scan(page, "light");
  });

  test("accessibility: choosing, dark", async ({ page }) => {
    await plexPage(page, CHOOSE);
    await expect(page.getByTestId("plex-choose")).toBeVisible();
    await scan(page, "dark");
  });

  test("accessibility: ended, light", async ({ page }) => {
    await plexPage(page, { state: "ended", at: "2026-12-11T10:00:00Z" });
    await expect(page.getByTestId("plex-ended")).toBeVisible();
    await scan(page, "light");
  });

  test("accessibility: connected, dark", async ({ page }) => {
    await plexPage(page, CONNECTED);
    await expect(page.getByTestId("plex-disconnect")).toBeVisible();
    await scan(page, "dark");
  });
});


// The Plex mirror target (Administration > Configuration > Playlist
// mirroring): the same Connect, under its own test ids, for slot "mirror".
// Its config fields are answered as the server would; the library source
// is not Plex here, so only the mirror's card has a Connect.
async function mirrorPage(page, link, answers = {}) {
  const calls = [];
  await page.addInitScript(() => {
    // @ts-ignore
    window.__opened = [];
    window.open = () => {
      const tab = { opener: null, closed: false, location: { href: "" }, close() { this.closed = true; } };
      // @ts-ignore
      window.__opened.push(tab);
      // @ts-ignore
      return tab;
    };
  });
  await page.route("**/api/admin/config", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    const config = await response.json();
    const now = answers.current ? answers.current() : link;
    await route.fulfill({ response, json: {
      ...config, mirror_plex_url: answers.url ?? "http://plex.example:32400", mirror_plex_token: "",
      mirror_plex_state: answers.mirrorState || "paired", mirror_plex_link: now, plex_link: { state: "none" },
    } });
  });
  await page.route("**/api/admin/plex/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const name = url.pathname.split("/").pop();
    calls.push({ name, method: req.method(), slot: url.searchParams.get("slot"), body: req.postDataJSON() });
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
    await d.loadAdminConfig();
    d.setAllSections("config", false);
    d.toggleSection("config", "playlists");
  });
  return calls;
}

test.describe("Connect Plex for the mirror target", () => {
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("Connect names the mirror, the tab goes to plex.tv, and the card follows the approval", async ({ page }) => {
    let approved = false;
    const calls = await mirrorPage(page, { state: "none" }, {
      connect: { json: PENDING },
      link: (route) => route.fulfill({ json: approved ? CONNECTED : PENDING }),
      current: () => (approved ? CONNECTED : { state: "none" }),
    });
    const card = page.getByTestId("mirror-plex");
    await expect(card).toBeVisible();
    const connect = page.locator("#cfg-mirror-plex-connect");
    await expect(connect).toHaveText("Connect Plex…");
    await connect.click();
    await expect(page.getByTestId("mirror-plex-waiting")).toBeVisible();
    expect(calls.find((c) => c.name === "connect").body).toEqual({ url: "http://plex.example:32400", slot: "mirror" });
    // @ts-ignore
    expect(await page.evaluate(() => window.__opened.map((t) => t.location.href))).toEqual([PENDING.url]);
    await expect(page.getByTestId("mirror-plex-link-status")).toHaveText("Waiting for your approval at plex.tv");
    approved = true;
    await expect(page.getByTestId("mirror-plex-disconnect")).toBeVisible({ timeout: 10_000 });
    await expect(page.getByTestId("mirror-plex-link-status")).toContainText("as alice, to the Plex server “Living room”");
    expect(calls.filter((c) => c.name === "link").every((c) => c.slot === "mirror")).toBe(true);
    // The library source's Plex card is not on the page, and its state is untouched.
    expect(await page.evaluate(() => window.Alpine.$data(document.querySelector("[x-data]")).plexLinks.source.state)).toBe("none");
  });

  test("a pick between servers is sent for the mirror", async ({ page }) => {
    const calls = await mirrorPage(page, CHOOSE, { choose: { json: CONNECTED } });
    const choose = page.getByTestId("mirror-plex-choose");
    await expect(choose).toContainText("Pick the one the copies go to:");
    await choose.getByRole("radio", { name: /Bob's music/ }).check();
    await page.getByTestId("mirror-plex-use-server").click();
    await expect(page.getByTestId("mirror-plex-disconnect")).toBeVisible();
    expect(calls.find((c) => c.name === "choose").body).toEqual({ server: "srv-b", slot: "mirror" });
  });

  test("connected: Disconnect is sent for the mirror", async ({ page }) => {
    const calls = await mirrorPage(page, CONNECTED, { disconnect: { json: { state: "none" } } });
    await page.getByTestId("mirror-plex-disconnect").click();
    await expect(page.locator("#cfg-mirror-plex-connect")).toBeVisible();
    expect(calls.map((c) => `${c.method} ${c.name}`)).toEqual(["POST disconnect"]);
    expect(calls[0].body).toEqual({ slot: "mirror" });
  });

  test("ended with no URL saved: the card stays, with its notice and Connect again", async ({ page }) => {
    await mirrorPage(page, { state: "ended", at: "2026-12-11T10:00:00Z" }, { url: "", mirrorState: "disconnected" });
    await expect(page.getByTestId("mirror-plex")).toBeVisible();
    await expect(page.getByTestId("mirror-plex-ended")).toContainText("for the mirror target");
    await expect(page.locator("#cfg-mirror-plex-connect")).toHaveText("Connect again…");
  });

  test("a pasted mirror token: its paste field is open", async ({ page }) => {
    await mirrorPage(page, { state: "pasted" });
    await expect(page.getByTestId("mirror-plex-paste")).toHaveJSProperty("open", true);
    await expect(page.locator("#cfg-mirror-plex-token")).toBeVisible();
  });

  test("accessibility: mirror choosing, light", async ({ page }) => {
    await mirrorPage(page, CHOOSE);
    await expect(page.getByTestId("mirror-plex-choose")).toBeVisible();
    await scanSection(page, "playlists", "light");
  });

  test("accessibility: mirror connected, dark", async ({ page }) => {
    await mirrorPage(page, CONNECTED);
    await expect(page.getByTestId("mirror-plex-disconnect")).toBeVisible();
    await scanSection(page, "playlists", "dark");
  });
});
