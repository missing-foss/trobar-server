// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");

// Connect Plex and Jellyfin's Quick Connect in the setup wizard, with the
// same script and blocks as the Change library source dialog
// (admin-switch-connect.spec.js). plex.tv, Jellyfin and every write are
// answered here, so the shared instance isn't changed.

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const PLEX_PENDING = { state: "pending", url: "https://app.plex.tv/auth#?code=abc", expires: "2099-01-01T00:00:00+00:00" };
const PLEX_CONNECTED = { state: "connected", connected_at: "2026-12-20T10:00:00+00:00", account: "alice", server_name: "Music" };
const PLEX_CHOOSE = { state: "choose", account: "alice", servers: [
  { id: "a", name: "Music", owned: true, owner: "" }, { id: "b", name: "Films", owned: false, owner: "bob" }] };
const JF_PENDING = { state: "pending", code: "123456", expires: "2099-01-01T00:00:00+00:00" };
const JF_CONNECTED = { state: "connected", connected_at: "2026-12-20T10:00:00+00:00", account: "alice" };

const status = (page, p) => page.getByTestId(`setup-${p}-status`);
const answer = (page, p) => page.getByTestId(`setup-${p}-answer`);
const go = (page, name) => page.getByRole("button", { name, exact: true });

// The wizard's library source step, with `state` as the server's. Answers the
// calls made and the state, for the test to change.
async function openStep(page, { again = false, ...initial } = {}) {
  const state = {
    provider: "filesystem", plex: { state: "none" }, jellyfin: { state: "none" }, config: {},
    connect: null, hold: null, test: { ok: true, state: "paired" }, ...initial,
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
  await page.route("**/api/setup/**", (route) =>
    route.fulfill({ json: { completed: again, music_root: "/music", music_root_writable: false, scan_started: true } }));
  await page.route("**/api/admin/config", (route) => {
    const req = route.request();
    if (req.method() !== "GET") {
      calls.push({ name: "save", body: req.postDataJSON() });
      state.provider = req.postDataJSON().provider;
    }
    return route.fulfill({ json: { provider: state.provider, plex_url: "", plex_token: "", jellyfin_url: "",
      jellyfin_api_key: "", jellyfin_username: "", ...state.config, plex_link: state.plex, jellyfin_link: state.jellyfin } });
  });
  for (const who of ["plex", "jellyfin"]) {
    await page.route(`**/api/admin/${who}/**`, async (route) => {
      const req = route.request();
      const name = new URL(req.url()).pathname.split("/").pop();
      if (name !== "link") calls.push({ name: `${who}/${name}`, body: req.postDataJSON() });
      if (name === "connect" && state.connect) return route.fulfill(state.connect);
      if (name === "connect" && state.hold) await state.hold;
      if (name === "connect") state[who] = who === "plex" ? PLEX_PENDING : JF_PENDING;
      if (name === "choose") state[who] = PLEX_CONNECTED;
      if (name === "disconnect") state[who] = { state: "none" };
      return route.fulfill({ json: state[who] });
    });
  }
  await page.route("**/api/admin/provider/switch/test", (route) => {
    calls.push({ name: "test", body: route.request().postDataJSON() });
    return route.fulfill({ json: state.test });
  });
  await page.goto("/setup" + (again ? "?again=1" : ""));
  await go(page, "Continue").click();
  await expect(page.getByRole("heading", { name: /library metadata/ })).toBeVisible();
  return { calls, state, names: () => calls.map((c) => c.name) };
}

async function scan(page) {
  const { violations } = await new AxeBuilder({ page }).withTags(WCAG).analyze();
  expect(violations.map((r) => `${r.id}: ${r.nodes.map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
}

test.describe("Connecting in the setup wizard", () => {
  test("Plex: connect, approve, and it is tested by itself", async ({ page }) => {
    const { calls, state } = await openStep(page);
    await go(page, "Plex").click();
    await expect(page.getByTestId("setup-plex-paste")).toHaveJSProperty("open", false);
    await expect(go(page, "Test connection")).toBeHidden();
    const hint = page.getByText("Type Plex's address, then connect.");
    await expect(hint).toBeVisible();
    await page.getByLabel("Plex URL").fill("http://plex.example:32400");
    await go(page, "Connect Plex…").click();
    await expect(page.getByTestId("setup-plex-waiting")).toBeVisible();
    await expect(page.getByLabel("Plex URL")).toBeDisabled();
    await expect(go(page, "Continue")).toBeDisabled();
    // @ts-ignore
    expect(await page.evaluate(() => window.__opened[0].location.href)).toBe(PLEX_PENDING.url);

    state.plex = PLEX_CONNECTED;
    state.config = { plex_url: "http://plex.example:32400/found" };
    await expect(status(page, "plex")).toContainText("as alice, to the Plex server “Music”", { timeout: 10_000 });
    await expect(answer(page, "plex")).toHaveText("✓ Plex answers");
    await expect(page.getByLabel("Plex URL")).toHaveValue("http://plex.example:32400/found");
    await expect(hint).toBeHidden();
    await expect(go(page, "Test connection")).toBeHidden();
    expect(calls).toEqual([
      { name: "plex/connect", body: { url: "http://plex.example:32400" } },
      { name: "test", body: { provider: "plex", linked: true } },
    ]);

    // Continuing keeps the connection, and saves no state of it.
    await go(page, "Continue").click();
    await expect(page.getByRole("heading", { name: /Listening history/ })).toBeVisible();
    expect(calls[2]).toMatchObject({ name: "save", body: { provider: "plex", plex_url: "http://plex.example:32400/found", plex_token: "" } });
    expect(calls[2].body).not.toHaveProperty("plex_link");
    await go(page, "Finish setup").click();
    await expect(page).toHaveURL(/\/(#.*)?$/);
    expect(calls.map((c) => c.name)).not.toContain("plex/disconnect");
  });

  test("Plex: more than one server asks which", async ({ page }) => {
    const { calls } = await openStep(page, { plex: PLEX_CHOOSE });
    await go(page, "Plex").click();
    await page.getByRole("radio", { name: /Films/ }).check();
    await go(page, "Use this server").click();
    await expect(answer(page, "plex")).toHaveText("✓ Plex answers");
    expect(calls[0]).toEqual({ name: "plex/choose", body: { server: "b" } });
  });

  test("Jellyfin: the code, then connected", async ({ page }) => {
    const { state, names } = await openStep(page);
    await go(page, "Jellyfin").click();
    await page.getByLabel("Jellyfin URL").fill("http://jellyfin.example:8096/");
    await go(page, "Connect with Quick Connect…").click();
    await expect(page.getByTestId("setup-jellyfin-code")).toHaveText("123 456");
    await expect(page.getByRole("link", { name: "Open Jellyfin's Quick Connect page" }))
      .toHaveAttribute("href", "http://jellyfin.example:8096/web/#/quickconnect");
    state.jellyfin = JF_CONNECTED;
    await expect(answer(page, "jellyfin")).toHaveText("✓ Jellyfin answers", { timeout: 10_000 });
    await expect(status(page, "jellyfin")).toContainText("as alice");
    expect(names()).toEqual(["jellyfin/connect", "test"]);
  });

  test("Quick Connect turned off: said, and an API key can be pasted and tested", async ({ page }) => {
    const { calls } = await openStep(page, { connect: { status: 409, json: { error: "quick_connect_off", state: "none" } } });
    await go(page, "Jellyfin").click();
    await page.getByLabel("Jellyfin URL").fill("http://jellyfin.example:8096");
    await go(page, "Connect with Quick Connect…").click();
    await expect(page.getByTestId("setup-jellyfin-qc-off")).toBeVisible();
    await page.getByText("Paste an API key instead").click();
    const paste = page.getByTestId("setup-jellyfin-paste");
    await paste.getByLabel("API key", { exact: true }).fill("k");
    await paste.getByLabel("Username").fill("alice");
    await go(page, "Test connection").click();
    await expect.poll(() => calls.at(-1)).toMatchObject({ name: "save", body: { jellyfin_api_key: "k", jellyfin_username: "alice" } });
  });

  test("a connection that doesn't answer says so, and can be tested again", async ({ page }) => {
    const { state } = await openStep(page, { plex: PLEX_CONNECTED, test: { ok: false, state: "disconnected" } });
    await go(page, "Plex").click();
    await expect(answer(page, "plex")).toHaveText("Plex doesn't answer. Check that it is running, then test again.");
    state.test = { ok: true, state: "paired" };
    await go(page, "Test connection").click();
    await expect(answer(page, "plex")).toHaveText("✓ Plex answers");
  });

  test("picking another source, or going back, drops what was started here", async ({ page }) => {
    const { state, names } = await openStep(page);
    await go(page, "Plex").click();
    await page.getByLabel("Plex URL").fill("http://plex.example:32400");
    await go(page, "Connect Plex…").click();
    await expect(page.getByTestId("setup-plex-waiting")).toBeVisible();
    await go(page, "Subsonic").click();
    await expect.poll(names).toEqual(["plex/connect", "plex/disconnect"]);

    await go(page, "Plex").click();
    await go(page, "Connect Plex…").click();
    state.plex = PLEX_CONNECTED;
    await expect(answer(page, "plex")).toHaveText("✓ Plex answers", { timeout: 10_000 });
    await go(page, "Back").click();
    await expect.poll(names).toEqual(["plex/connect", "plex/disconnect", "plex/connect", "test", "plex/disconnect"]);
  });

  test("a connection that was there before stays when another source is picked", async ({ page }) => {
    const { names } = await openStep(page, { plex: PLEX_CONNECTED });
    await go(page, "Plex").click();
    await expect(answer(page, "plex")).toHaveText("✓ Plex answers");
    await go(page, "Filesystem").click();
    await go(page, "Continue").click();
    await expect(page.getByRole("heading", { name: /Listening history/ })).toBeVisible();
    expect(names()).toEqual(["test", "save"]);
  });

  test("a request answered after its source was left is dropped, and its tab closed", async ({ page }) => {
    /** @type {() => void} */
    let release = () => {};
    const { names } = await openStep(page, { hold: new Promise((r) => { release = () => r(null); }) });
    await go(page, "Plex").click();
    await page.getByLabel("Plex URL").fill("http://plex.example:32400");
    await go(page, "Connect Plex…").click();
    await expect.poll(names).toEqual(["plex/connect"]);
    await go(page, "Filesystem").click();
    release();
    await expect.poll(names).toEqual(["plex/connect", "plex/disconnect"]);
    // @ts-ignore
    expect(await page.evaluate(() => window.__opened[0].closed)).toBe(true);
  });

  for (const [provider, link] of /** @type {const} */ ([["plex", PLEX_CONNECTED], ["jellyfin", JF_CONNECTED]])) {
    test(`run again: ${provider}'s connection is shown as it is`, async ({ page }) => {
      const { names } = await openStep(page, { again: true, provider, [provider]: link, config: { [provider + "_url"]: "http://music.example" } });
      await expect(status(page, provider)).toContainText("as alice");
      await expect(answer(page, provider)).toContainText("answers");
      await expect(page.locator(`#setup-${provider}-url`)).toBeDisabled();
      await expect(page.getByTestId(`setup-${provider}-paste`)).toBeHidden();
      await expect(page.getByRole("button", { name: /Connect|Disconnect/ })).toHaveCount(0);
      const note = page.getByTestId(`setup-${provider}-again`);
      await expect(note).toContainText("This connection stays as it is. To change it, use Administration.");
      await expect(note.getByRole("link", { name: "Administration" }).first()).toHaveAttribute("href", "/#/admin");
      await go(page, "Continue").click();
      expect(names()).toEqual(["test"]);
    });
  }

  test("run again with a pasted token: the token can still be changed", async ({ page }) => {
    await openStep(page, { again: true, provider: "plex", plex: { state: "pasted" }, config: { plex_url: "http://plex.example", plex_token: "t" } });
    await expect(page.getByLabel("Plex token")).toHaveValue("t");
    await expect(page.getByLabel("Plex URL")).toBeEnabled();
    await expect(go(page, "Test connection")).toBeVisible();
    await expect(page.getByTestId("setup-plex-again")).toContainText("To connect without pasting anything, use Administration.");
    await expect(page.getByRole("button", { name: /Connect Plex/ })).toHaveCount(0);
  });

  test("run again with nothing connected or pasted: the token field is open", async ({ page }) => {
    await openStep(page, { again: true, provider: "plex", config: { plex_url: "http://plex.example" } });
    await expect(page.getByTestId("setup-plex-paste")).toHaveJSProperty("open", true);
    await expect(page.getByLabel("Plex token")).toBeVisible();
  });

  for (const [provider, name, link] of /** @type {const} */ ([
    ["plex", "a server pick", PLEX_CHOOSE], ["plex", "a request waiting", PLEX_PENDING], ["jellyfin", "a code waiting", JF_PENDING]])) {
    test(`run again with ${name} left open (${provider}): Continue works, and Back changes nothing`, async ({ page }) => {
      const pasted = provider === "plex" ? { plex_url: "http://plex.example", plex_token: "t" }
        : { jellyfin_url: "http://jellyfin.example", jellyfin_api_key: "k" };
      const { names } = await openStep(page, { again: true, provider, [provider]: link, config: pasted });
      await expect(status(page, provider)).toBeVisible();
      await expect(page.getByTestId(`setup-${provider}-paste`)).toBeVisible();
      await expect(go(page, "Continue")).toBeEnabled();
      await go(page, "Back").click();
      await expect(page.getByRole("heading", { name: /library metadata/ })).toBeHidden();
      // Long enough for a cancel to have been sent.
      await page.waitForTimeout(1000);
      expect(names()).toEqual([]);
    });
  }

  test("a connection that ended at Plex says so once its test fails", async ({ page }) => {
    const { state } = await openStep(page, { plex: PLEX_CONNECTED, test: { ok: false } });
    state.plex = { state: "ended" };
    await go(page, "Plex").click();
    await expect(page.getByTestId("setup-plex-ended")).toBeVisible();
    await expect(go(page, "Connect again…")).toBeVisible();
  });

  test("the last step names every listening service", async ({ page }) => {
    await openStep(page);
    await go(page, "Continue").click();
    await expect(page.getByTestId("setup-listening-services").getByRole("listitem")).toHaveText(
      [/^\s*ListenBrainz/, /^\s*Last\.fm/, /^\s*Maloja/, /^\s*Koito/]);
    await expect(page.getByLabel("Default Last.fm API key (optional)")).toBeVisible();
  });

  for (const theme of ["light", "dark"]) {
    test(`no accessibility violations (${theme})`, async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem("trobar-theme", t), theme);
      await openStep(page, { plex: PLEX_CONNECTED, jellyfin: JF_PENDING });
      await go(page, "Plex").click();
      await expect(answer(page, "plex")).toHaveText("✓ Plex answers");
      await page.getByText("Paste a Plex token instead").click();
      await scan(page);
      await go(page, "Jellyfin").click();
      await expect(page.getByTestId("setup-jellyfin-code")).toBeVisible();
      await scan(page);
    });
  }
});
