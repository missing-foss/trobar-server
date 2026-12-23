// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { openProfileSections } = require("../support/profile");
const AxeBuilder = require("../support/axe");
const { trackFetches, settled } = require("../support/settle");

// A member confirms their own Jellyfin user on Profile by Quick Connect
// (jellyfin_member.py). The e2e stack has no Jellyfin, so the profile and the
// Jellyfin routes are mocked answers.

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
// expires is read each time the answer is sent, not once when the file loads:
// a test that ran over 30 s after loading saw "in 9 minutes".
const PENDING = { state: "pending", code: "207551", get expires() { return new Date(Date.now() + 9.5 * 60_000).toISOString(); }, mapped: false };
const CONFIRMED = { state: "confirmed", account: "bob", confirmed_at: "2026-12-10T10:00:00+00:00" };
const MAPPED = { state: "mapped" };
const card = (page) => page.locator('[data-streaming-card="jellyfin"]');

// The page as the server would show it; `link` may be a function, asked
// each time. `answers` replaces a route's answer
// by "METHOD name" ("POST confirm", "GET confirm", "DELETE confirm",
// "DELETE jellyfin"); `calls` collects each Jellyfin route the page calls.
async function jellyfinProfile(page, link, extra = {}, answers = {}) {
  const calls = [];
  let current = link;
  const now = () => (typeof current === "function" ? current() : current);
  await page.route("**/api/profile", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), jellyfin_available: true,
      jellyfin_member: now(), jellyfin_playlists_owned: 4, ...extra } });
  });
  await page.route("**/api/profile/jellyfin**", async (route) => {
    const req = route.request();
    const key = `${req.method()} ${new URL(req.url()).pathname.split("/").pop()}`;
    calls.push(key);
    const answer = answers[key];
    if (typeof answer === "function") return answer(route);
    if (answer) return route.fulfill(answer);
    if (key === "DELETE jellyfin") {
      current = { state: "none" };
      const profile = await (await page.request.get("/api/profile")).json();
      return route.fulfill({ json: { ...profile, jellyfin_available: true, jellyfin_member: current,
        jellyfin_playlists_owned: 0, ...extra } });
    }
    if (key === "DELETE confirm") {
      current = now().mapped ? MAPPED : { state: "none" };
      return route.fulfill({ json: current });
    }
    return route.fulfill({ json: key === "POST confirm" ? PENDING : now() });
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

async function addJellyfin(page) {
  await page.locator("[data-streaming-add]").click();
  await page.locator("[data-streaming-add-dialog]").getByRole("button", { name: /^Jellyfin/ }).click();
}

test.describe("Jellyfin on Profile", () => {
  test("not offered when members can't confirm, even with a match", async ({ page }) => {
    await jellyfinProfile(page, MAPPED, { jellyfin_available: false });
    await expect(card(page)).toBeHidden();
    const add = page.locator("[data-streaming-add]");
    if (await add.isVisible()) {
      await add.click();
      await expect(page.locator("[data-streaming-add-dialog]").getByRole("button", { name: /^Jellyfin/ })).toHaveCount(0);
    }
  });

  test("Add a streaming account → Jellyfin shows the code, and the card waits", async ({ page }) => {
    const calls = await jellyfinProfile(page, { state: "none" });
    await expect(card(page)).toBeHidden();
    await addJellyfin(page);
    await expect(page.getByTestId("jellyfin-member-waiting")).toBeVisible();
    expect(calls.filter((c) => c === "POST confirm")).toHaveLength(1);
    await expect(card(page).locator("[data-jellyfin-member-status]")).toHaveText("Waiting for you to approve the code");
    await expect(page.getByTestId("jellyfin-member-code")).toHaveText("207 551");
    await expect(page.getByTestId("jellyfin-member-waiting")).toContainText(/The code expires at .* \(in 10 minutes\)\./);
    await expect(card(page)).toContainText("Trobar keeps no key of yours");
  });

  test("a waiting card turns confirmed by itself", async ({ page }) => {
    let approved = false;
    // The count the server gives changes at approval: only a reload shows it.
    const calls = await jellyfinProfile(page, () => (approved ? CONFIRMED : PENDING),
      { get jellyfin_playlists_owned() { return approved ? 4 : 0; } });
    await expect(page.getByTestId("jellyfin-member-waiting")).toBeVisible();
    approved = true;
    await expect(card(page).locator("[data-jellyfin-member-status]"))
      .toHaveText(/^Your Jellyfin account: bob, confirmed /, { timeout: 10_000 });
    expect(calls).toContain("GET confirm");
    await expect(page.getByTestId("jellyfin-member-waiting")).toBeHidden();
    // The profile reloads, so the playlist count follows.
    await expect(card(page)).toContainText("4 of your Jellyfin playlists sync as yours.");
  });

  test("Cancel drops the code and the card goes", async ({ page }) => {
    const calls = await jellyfinProfile(page, PENDING);
    await card(page).locator("[data-jellyfin-member-cancel]").click();
    await expect(card(page)).toBeHidden();
    // A waiting card asks again every 3 s, so on a slow run a check can come
    // before the click: what Cancel itself sends is the DELETE alone, and
    // nothing follows it.
    expect(calls.filter((c) => c !== "GET confirm")).toEqual(["DELETE confirm"]);
    expect(calls.slice(calls.indexOf("DELETE confirm"))).toEqual(["DELETE confirm"]);
  });

  test("Cancel while already matched goes back to the match", async ({ page }) => {
    await jellyfinProfile(page, { ...PENDING, mapped: true });
    await card(page).locator("[data-jellyfin-member-cancel]").click();
    await expect(card(page).locator("[data-jellyfin-member-status]")).toHaveText("An administrator matched a Jellyfin account to you");
  });

  test("confirmed: who, how many playlists, Remove on the right as on Navidrome's card", async ({ page }) => {
    const calls = await jellyfinProfile(page, CONFIRMED);
    await expect(card(page).locator("[data-jellyfin-member-status]")).toHaveText(/^Your Jellyfin account: bob, confirmed .*2026$/);
    await expect(card(page)).toContainText("4 of your Jellyfin playlists sync as yours.");
    await expect(card(page).locator("[data-jellyfin-member-confirm]")).toBeHidden();
    await expect(page.locator('[data-profile-section="streaming"]')).toContainText("Jellyfin: bob");
    await expect(page.locator("[data-streaming-empty]")).toBeHidden();
    const remove = await card(page).locator("[data-jellyfin-member-remove]").boundingBox();
    const box = await card(page).boundingBox();
    expect(box.x + box.width - (remove.x + remove.width)).toBeLessThan(40);
    await card(page).locator("[data-jellyfin-member-remove]").click();
    await expect(card(page)).toBeHidden();
    expect(calls).toEqual(["DELETE jellyfin"]);
  });

  test("matched by an administrator: says so, offers to confirm it in the row under the status", async ({ page }) => {
    const calls = await jellyfinProfile(page, MAPPED);
    await expect(card(page).locator("[data-jellyfin-member-status]")).toHaveText("An administrator matched a Jellyfin account to you");
    await expect(card(page)).toContainText("4 of your Jellyfin playlists sync as yours.");
    const confirm = card(page).locator("[data-jellyfin-member-confirm]");
    await expect(confirm).toHaveText("Confirm it's yours…");
    const status = await card(page).locator("[data-jellyfin-member-status]").boundingBox();
    const button = await confirm.boundingBox();
    const box = await card(page).boundingBox();
    expect(button.y).toBeGreaterThan(status.y + status.height - 1);
    expect(button.x - box.x).toBeLessThan(40);
    await expect(card(page).locator("[data-jellyfin-member-remove]")).toBeVisible();
    await confirm.click();
    await expect(page.getByTestId("jellyfin-member-code")).toHaveText("207 551");
    expect(calls).toEqual(["POST confirm"]);
  });

  for (const [state, text] of [
    ["taken", "already another member's here"],
    ["household", "the Jellyfin account Trobar reads the library or writes its mirror copies with"],
  ]) {
    test(`refused as ${state}: says why, offers Try again, and Remove clears only the refusal`, async ({ page }) => {
      const calls = await jellyfinProfile(page, { state, at: "2026-12-11T10:00:00+00:00", mapped: false });
      await expect(page.getByTestId("jellyfin-member-refused")).toContainText(text);
      await expect(card(page).locator("[data-jellyfin-member-confirm]")).toHaveText("Try again…");
      await card(page).locator("[data-jellyfin-member-remove]").click();
      await expect(card(page)).toBeHidden();
      expect(calls).toEqual(["DELETE confirm"]);
    });
  }

  test("refused while matched: no Remove, so the match can't go by mistake; Cancel goes back to it", async ({ page }) => {
    const calls = await jellyfinProfile(page, { state: "taken", at: "", mapped: true });
    await expect(card(page).locator("[data-jellyfin-member-remove]")).toBeHidden();
    await card(page).locator("[data-jellyfin-member-dismiss]").click();
    await expect(card(page).locator("[data-jellyfin-member-status]")).toHaveText("An administrator matched a Jellyfin account to you");
    expect(calls).toEqual(["DELETE confirm"]);
  });

  test("a refused Confirm shows the server's message", async ({ page }) => {
    await jellyfinProfile(page, { state: "none" }, {}, {
      "POST confirm": { status: 409, json: { error: "Quick Connect is turned off on the Jellyfin server. Ask an administrator to turn it on." } },
    });
    await addJellyfin(page);
    await expect(page.getByTestId("jellyfin-member-error")).toHaveText(/^Quick Connect is turned off on the Jellyfin server\./);
    await expect(card(page).locator("[data-jellyfin-member-confirm]")).toHaveText("Confirm with Quick Connect…");
  });

  for (const mode of ["light", "dark"]) {
    test(`the card passes axe in each state, ${mode}`, async ({ page }) => {
      await jellyfinProfile(page, PENDING);
      for (const next of [PENDING, CONFIRMED, MAPPED, { state: "taken", at: "", mapped: false }]) {
        await page.evaluate((l) => window.Alpine.$data(document.body).setJellyfinMember(l), next);
        await expect(card(page)).toBeVisible();
        await scan(page, mode);
      }
    });
  }
});
