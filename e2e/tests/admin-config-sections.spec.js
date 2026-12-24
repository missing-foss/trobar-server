// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");

// Administration > Configuration is grouped into collapsible sections. What
// needs a browser: which sections start open, that the open/closed state
// survives a reload, that a collapsed page is still an overview (every header
// carries a summary), that warnings and unsaved edits show on a collapsed
// header, and that a failed save opens the section holding the bad field.
// Each test starts in a fresh browser context, so localStorage starts empty:
// a first visit.

const SECTIONS = ["library", "sources", "playlists", "listening", "devices", "maintenance", "security"];

async function gotoConfig(page) {
  await page.goto("/#/admin");
  await page.waitForFunction(
    () => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(async () => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("admin");
    d.setSubTab("admin", "config");
    await d.loadAdminConfig();
  });
  await expect(header(page, "library")).toBeVisible();
}

const header = (page, id) => page.locator(`[data-config-section="${id}"] h2 button`);
const body = (page, id) => page.locator(`#cfg-section-${id}`);

test.describe("Configuration sections", () => {
  test("a first visit opens Library only", async ({ page }) => {
    await gotoConfig(page);
    await expect(body(page, "library")).toBeVisible();
    await expect(header(page, "library")).toHaveAttribute("aria-expanded", "true");
    for (const id of SECTIONS.slice(1)) {
      await expect(body(page, id)).toBeHidden();
      await expect(header(page, id)).toHaveAttribute("aria-expanded", "false");
    }
  });

  test("everything collapsed is still an overview, and stays collapsed after a reload", async ({ page }) => {
    await gotoConfig(page);
    await page.getByRole("button", { name: "Close all" }).click();
    for (const id of SECTIONS) {
      await expect(body(page, id)).toBeHidden();
      // Never a blank header: each one names its section and summarises it.
      await expect(header(page, id).locator("span.text-xs").first()).not.toHaveText("");
    }
    await gotoConfig(page);
    for (const id of SECTIONS) await expect(body(page, id)).toBeHidden();
    await header(page, "devices").click();
    await gotoConfig(page);
    await expect(body(page, "devices")).toBeVisible();
    await expect(body(page, "library")).toBeHidden();
  });

  test("the Devices header names the transcode cache, and follows an edit", async ({ page }) => {
    await gotoConfig(page);
    const summary = header(page, "devices").locator("span.text-xs").first();
    await expect(summary).toContainText("2 GB cache");
    await header(page, "devices").click();
    // Not saved: the edit only has to reach the summary, and the server's
    // setting stays as every other spec expects it.
    await page.locator("#cfg-transcode-cache").fill("0");
    await expect(summary).toContainText("no cache");
    await expect(summary).not.toContainText("GB cache");
  });

  test("a warning shows on its collapsed section's header", async ({ page }) => {
    await gotoConfig(page);
    await page.evaluate(() => {
      const d = window.Alpine.$data(document.querySelector("[x-data]"));
      d.adminConfig.music_root_writable = true;
      d.setAllSections('config', false);
    });
    await expect(body(page, "library")).toBeHidden();
    await expect(header(page, "library")).toContainText("Library mounted writable");
  });

  test("an edit made before collapsing shows on the header, and is saved", async ({ page }) => {
    await gotoConfig(page);
    const original = await page.evaluate(() =>
      window.Alpine.$data(document.querySelector("[x-data]")).adminConfig.job_retention_days);
    try {
      await header(page, "maintenance").click();
      await page.locator("#cfg-job-retention").fill(String(original + 2));
      await header(page, "maintenance").click();
      await expect(body(page, "maintenance")).toBeHidden();
      // The chip keeps its text while hidden, so test that it shows, not
      // what the header's text contains.
      const unsaved = header(page, "maintenance").getByText("Unsaved change");
      await expect(unsaved).toBeVisible();
      await page.getByRole("button", { name: "Save", exact: true }).click();
      await expect(page.locator('[x-show="adminConfigSaved"]')).toBeVisible();
      await expect(unsaved).toBeHidden();
      await gotoConfig(page);
      await expect(header(page, "maintenance")).toContainText(`kept ${original + 2} days`);
    } finally {
      await page.request.put("/api/admin/config", { data: { job_retention_days: original } });
    }
  });

  // The AcoustID part of Playlists, in each state the server can answer. The
  // state comes from the answer here; nothing is saved, so the server's
  // settings stay as other specs expect.
  async function acoustidAnswers(page, over) {
    await page.route("**/api/admin/config", async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      const response = await route.fetch();
      return route.fulfill({ response, json: { ...(await response.json()), ...over() } });
    });
  }
  async function openPlaylists(page) {
    await gotoConfig(page);
    await page.evaluate(() => window.Alpine.$data(document.querySelector("[x-data]")).setAllSections("config", false));
  }
  const acoustid = (page) => ({
    status: page.getByTestId("acoustid-status"),
    connect: page.locator("#cfg-acoustid-connect"),
    disconnect: page.getByTestId("acoustid-disconnect"),
    waiting: page.getByTestId("acoustid-waiting"),
    ended: page.getByTestId("acoustid-ended"),
    declined: page.getByTestId("acoustid-declined"),
    noUserKey: page.getByTestId("acoustid-user-key-warning"),
    refusedNone: page.getByTestId("acoustid-refused-none"),
    refusedApp: page.getByTestId("acoustid-refused-app"),
    refusedUser: page.getByTestId("acoustid-refused-user"),
    refusedConnected: page.getByTestId("acoustid-refused-connected"),
    advanced: page.getByTestId("acoustid-advanced"),
  });

  // One state per test, so one page load each: all in one test came close to
  // the time limit on a busy host. `shown` and `hidden` name acoustid()'s parts.
  test.describe("the AcoustID part says what the connection is, on the section and its header", () => {
    const at = "2026-12-10T20:34:00+00:00";
    const cases = [
      { name: "not connected", link: { state: "none", own_app_key: false }, status: "Not connected: lookups are off",
        summary: "AcoustID: not connected", shown: ["connect"], hidden: ["disconnect", "noUserKey", "ended", "declined"],
        open: false, pill: null },
      { name: "an own application key alone", link: { state: "none", own_app_key: true },
        status: "Lookups on, with your own application key and no user key", summary: "AcoustID: no user key",
        shown: ["connect", "noUserKey"], hidden: ["disconnect"], open: true, pill: "AcoustID asks for a user key" },
      { name: "connected", link: { state: "connected", own_app_key: false, connected_at: at },
        status: /Connected on .*2026, with Trobar's application key/, summary: "AcoustID: connected",
        shown: ["disconnect"], hidden: ["connect", "noUserKey"], open: false, pill: null },
      { name: "connected under an own application key", link: { state: "connected", own_app_key: true, connected_at: at },
        status: /with your own application key/, summary: "AcoustID: connected", shown: ["disconnect"], hidden: ["connect"],
        open: false, pill: null },
      { name: "a pasted key", link: { state: "pasted", own_app_key: false }, status: "Lookups on, with the user key pasted below",
        summary: "AcoustID: on, with a pasted key", shown: [], hidden: ["connect", "disconnect"], open: true, pill: null },
      { name: "ended", link: { state: "ended", own_app_key: false }, status: "Not connected: lookups are off",
        summary: "AcoustID: not connected", shown: ["connect", "ended"], hidden: ["declined"], open: false,
        pill: "AcoustID connection ended",
        also: async (a) => {
          await expect(a.ended.getByText("Tracks stay unchecked until you connect again.")).toBeVisible();
          await expect(a.connect).toHaveText("Connect again…");
        } },
      // With its own application key, lookups go on without a user key: the
      // red line does not say tracks stay unchecked.
      { name: "ended, with an own application key", link: { state: "ended", own_app_key: true },
        status: "Lookups on, with your own application key and no user key", summary: "AcoustID: no user key",
        shown: ["ended", "noUserKey"], hidden: ["declined"], open: true, pill: "AcoustID connection ended",
        also: (a) => expect(a.ended.getByText("Tracks stay unchecked until you connect again.")).toBeHidden() },
      { name: "declined", link: { state: "declined", own_app_key: false }, status: "Not connected: lookups are off",
        summary: "AcoustID: not connected", shown: ["connect", "declined"], hidden: ["ended"], open: false, pill: null },
    ];
    for (const c of cases) {
      test(c.name, async ({ page }) => {
        await acoustidAnswers(page, () => ({ acoustid_link: c.link }));
        const a = acoustid(page);
        await openPlaylists(page);
        await expect(header(page, "playlists")).toContainText(c.summary);
        if (c.pill) await expect(header(page, "playlists").getByText(c.pill)).toBeVisible();
        else await expect(header(page, "playlists").getByText(/^AcoustID (asks|connection)/)).toHaveCount(0);
        await header(page, "playlists").click();
        await expect(a.status).toContainText(c.status);
        for (const el of c.shown) await expect(a[el], el).toBeVisible();
        for (const el of c.hidden) await expect(a[el], el).toBeHidden();
        await expect(a.advanced).toHaveJSProperty("open", c.open);
        if (c.also) await c.also(a);
        // The connection is not a setting: it leaves no change to save.
        await expect(header(page, "playlists").getByText("Unsaved change")).toBeHidden();
      });
    }
  });

  test("a key AcoustID refused is marked where it is set, and on the section header", async ({ page }) => {
    let answer = {};
    await acoustidAnswers(page, () => answer);
    const a = acoustid(page);
    const open = async (link, refused) => {
      answer = { acoustid_link: { ...link, refused } };
      await openPlaylists(page);
    };

    await open({ state: "pasted", own_app_key: true }, { key: "app", code: 4 });
    await expect(header(page, "playlists")).toContainText("AcoustID refuses the application key");
    await header(page, "playlists").click();
    await expect(a.advanced).toHaveJSProperty("open", true);
    await expect(a.refusedApp).toHaveText("AcoustID refuses this application key, so tracks stay unchecked. Replace it here.");
    await expect(a.refusedUser).toBeHidden();

    await open({ state: "pasted", own_app_key: false }, { key: "user", code: 6 });
    await expect(header(page, "playlists")).toContainText("AcoustID refuses the user key");
    await header(page, "playlists").click();
    await expect(a.refusedUser).toHaveText("AcoustID refuses this user key, so tracks stay unchecked. Replace it here.");
    await expect(a.refusedApp).toBeHidden();
    await expect(a.refusedConnected).toBeHidden();

    await open({ state: "connected", own_app_key: false, connected_at: "2026-12-10T20:34:00+00:00" }, { key: "user", code: 6 });
    await header(page, "playlists").click();
    await expect(a.refusedConnected).toBeVisible();
    // The error 21 line is for no user key at all, and the pasted key's line
    // for a pasted key: open the fold, or it is hidden whatever it says.
    await expect(a.refusedNone).toBeHidden();
    await a.advanced.locator("summary").click();
    await expect(page.locator("#cfg-acoustid-user-key")).toBeVisible();
    await expect(a.refusedUser).toBeHidden();

    // Error 21: no user key at all. The answer is to connect.
    await open({ state: "none", own_app_key: true }, { key: "user", code: 21 });
    await expect(header(page, "playlists")).toContainText("AcoustID asks you to connect");
    await expect(header(page, "playlists")).not.toContainText("AcoustID asks for a user key");
    await header(page, "playlists").click();
    await expect(a.refusedNone).toHaveText(
      "AcoustID refuses lookups without a user key, so tracks stay unchecked. Connect AcoustID, or paste a user key below.");
    await expect(a.noUserKey).toBeHidden();
    await expect(a.connect).toBeVisible();
  });

  test("Connect shows the code, then the connection once approved; Cancel drops it", async ({ page, context }) => {
    // AcoustID is answered here: the e2e server has no way out.
    const expires = new Date(Date.now() + 14.5 * 60000).toISOString();
    const pending = { state: "pending", own_app_key: false, code: "WT14-9E3S", url: "/acoustid-approve.invalid", expires };
    let linkAnswer = pending;
    const calls = [];
    await page.route("**/api/admin/acoustid/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      calls.push(`${route.request().method()} ${path}`);
      if (path.endsWith("/connect")) return route.fulfill({ json: pending });
      if (path.endsWith("/disconnect")) return route.fulfill({ json: { state: "none", own_app_key: false } });
      return route.fulfill({ json: linkAnswer });
    });
    await openPlaylists(page);
    await header(page, "playlists").click();
    const a = acoustid(page);
    const opened = context.waitForEvent("page");
    await a.connect.click();
    // The tab opened during the click goes to the link AcoustID gave.
    const tab = await opened;
    await expect.poll(() => tab.url()).toContain("/acoustid-approve.invalid");
    await tab.close();
    await expect(a.waiting).toBeVisible();
    await expect(page.getByTestId("acoustid-code")).toHaveText("WT14-9E3S");
    await expect(a.waiting).toContainText(/\(in 15 minutes\)/);
    await expect(a.waiting.getByRole("link", { name: "Open acoustid.org again" })).toHaveAttribute("href", pending.url);
    await expect(a.status).toContainText("Waiting for your approval at acoustid.org");
    await expect(header(page, "playlists")).toContainText("AcoustID: waiting for approval");
    await expect(a.connect).toBeHidden();
    await expect(a.advanced).toBeHidden();

    // Approved at acoustid.org: the page asks again by itself.
    linkAnswer = { state: "connected", own_app_key: false, connected_at: new Date().toISOString() };
    await expect(a.status).toContainText("Connected on", { timeout: 10000 });
    await expect(a.waiting).toHaveCount(0);
    expect(calls.filter((c) => c === "GET /api/admin/acoustid/link").length).toBeGreaterThan(0);

    // Connect again, then Cancel while it waits.
    linkAnswer = pending;
    await a.disconnect.click();
    await expect(a.connect).toBeVisible();
    page.once("popup", (p) => p.close());
    await a.connect.click();
    await expect(a.waiting).toBeVisible();
    await page.getByTestId("acoustid-cancel").click();
    await expect(a.waiting).toHaveCount(0);
    await expect(a.status).toContainText("Not connected: lookups are off");
    expect(calls.filter((c) => c === "POST /api/admin/acoustid/disconnect")).toHaveLength(2);
  });

  // Answers Connect with a waiting link, Disconnect with no key, and the
  // page's own checks with whatever `link()` gives.
  async function acoustidLinkAnswers(page, { pending, link, disconnected }) {
    await page.route("**/api/admin/acoustid/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith("/connect")) return route.fulfill({ json: pending });
      if (path.endsWith("/disconnect")) return route.fulfill({ json: disconnected });
      return route.fulfill({ json: link() });
    });
  }
  const waitingLink = (own_app_key, refused) => ({
    state: "pending", own_app_key, refused, code: "WT14-9E3S", url: "/acoustid-approve.invalid",
    expires: new Date(Date.now() + 14.5 * 60000).toISOString(),
  });

  test("connecting clears the refusal for no user key, without a reload", async ({ page }) => {
    const refused = { key: "user", code: 21 };
    const pending = waitingLink(true, refused);
    let link = pending;
    await acoustidAnswers(page, () => ({ acoustid_link: { state: "none", own_app_key: true, refused } }));
    await acoustidLinkAnswers(page, { pending, link: () => link });
    await openPlaylists(page);
    await header(page, "playlists").click();
    const a = acoustid(page);
    const pill = header(page, "playlists").getByText("AcoustID asks you to connect");
    await expect(a.refusedNone).toBeVisible();
    await expect(pill).toBeVisible();
    page.once("popup", (p) => p.close());
    await a.connect.click();
    await expect(a.waiting).toBeVisible();
    link = { state: "connected", own_app_key: true, connected_at: new Date().toISOString(), refused: null };
    await expect(a.status).toContainText("Connected on", { timeout: 10000 });
    await expect(a.refusedNone).toBeHidden();
    await expect(pill).toHaveCount(0);
    await expect(header(page, "playlists").getByText("Unsaved change")).toBeHidden();
  });

  test("a new connection doesn't bring back the refusal of the last key", async ({ page }) => {
    const pending = waitingLink(false, null);
    let link = pending;
    await acoustidAnswers(page, () => ({ acoustid_link: {
      state: "connected", own_app_key: false, connected_at: "2026-12-10T20:34:00+00:00", refused: { key: "user", code: 6 } } }));
    await acoustidLinkAnswers(page, { pending, link: () => link, disconnected: { state: "none", own_app_key: false, refused: null } });
    await openPlaylists(page);
    await header(page, "playlists").click();
    const a = acoustid(page);
    const pill = header(page, "playlists").getByText("AcoustID refuses the user key");
    await expect(a.refusedConnected).toBeVisible();
    await expect(pill).toBeVisible();
    await a.disconnect.click();
    await expect(a.connect).toBeVisible();
    await expect(pill).toHaveCount(0);
    page.once("popup", (p) => p.close());
    await a.connect.click();
    await expect(a.waiting).toBeVisible();
    link = { state: "connected", own_app_key: false, connected_at: new Date().toISOString(), refused: null };
    await expect(a.status).toContainText("Connected on", { timeout: 10000 });
    await expect(a.refusedConnected).toBeHidden();
    await expect(pill).toHaveCount(0);
    await expect(header(page, "playlists").getByText("Unsaved change")).toBeHidden();
  });

  test("saving a pasted key shows it in use, and asks for the notices again", async ({ page }) => {
    let saved = false;
    let notices = 0;
    await page.route("**/api/admin/config", async (route) => {
      // The save is answered here, so the server's settings stay as they are.
      if (route.request().method() === "PUT") saved = true;
      const response = await page.request.get("/api/admin/config");
      const link = saved ? { state: "pasted", own_app_key: true, refused: null }
        : { state: "none", own_app_key: true, refused: { key: "user", code: 21 } };
      return route.fulfill({ json: {
        ...(await response.json()), acoustid_user_key: saved ? "pasted-example" : "", acoustid_link: link } });
    });
    await page.route("**/api/notifications", (route) => {
      if (saved) notices += 1;
      return route.continue();
    });
    await openPlaylists(page);
    await header(page, "playlists").click();
    const a = acoustid(page);
    await expect(a.refusedNone).toBeVisible();
    await page.locator("#cfg-acoustid-user-key").fill("pasted-example");
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect(a.status).toContainText("Lookups on, with the user key pasted below");
    await expect(a.refusedNone).toBeHidden();
    await expect(header(page, "playlists").getByText("Unsaved change")).toBeHidden();
    await expect.poll(() => notices).toBeGreaterThan(0);
  });

  test("coming back from acoustid.org asks at once, not at the next check", async ({ page }) => {
    // The page's 5 s checks never fire here: only asking at once can answer.
    await page.addInitScript(() => {
      const real = window.setTimeout;
      window.setTimeout = (fn, ms, ...args) => (ms === 5000 ? 0 : real(fn, ms, ...args));
    });
    await acoustidAnswers(page, () => ({ acoustid_link: waitingLink(false, null) }));
    await acoustidLinkAnswers(page, { link: () => (
      { state: "connected", own_app_key: false, connected_at: new Date().toISOString(), refused: null }) });
    await openPlaylists(page);
    await header(page, "playlists").click();
    await expect(acoustid(page).status).toContainText("Connected on");
  });

  test("a Connect AcoustID refuses says so beside the button, and closes the tab it opened", async ({ page, context }) => {
    await page.route("**/api/admin/acoustid/connect", (route) =>
      route.fulfill({ status: 502, json: { error: "AcoustID did not give a link. Try again in a moment." } }));
    await openPlaylists(page);
    await header(page, "playlists").click();
    const opened = context.waitForEvent("page");
    await acoustid(page).connect.click();
    const tab = await opened;
    await expect(page.getByTestId("acoustid-error")).toHaveText("AcoustID did not give a link. Try again in a moment.");
    await expect.poll(() => tab.isClosed()).toBe(true);
    await expect(acoustid(page).waiting).toHaveCount(0);
  });

  test("a failed save opens the section holding the bad field and focuses it", async ({ page }) => {
    await gotoConfig(page);
    await page.evaluate(() => {
      const d = window.Alpine.$data(document.querySelector("[x-data]"));
      d.setAllSections('config', false);
      d.adminConfig.lastfm_api_base = "http//not-a-url";
    });
    await expect(body(page, "listening")).toBeHidden();
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect(body(page, "listening")).toBeVisible();
    await expect(page.locator('[x-model="adminConfig.lastfm_api_base"]')).toBeFocused();
    await expect(page.getByRole("alert")).toContainText("Last.fm API base URL");
    await expect(header(page, "listening")).toContainText("A field to fix");
  });

  test("a refused mirror location opens Playlists and focuses the field", async ({ page }) => {
    // Refused by its own rule, whatever the stack's mirror folder is.
    await gotoConfig(page);
    await page.evaluate(() => window.Alpine.$data(document.querySelector("[x-data]")).setAllSections('config', false));
    await header(page, "playlists").click();
    // The folder target shows only once it's set up, or added.
    if (await page.locator('[data-mirror-target="folder"]').isHidden()) {
      await page.locator("[data-mirror-add]").click();
      await page.locator("[data-mirror-add-dialog]").getByRole("button", { name: /^A folder of \.m3u files/ }).click();
    }
    await page.getByLabel("Location inside the music share").fill("../Music");
    await page.evaluate(() => window.Alpine.$data(document.querySelector("[x-data]")).setAllSections('config', false));
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect(body(page, "playlists")).toBeVisible();
    await expect(page.getByLabel("Location inside the music share")).toBeFocused();
    await expect(page.getByRole("alert")).toContainText('no ".." and no backslash');
    const saved = await (await page.request.get("/api/admin/config")).json();
    expect(saved.mirror_share_location).toBe("");
  });

  test("phones may send to Last.fm only once the Last.fm API account is there", async ({ page }) => {
    await gotoConfig(page);
    await header(page, "listening").click();
    const block = page.locator("[data-lastfm-phones]");
    const box = block.getByRole("checkbox", { name: "Phones may send to Last.fm with this server's Last.fm app" });
    await expect(box).toBeVisible();
    await expect(box).not.toBeChecked();
    await expect(box).toBeDisabled();
    await expect(block).toContainText("Anyone who can read such a phone's storage could use the secret.");
    await page.locator("#cfg-lastfm-app-key").fill("e2e-app-key");
    await expect(box).toBeDisabled();
    await page.locator("#cfg-lastfm-app-secret").fill("e2e-app-secret");
    await expect(box).toBeEnabled();
    await box.check();
    // Not saved: the tick shows as an unsaved change on its section.
    await expect(header(page, "listening")).toContainText("Unsaved");
  });
});
