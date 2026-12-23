// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");

// Change library source, for the two providers that connect without a pasted
// credential: Connect Plex and Jellyfin's Quick Connect inside the dialog.
// plex.tv, Jellyfin and the switch are answered here; the server's side of
// each is route-tested. The library source is never really changed.

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const PLEX_PENDING = { state: "pending", url: "https://app.plex.tv/auth#?code=abc", expires: "2099-01-01T00:00:00+00:00" };
const PLEX_CONNECTED = { state: "connected", connected_at: "2026-12-20T10:00:00+00:00", account: "alice", server_name: "Music" };
const JF_PENDING = { state: "pending", code: "123456", expires: "2099-01-01T00:00:00+00:00" };
const JF_CONNECTED = { state: "connected", connected_at: "2026-12-20T10:00:00+00:00", account: "alice" };
const PREVIEW = {
  from: "roon", carried: { count: 0, titles: [], ids: [], status: "ok" },
  removed: { count: 0, titles: [], mirrored: 0 }, devices: [], kept: {},
};

const dialog = (page) => page.getByTestId("switch-flow");
const next = (page) => dialog(page).getByRole("button", { name: "Next" });

// The page with `state` as the server's: {plex, jellyfin, config, test}.
// Answers the calls made, and the state, for the test to change.
async function openDialog(page, provider, initial = {}) {
  const state = {
    plex: { state: "none" }, jellyfin: { state: "none" }, config: {}, connect: null, test: { ok: true, state: "paired" }, ...initial,
  };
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
    await route.fulfill({ response, json: {
      ...(await response.json()), plex_url: "", plex_token: "", jellyfin_url: "", jellyfin_api_key: "", jellyfin_username: "",
      ...state.config, plex_link: state.plex, jellyfin_link: state.jellyfin,
    } });
  });
  for (const who of ["plex", "jellyfin"]) {
    await page.route(`**/api/admin/${who}/**`, async (route) => {
      const req = route.request();
      const name = new URL(req.url()).pathname.split("/").pop();
      if (name !== "link") calls.push({ name: `${who}/${name}`, body: req.postDataJSON() });
      if (name === "connect" && state.connect) return route.fulfill(state.connect);
      if (name === "connect" && state.hold) await state.hold;
      if (name === "connect") state[who] = who === "plex" ? PLEX_PENDING : JF_PENDING;
      if (name === "disconnect") state[who] = { state: "none" };
      if (name === "choose") state[who] = PLEX_CONNECTED;
      return route.fulfill({ json: state[who] });
    });
  }
  await page.route("**/api/admin/provider/switch**", async (route) => {
    const name = new URL(route.request().url()).pathname.split("/").pop();
    calls.push({ name, body: route.request().postDataJSON() });
    if (name === "test") return route.fulfill({ json: state.test });
    if (name === "preview") return route.fulfill({ json: PREVIEW });
    return route.fulfill({ json: { ...PREVIEW, provider, sync: { status: "already_running" } } });
  });
  await page.goto("/#/admin");
  await page.waitForFunction(
    () => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(async () => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("admin");
    d.setSubTab("admin", "config");
    await Promise.all([d.loadAdminConfig(), d.loadProviderStatus()]);
    d.openSwitchFlow();
  });
  await dialog(page).getByLabel(provider === "plex" ? "Plex" : "Jellyfin", { exact: true }).check();
  await next(page).click();
  return { calls, state };
}

async function scan(page, theme) {
  await page.evaluate((t) => document.documentElement.setAttribute("data-theme", t), theme);
  const results = await new AxeBuilder({ page }).include("[data-testid=switch-flow]").withTags(WCAG).analyze();
  expect(results.violations.map((r) => `${r.id}: ${r.nodes.map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
}

test.describe("Change library source with Connect", () => {
  test("Plex: Connect, approve, and switch without a token", async ({ page }) => {
    const { calls, state } = await openDialog(page, "plex");
    const paste = dialog(page).getByTestId("switch-paste");
    await expect(paste).toHaveJSProperty("open", false);
    await expect(dialog(page).getByLabel("Token", { exact: true })).toBeHidden();
    await expect(dialog(page).getByText("Connect to continue.")).toBeVisible();
    await expect(dialog(page).getByRole("button", { name: "Test connection" })).toBeHidden();
    await expect(next(page)).toBeDisabled();

    await dialog(page).getByLabel("Server URL").fill("http://plex.example:32400");
    await dialog(page).getByRole("button", { name: "Connect Plex…" }).click();
    await expect(dialog(page).getByTestId("switch-plex-waiting")).toBeVisible();
    expect(calls[0]).toEqual({ name: "plex/connect", body: { url: "http://plex.example:32400" } });
    // @ts-ignore
    expect(await page.evaluate(() => window.__opened[0].location.href)).toBe(PLEX_PENDING.url);

    state.plex = PLEX_CONNECTED;
    state.config = { plex_url: "http://plex.example:32400" };
    await expect(dialog(page).getByTestId("switch-link-status")).toContainText("as alice, to the Plex server “Music”", { timeout: 10_000 });
    // Tested by itself, through the connection.
    await expect(next(page)).toBeEnabled();
    await expect(dialog(page).getByLabel("Server URL")).toBeDisabled();
    await next(page).click();
    await dialog(page).getByRole("button", { name: "Switch to Plex" }).click();
    await expect(dialog(page).getByTestId("switch-done")).toBeVisible();
    expect(calls.slice(1)).toEqual([
      { name: "test", body: { provider: "plex", linked: true } },
      { name: "preview", body: { provider: "plex", linked: true } },
      { name: "switch", body: { provider: "plex", linked: true, carry: [] } },
    ]);
    // Switched to: closing the dialog keeps the connection.
    await dialog(page).getByRole("button", { name: "Close" }).click();
    await expect(dialog(page)).toBeHidden();
    expect(calls.map((c) => c.name)).not.toContain("plex/disconnect");
  });

  test("Jellyfin: the code, then the connection is tested by itself", async ({ page }) => {
    const { calls, state } = await openDialog(page, "jellyfin");
    await expect(dialog(page).getByLabel("API key")).toBeHidden();
    await dialog(page).getByLabel("Server URL").fill("http://jellyfin.example:8096/");
    await dialog(page).getByRole("button", { name: "Connect with Quick Connect…" }).click();
    await expect(dialog(page).getByTestId("switch-jellyfin-code")).toHaveText("123 456");
    await expect(dialog(page).getByRole("link", { name: "Open Jellyfin's Quick Connect page" }))
      .toHaveAttribute("href", "http://jellyfin.example:8096/web/#/quickconnect");
    state.jellyfin = JF_CONNECTED;
    state.config = { jellyfin_url: "http://jellyfin.example:8096" };
    await expect(next(page)).toBeEnabled({ timeout: 10_000 });
    await expect(dialog(page).getByTestId("switch-link-status")).toContainText("as alice");
    expect(calls.map((c) => c.name)).toEqual(["jellyfin/connect", "test"]);
    expect(calls[1].body).toEqual({ provider: "jellyfin", linked: true });
  });

  test("Quick Connect turned off: said, and an API key can be pasted", async ({ page }) => {
    const { calls } = await openDialog(page, "jellyfin", { connect: { status: 409, json: { error: "quick_connect_off", state: "none" } } });
    await dialog(page).getByLabel("Server URL").fill("http://jellyfin.example:8096");
    await dialog(page).getByRole("button", { name: "Connect with Quick Connect…" }).click();
    await expect(dialog(page).getByTestId("switch-jellyfin-qc-off")).toBeVisible();
    await dialog(page).getByText("Paste an API key instead").click();
    await dialog(page).getByLabel("API key").fill("pasted-key");
    await dialog(page).getByLabel("Username").fill("alice");
    await dialog(page).getByRole("button", { name: "Test connection" }).click();
    await expect(next(page)).toBeEnabled();
    expect(calls[calls.length - 1]).toEqual({ name: "test", body: {
      provider: "jellyfin", url: "http://jellyfin.example:8096", api_key: "pasted-key", username: "alice" } });
  });

  test("Cancel drops a waiting request and a connection made here, and keeps an earlier one", async ({ page }) => {
    const { calls, state } = await openDialog(page, "plex", { config: { plex_url: "http://plex.example:32400" } });
    await expect(dialog(page).getByText("Cancel undoes a connection made here.")).toBeVisible();
    await dialog(page).getByRole("button", { name: "Connect Plex…" }).click();
    const waiting = dialog(page).getByTestId("switch-plex-waiting");
    await expect(waiting).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(dialog(page)).toBeHidden();
    await expect.poll(() => calls.map((c) => c.name)).toEqual(["plex/connect", "plex/disconnect"]);

    // Connected in the dialog, then cancelled: undone.
    calls.length = 0;
    await page.evaluate(() => window.Alpine.$data(document.querySelector("[x-data]")).openSwitchFlow());
    await dialog(page).getByLabel("Plex", { exact: true }).check();
    await next(page).click();
    await dialog(page).getByRole("button", { name: "Connect Plex…" }).click();
    await expect(waiting).toBeVisible();
    state.plex = PLEX_CONNECTED;
    await expect(next(page)).toBeEnabled({ timeout: 10_000 });
    await dialog(page).getByRole("button", { name: "Cancel", exact: true }).click();
    await expect.poll(() => calls.map((c) => c.name)).toEqual(["plex/connect", "test", "plex/disconnect"]);

    // Connected before the dialog opened: kept.
    calls.length = 0;
    state.plex = PLEX_CONNECTED;
    await page.evaluate(async () => {
      const d = window.Alpine.$data(document.querySelector("[x-data]"));
      await d.loadAdminConfig();
      d.openSwitchFlow();
    });
    await dialog(page).getByLabel("Plex", { exact: true }).check();
    await next(page).click();
    // Already connected: tested on arrival.
    await expect(next(page)).toBeEnabled();
    await page.keyboard.press("Escape");
    await expect(dialog(page)).toBeHidden();
    expect(calls.map((c) => c.name)).toEqual(["test"]);
  });

  test("Back drops a request still waiting for approval", async ({ page }) => {
    const { calls } = await openDialog(page, "plex", { config: { plex_url: "http://plex.example:32400" } });
    await dialog(page).getByRole("button", { name: "Connect Plex…" }).click();
    await expect(dialog(page).getByTestId("switch-plex-waiting")).toBeVisible();
    await dialog(page).getByRole("button", { name: "Back" }).click();
    await expect(dialog(page).getByLabel("Plex", { exact: true })).toBeVisible();
    await expect.poll(() => calls.map((c) => c.name)).toEqual(["plex/connect", "plex/disconnect"]);
  });

  for (const [provider, button] of [["plex", "Connect Plex…"], ["jellyfin", "Connect with Quick Connect…"]]) {
    test(`${provider}: Cancel while the request is still being made drops it once it's answered`, async ({ page }) => {
      let answer = () => {};
      const hold = new Promise((resolve) => { answer = () => resolve(undefined); });
      const { calls } = await openDialog(page, provider, { hold });
      await dialog(page).getByLabel("Server URL").fill("http://media.example:1234");
      await dialog(page).getByRole("button", { name: button }).click();
      await expect.poll(() => calls.map((c) => c.name)).toEqual([`${provider}/connect`]);
      await dialog(page).getByRole("button", { name: "Cancel", exact: true }).click();
      await expect(dialog(page)).toBeHidden();
      expect(calls).toHaveLength(1);
      answer();
      await expect.poll(() => calls.map((c) => c.name)).toEqual([`${provider}/connect`, `${provider}/disconnect`]);
    });
  }

  test("a token typed over a connection is what gets tested", async ({ page }) => {
    const { calls } = await openDialog(page, "plex", { plex: PLEX_CONNECTED, config: { plex_url: "http://plex.example:32400" } });
    await expect(next(page)).toBeEnabled();
    await dialog(page).getByText("Paste a Plex token instead").click();
    await dialog(page).getByLabel("Token", { exact: true }).fill("typed-token");
    await dialog(page).getByRole("button", { name: "Test connection" }).click();
    await expect.poll(() => calls.length).toBe(2);
    expect(calls).toEqual([
      { name: "test", body: { provider: "plex", linked: true } },
      { name: "test", body: { provider: "plex", url: "http://plex.example:32400", token: "typed-token" } },
    ]);
  });

  test("a token saved before: said that connecting replaces it for good", async ({ page }) => {
    await openDialog(page, "plex", { plex: { state: "pasted" }, config: { plex_url: "http://plex.example:32400", plex_token: "old" } });
    await expect(dialog(page).getByText("Connecting replaces the token or API key saved before, and Cancel doesn't bring it back.")).toBeVisible();
    await expect(dialog(page).getByText("Cancel undoes a connection made here.")).toBeHidden();
  });

  test("a connection that ended is shown when its test fails", async ({ page }) => {
    const { state } = await openDialog(page, "plex", { plex: PLEX_CONNECTED, test: { ok: false, state: "disconnected" } });
    await expect(dialog(page).getByText("Couldn't connect with these details.")).toBeVisible();
    await expect(next(page)).toBeDisabled();
    state.plex = { state: "ended", at: "2026-12-20T10:00:00+00:00" };
    await dialog(page).getByRole("button", { name: "Test connection" }).click();
    await expect(dialog(page).getByTestId("switch-plex-ended")).toBeVisible();
    await expect(dialog(page).getByRole("button", { name: "Connect again…" })).toBeVisible();
  });

  // One scan per test.
  test("accessibility: Plex, choosing a server, dark", async ({ page }) => {
    await openDialog(page, "plex", { plex: { state: "choose", account: "alice", servers: [
      { id: "a", name: "Music", owned: true, owner: "" }, { id: "b", name: "Bob's music", owned: false, owner: "bob" }] } });
    await expect(dialog(page).getByTestId("switch-plex-choose")).toBeVisible();
    await scan(page, "dark");
  });

  test("accessibility: Jellyfin, connected, light", async ({ page }) => {
    await openDialog(page, "jellyfin", { jellyfin: JF_CONNECTED });
    await expect(next(page)).toBeEnabled();
    await scan(page, "light");
  });
});
