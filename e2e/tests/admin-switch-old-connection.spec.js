// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");

// Change library source, the last two steps: what still uses the connection
// being left, and keeping or removing it. The server's answers are given
// here; what it forgets is route-tested. The library source never changes.

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const OLD = { linked: true, mirror: false, members: [], keep: false };
const MEMBERS = [{ id: 7, name: "alice" }, { id: 8, name: "bob" }];

const dialog = (page) => page.getByTestId("switch-flow");
const block = (page) => page.getByTestId("switch-old");
const keep = (page) => block(page).getByRole("radio", { name: /^Keep it/ });
const remove = (page) => block(page).getByRole("radio", { name: /^Remove it/ });

// The dialog at its review step, leaving `from` with `old` as its
// connection. Answers the bodies sent to the switch.
async function review(page, from, old, forgotten = null) {
  const sent = [];
  const preview = {
    from, carried: { count: 0, titles: [], ids: [], status: "ok" },
    removed: { count: 0, titles: [], mirrored: 0 }, devices: [], kept: {}, old_connection: old,
  };
  await page.route("**/api/admin/provider/switch**", async (route) => {
    const name = new URL(route.request().url()).pathname.split("/").pop();
    if (name === "test") return route.fulfill({ json: { ok: true, state: "paired" } });
    if (name === "preview") return route.fulfill({ json: preview });
    sent.push(route.request().postDataJSON());
    return route.fulfill({ json: { ...preview, forgotten, provider: "subsonic", sync: { status: "already_running" } } });
  });
  await page.goto("/#/admin");
  await page.waitForFunction(
    () => window.Alpine && !!window.Alpine.$data(document.querySelector("[x-data]")));
  await page.evaluate(async (provider) => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    d.goToTab("admin");
    d.setSubTab("admin", "config");
    await Promise.all([d.loadAdminConfig(), d.loadProviderStatus()]);
    d.adminConfig.provider = provider;
    d.openSwitchFlow();
  }, from);
  await dialog(page).getByLabel("Subsonic", { exact: false }).check();
  await dialog(page).getByRole("button", { name: "Next" }).click();
  await dialog(page).getByLabel("Server URL").fill("http://navidrome.example");
  await dialog(page).getByLabel("Username").fill("alice");
  await dialog(page).getByLabel("Password").fill("pw");
  await dialog(page).getByRole("button", { name: "Test connection" }).click();
  await dialog(page).getByRole("button", { name: "Next" }).click();
  await expect(dialog(page).getByTestId("switch-removed")).toBeVisible();
  return sent;
}

const confirm = (page) => dialog(page).getByRole("button", { name: /^Switch to / }).click();

async function scan(page, theme) {
  await page.evaluate((t) => document.documentElement.setAttribute("data-theme", t), theme);
  const results = await new AxeBuilder({ page }).include("[data-testid=switch-flow]").withTags(WCAG).analyze();
  expect(results.violations.map((r) => `${r.id}: ${r.nodes.map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
}

test.describe("Change library source: the old connection", () => {
  test("nothing uses it: removing is preselected, and sent", async ({ page }) => {
    const sent = await review(page, "plex", OLD, { linked: true, signed_out: null, members: [] });
    await expect(block(page)).toContainText("Trobar's connection to Plex");
    await expect(block(page)).toContainText("Nothing uses it once");
    await expect(remove(page)).toBeChecked();
    await expect(block(page)).toContainText("Trobar stays listed in your Plex account until you remove it there");
    await confirm(page);
    await expect(page.getByTestId("switch-old-done")).toContainText("Trobar forgot its key to Plex.");
    expect(sent[0].old_connection).toEqual({ remove: true, members: [] });
  });

  test("members use it: keeping is preselected, and sends nothing", async ({ page }) => {
    const sent = await review(page, "plex", { ...OLD, members: MEMBERS, keep: true });
    await expect(keep(page)).toBeChecked();
    await expect(block(page)).toContainText("2 members connected their own Plex account on their Profile: alice and bob.");
    await confirm(page);
    await expect(page.getByTestId("switch-done")).toBeVisible();
    await expect(page.getByTestId("switch-old-done")).toBeHidden();
    expect(sent[0]).not.toHaveProperty("old_connection");
  });

  test("removing it with members sends those named, and says whose were forgotten", async ({ page }) => {
    const sent = await review(page, "plex", { ...OLD, members: MEMBERS, mirror: true, keep: true },
      { linked: true, signed_out: null, members: ["alice", "bob"] });
    await expect(block(page)).toContainText("these members': alice and bob.");
    await expect(block(page)).toContainText("Leave it in your own account: the mirror needs it.");
    await remove(page).check();
    await confirm(page);
    const done = page.getByTestId("switch-old-done");
    await expect(done).toContainText("Trobar forgot its connection to Plex.");
    await expect(done).toContainText("these members' Plex keys: alice and bob.");
    expect(sent[0].old_connection).toEqual({ remove: true, members: [7, 8] });
  });

  test("a mirror alone preselects removing, and says to leave Trobar in the Plex account", async ({ page }) => {
    await review(page, "plex", { ...OLD, mirror: true });
    await expect(remove(page)).toBeChecked();
    await expect(block(page)).toContainText("Your playlist mirror to Plex has its own connection.");
    await expect(block(page)).toContainText("Leave Trobar under Authorized Devices");
  });

  test("Jellyfin that didn't answer: the last step says to remove Trobar there", async ({ page }) => {
    await review(page, "jellyfin", OLD, { linked: true, signed_out: false, members: [] });
    await expect(block(page)).toContainText("Trobar signs out of Jellyfin");
    await confirm(page);
    await expect(page.getByTestId("switch-old-done")).toContainText("couldn't sign out there");
  });

  test("Music Assistant: keeping is preselected, since it is still synced", async ({ page }) => {
    await review(page, "music_assistant", { ...OLD, linked: false, mirror: true, keep: true });
    await expect(keep(page)).toBeChecked();
    await expect(block(page)).toContainText("whatever the library source is.");
    await expect(block(page)).toContainText("Mirroring to it stops.");
  });

  const again = async (page) => {
    await dialog(page).getByRole("button", { name: "Back" }).click();
    await dialog(page).getByRole("button", { name: "Next" }).click();
    await expect(block(page)).toContainText("2 members connected");
  };

  test("members who connect in between: an untouched choice becomes keeping", async ({ page }) => {
    const old = { ...OLD };
    await review(page, "plex", old);
    await expect(remove(page)).toBeChecked();
    Object.assign(old, { members: MEMBERS, keep: true });
    await again(page);
    await expect(keep(page)).toBeChecked();
  });

  test("members who connect in between: a picked removal stays, and names them", async ({ page }) => {
    const old = { ...OLD };
    await review(page, "plex", old);
    await keep(page).check();
    await remove(page).check();
    Object.assign(old, { members: MEMBERS, keep: true });
    await again(page);
    await expect(remove(page)).toBeChecked();
    await expect(block(page)).toContainText("these members': alice and bob.");
  });

  test("the removed source's own fields are read again, other unsaved ones stay", async ({ page }) => {
    await review(page, "emby", { ...OLD, linked: false }, { linked: false, signed_out: null, members: [] });
    const config = (values) => page.evaluate((v) => {
      const c = window.Alpine.$data(document.querySelector("[x-data]")).adminConfig;
      Object.assign(c, v);
      return { emby: c.emby_url, lms: c.lms_url };
    }, values);
    await config({ emby_url: "http://typed.example", lms_url: "http://typed.example" });
    await confirm(page);
    await expect(page.getByTestId("switch-old-done")).toBeVisible();
    await expect.poll(async () => (await config({})).emby).not.toBe("http://typed.example");
    await expect.poll(async () => (await config({})).lms).toBe("http://typed.example");
  });

  test("a choice stays when the review is read again", async ({ page }) => {
    await review(page, "plex", OLD);
    await keep(page).check();
    await dialog(page).getByRole("button", { name: "Back" }).click();
    await dialog(page).getByRole("button", { name: "Next" }).click();
    await expect(keep(page)).toBeChecked();
  });

  test("no connection to leave: nothing is asked", async ({ page }) => {
    const sent = await review(page, "filesystem", null);
    await expect(block(page)).toHaveCount(0);
    await confirm(page);
    await expect(page.getByTestId("switch-done")).toBeVisible();
    expect(sent[0]).not.toHaveProperty("old_connection");
  });

  for (const theme of ["light", "dark"]) {
    test(`accessible, ${theme}`, async ({ page }) => {
      await review(page, "plex", { ...OLD, members: MEMBERS, mirror: true, keep: true });
      await scan(page, theme);
    });
  }
});
