// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");

// A device's player profile: where and how its playlists are written. When
// the client finds a player's folder on the card, the device suggests the
// profile until someone chooses; it never switches by itself. The choice
// shows as a badge, and the device editor changes it.

async function makeDevice(page, name) {
  const created = await page.request.post("/api/devices", { data: { name, device_type: "dap" } });
  expect(created.ok()).toBeTruthy();
  return created.json();
}

async function cardHasFolder(page, device) {
  const resp = await page.request.post("/api/device/storage", {
    data: { free_bytes: 1, total_bytes: 2, found_markers: ["playlist_data"] },
    headers: { Authorization: `Bearer ${device.token}` },
  });
  expect(resp.ok()).toBeTruthy();
}

async function openDevices(page) {
  await page.goto("/#/home");
  await page.evaluate(async () => {
    const a = window.Alpine.$data(document.querySelector("[x-data]"));
    a.goToTab("devices");
    await a.loadDevices();
  });
}

const stored = async (page, id) => (await (await page.request.get("/api/devices")).json()).find((d) => d.id === id);
// The same device as the page's own list holds it. Saving closes the editor
// and then reloads that list, so the server can hold a change before the
// page does; anything read from the page after a save waits for this.
const listed = (page, id) => page.evaluate((id) => {
  const d = window.Alpine.$data(document.querySelector("[x-data]")).devices.find((x) => x.id === id);
  return d ? { name: d.name, player_profile: d.player_profile } : null;
}, id);

function card(page, device) {
  return page.locator(`[data-testid="device-card"][data-device-id="${device.id}"]`);
}

// Each test's device is deleted even when the test fails: a leftover one
// would show up in every later spec's device lists.
function withDevice(name, body) {
  return async ({ page }) => {
    const device = await makeDevice(page, name);
    try {
      await body(page, device);
    } finally {
      await page.request.delete(`/api/devices/${device.id}`);
    }
  };
}

test.describe("device player profile", () => {
  test("the suggestion waits for a choice: Keep ends it, Write sets the badge", withDevice("Hidizs card A", async (page, device) => {
    await cardHasFolder(page, device);
    await openDevices(page);
    const suggestion = card(page, device).locator("[data-player-profile-suggestion]");
    await expect(suggestion).toBeVisible();
    await expect(suggestion).toContainText("This card is in a Hidizs player");
    expect((await stored(page, device.id)).player_profile).toBe(null); // a suggestion only

    await suggestion.getByRole("button", { name: "Keep the standard format" }).click();
    await expect.poll(async () => (await stored(page, device.id)).player_profile).toBe("standard");
    await expect(suggestion).toBeHidden();
    await expect(card(page, device).locator("[data-player-profile-badge]")).toBeHidden();

    // Chosen again from nothing: Write sets it, and the badge says so.
    await page.request.patch(`/api/devices/${device.id}`, { data: { player_profile: null } });
    await openDevices(page);
    await expect(suggestion).toBeVisible();
    await suggestion.getByRole("button", { name: "Write playlists for the Hidizs" }).click();
    await expect.poll(async () => (await stored(page, device.id)).player_profile).toBe("hidizs");
    await expect(suggestion).toBeHidden();
    await expect(card(page, device).locator("[data-player-profile-badge]")).toBeVisible();
    await expect(card(page, device).locator("[data-player-profile-badge]")).toHaveText("Hidizs playlists");

  }));

  for (const scheme of ["light", "dark"]) {
    test.describe(scheme, () => {
      test.use({ colorScheme: scheme });
      test(`the suggestion and the badge have no WCAG A/AA violations (${scheme})`, withDevice("Hidizs card E", async (page, device) => {
        await cardHasFolder(page, device);
        await openDevices(page);
        const shown = card(page, device);
        await expect(shown.locator("[data-player-profile-suggestion]")).toBeVisible();
        // The badge beside it, on a second device whose profile is chosen.
        const other = await makeDevice(page, "Hidizs card F");
        try {
          await page.request.patch(`/api/devices/${other.id}`, { data: { player_profile: "hidizs" } });
          await openDevices(page);
          await expect(card(page, other).locator("[data-player-profile-badge]")).toBeVisible();
          const results = await new AxeBuilder({ page })
            .include(`[data-testid="device-card"][data-device-id="${device.id}"]`)
            .include(`[data-testid="device-card"][data-device-id="${other.id}"]`)
            .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
          expect(results.violations).toEqual([]);
        } finally {
          await page.request.delete(`/api/devices/${other.id}`);
        }
      }));
    });
  }

  test("a card with no player folder suggests nothing", withDevice("Hidizs card B", async (page, device) => {
    const reported = await page.request.post("/api/device/storage", {
      data: { free_bytes: 1, total_bytes: 2, found_markers: [] },
      headers: { Authorization: `Bearer ${device.token}` },
    });
    expect(reported.ok()).toBeTruthy();
    await openDevices(page);
    // The control: the device is listed, with its (hidden) suggestion.
    const listed = card(page, device);
    await expect(listed).toBeVisible();
    await expect(listed.locator("[data-player-profile-suggestion]")).toHaveCount(1);
    await expect(listed.locator("[data-player-profile-suggestion]")).toBeHidden();
  }));

  test("the editor changes the profile, and saving a name records no choice", withDevice("Hidizs card C", async (page, device) => {
    await cardHasFolder(page, device);
    await openDevices(page);
    const edit = async () => page.evaluate((id) => {
      const a = window.Alpine.$data(document.querySelector("[x-data]"));
      a.startEditDevice(a.devices.find((d) => d.id === id));
    }, device.id);
    const picker = page.locator('select[aria-label="Playlists"]');

    await edit();
    await expect(picker).toHaveValue("standard"); // nothing chosen reads as standard
    await page.locator('input[aria-label="Name"]').fill("Hidizs card D");
    await page.getByRole("button", { name: "Save" }).first().click();
    await expect.poll(async () => (await stored(page, device.id)).name).toBe("Hidizs card D");
    await expect.poll(async () => (await listed(page, device.id)).name).toBe("Hidizs card D");
    expect((await stored(page, device.id)).player_profile).toBe(null); // the suggestion stays
    await expect(card(page, device).locator("[data-player-profile-suggestion]")).toBeVisible();

    await edit();
    await picker.selectOption("hidizs");
    await page.getByRole("button", { name: "Save" }).first().click();
    await expect.poll(async () => (await stored(page, device.id)).player_profile).toBe("hidizs");
    await expect.poll(async () => (await listed(page, device.id)).player_profile).toBe("hidizs");

    await edit();
    await expect(picker).toHaveValue("hidizs");
    await picker.selectOption("standard");
    await page.getByRole("button", { name: "Save" }).first().click();
    await expect.poll(async () => (await stored(page, device.id)).player_profile).toBe("standard");

  }));
});
