// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { trackFetches, settled } = require("../support/settle");

// #303/#501: the cross-surface staging basket, now per-device. Drives the
// real API (server-persisted, so this also proves the backend round-trip,
// not just optimistic UI state) and asserts on rendered output — the
// indicator count, the per-device panel sections, and the resulting
// `selections` after a section is sent.
//
// global-setup seeds an empty library (see e2e/README.md), so there's no real
// album/artist to click through Suggestions/Recently Added the way a human
// would. Staging is driven directly via POST /api/basket (with device_ids —
// #501 made staging choose its destination(s) up front) — legitimate here
// because what's under test is the basket's own plumbing (indicator, panel,
// per-section send, last-destination memory), not the surfaces that feed
// it, which #304's own suite already covers for rendering.

function appData(page, fn, arg) {
  return page.evaluate(
    ([body, a]) => {
      // eslint-disable-next-line no-new-func
      const f = new Function("app", "arg", body);
      return f(window.Alpine.$data(document.querySelector("[x-data]")), a);
    },
    [fn, arg ?? null],
  );
}

async function gotoHome(page) {
  await trackFetches(page);
  await page.goto("/#/home");
  await page.evaluate(() =>
    window.Alpine.$data(document.querySelector("[x-data]")).goToTab("home"));
  await settled(page);
}

async function stage(page, type, target, deviceId) {
  const resp = await page.request.post("/api/basket", {
    data: { type, target, device_ids: [deviceId] },
  });
  expect(resp.ok()).toBeTruthy();
}

test.describe("cross-surface staging basket (#303/#501)", () => {
  // The basket is server-side and per-user, not isolated between Playwright
  // browser contexts the way cookies/localStorage are. A leftover item from
  // an earlier test (in this file or another) throws off every count
  // assertion below (PR #421 review: cover-grid.spec.js's #415 test leaked
  // one in). This doesn't replace cleanup in the test that adds an item —
  // it's a backstop so a leak anywhere doesn't cascade into failures here.
  test.beforeEach(async ({ page }) => {
    await page.request.delete("/api/basket");
  });

  /** Holds GET /api/basket answers from now on; hold.release(i) lets the i-th go. */
  async function holdBasketLoads(page) {
    const held = [];
    await page.route("**/api/basket", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      // The slot is taken before the fetch, so held is in request order: two
      // fetches can finish in either order.
      const released = new Promise((resolve) => { held.push(resolve); });
      const response = await route.fetch();
      await released;
      await route.fulfill({ response });
    });
    return {
      release: (i) => held[i](),
      seen: async (n) => expect.poll(() => held.length).toBeGreaterThanOrEqual(n),
    };
  }

  test("an older basket answer arriving last doesn't bring sent items back", async ({ page }) => {
    const device = await (await page.request.post("/api/devices", { data: { name: "basket-race-device" } })).json();
    await stage(page, "album", "E2E Artist||E2E Album", device.id);
    await gotoHome(page);
    const basketButton = page.locator('[title="Basket"]');
    await expect(basketButton).toHaveText("1");
    await basketButton.click();
    const hold = await holdBasketLoads(page);
    // The older load: read before the send, answered after it.
    await page.evaluate(() => { window.olderLoad = window.Alpine.store("basket").load(); });
    await hold.seen(1);
    await page.getByRole("button", { name: "Send" }).click();
    await hold.seen(2);
    hold.release(1);
    await expect(basketButton).toBeHidden();
    hold.release(0);
    await page.evaluate(() => window.olderLoad);
    await expect(basketButton).toBeHidden();
    expect(await page.evaluate(() => window.Alpine.store("basket").count)).toBe(0);
    await page.request.delete(`/api/devices/${device.id}`);
  });

  test("an older load finishes only when the newest has", async ({ page }) => {
    await gotoHome(page);
    const hold = await holdBasketLoads(page);
    await page.evaluate(() => {
      window.done = [];
      window.Alpine.store("basket").load().then(() => window.done.push("older"));
      window.Alpine.store("basket").load().then(() => window.done.push("newest"));
    });
    await hold.seen(2);
    hold.release(0);
    await page.waitForTimeout(200);
    expect(await page.evaluate(() => window.done)).toEqual([]);
    hold.release(1);
    await expect.poll(() => page.evaluate(() => window.done.length)).toBe(2);
  });

  test("items staged for one device accumulate in its section, and sending it creates one selection per item", async ({ page }) => {
    const created = await page.request.post("/api/devices", {
      data: { name: "basket-test-device" },
    });
    expect(created.ok()).toBeTruthy();
    const device = await created.json();

    // Two different types, standing in for two different surfaces (an album
    // pick from a cover grid, an artist pick from the Library artist page) —
    // the point is that both land in the SAME device's section, unlike the
    // four separate selection buckets #304 dealt with.
    await stage(page, "album", "E2E Artist||E2E Album", device.id);
    await stage(page, "artist", "E2E Other Artist", device.id);

    await gotoHome(page);
    const basketButton = page.locator('[title="Basket"]');
    await expect(basketButton).toHaveText("2");

    await basketButton.click();
    const panelItems = page.locator("li").filter({ hasText: /E2E Album|E2E Other Artist/ });
    await expect(panelItems).toHaveCount(2);
    // The device name also appears in the device picker modal's own
    // (hidden) checkbox list AND in the Home dashboard's own "Devices"
    // widget, which is genuinely visible on this same page — :visible
    // alone doesn't disambiguate those from the basket panel's own
    // section header, so scope to the basket panel itself (the div whose
    // first child is the "Basket" heading).
    const basketPanel = page.locator('xpath=//h3[normalize-space(text())="Basket"]/..');
    await expect(basketPanel.getByText(device.name)).toBeVisible();

    await Promise.all([
      page.waitForResponse((r) => r.url().includes("/api/basket/fan-out") && r.request().method() === "POST"),
      page.getByRole("button", { name: "Send" }).click(),
    ]);

    // The basket clears — the indicator (x-show="count > 0") disappears.
    await expect(basketButton).toBeHidden();

    // The real assertion: the server actually created a selection per item,
    // targeting the device just sent to — not just that the UI looks empty.
    const selectionsResp = await page.request.get("/api/selections");
    const selections = await selectionsResp.json();
    const albumSel = selections.find((s) => s.type === "album" && s.target === "E2E Artist||E2E Album");
    const artistSel = selections.find((s) => s.type === "artist" && s.target === "E2E Other Artist");
    expect(albumSel).toBeTruthy();
    expect(artistSel).toBeTruthy();
    expect(albumSel.device_ids.split(",").map(Number)).toContain(device.id);
    expect(artistSel.device_ids.split(",").map(Number)).toContain(device.id);
  });

  test("sending a device's own section leaves another device's section untouched (#501)", async ({ page }) => {
    const createdA = await page.request.post("/api/devices", { data: { name: "basket-device-a" } });
    const createdB = await page.request.post("/api/devices", { data: { name: "basket-device-b" } });
    const deviceA = await createdA.json();
    const deviceB = await createdB.json();

    await stage(page, "artist", "E2E Only A", deviceA.id);
    await stage(page, "artist", "E2E Both", deviceA.id);
    await page.request.post("/api/basket", {
      data: { type: "artist", target: "E2E Both", device_ids: [deviceB.id] },
    });

    await gotoHome(page);
    await page.locator('[title="Basket"]').click();

    // Each section starts with its device's name, then its "Waiting to
    // send" row with that section's own Send: the precise way to scope to
    // "device A's own Send", not just any Send button on the page.
    const sendForA = page.locator("[data-basket-device]", { hasText: deviceA.name })
      .locator("xpath=following-sibling::div[@data-basket-waiting]").getByRole("button", { name: "Send" });
    await Promise.all([
      page.waitForResponse((r) => r.url().includes("/api/basket/fan-out") && r.request().method() === "POST"),
      sendForA.click(),
    ]);

    // Device A's section is gone (both its items were sent), but device
    // B's section — with the item they shared — is still there. Scoped to
    // the basket panel itself (see above) since both device names are
    // also genuinely visible in the Home dashboard's own "Devices" widget
    // on this same page, and (hidden) in the picker's own checkbox list.
    const basketPanel = page.locator('xpath=//h3[normalize-space(text())="Basket"]/..');
    await expect(basketPanel.getByText(deviceA.name)).not.toBeVisible();
    await expect(basketPanel.getByText(deviceB.name)).toBeVisible();
    // "E2E Both" also now genuinely appears in the Selections tab's own row
    // (sending to A just created that selection) — scope to the basket
    // panel here too, same reason as the device-name assertions above.
    await expect(basketPanel.getByText("E2E Both")).toBeVisible();

    const selectionsResp = await page.request.get("/api/selections");
    const selections = await selectionsResp.json();
    const onlyA = selections.find((s) => s.type === "artist" && s.target === "E2E Only A");
    const both = selections.find((s) => s.type === "artist" && s.target === "E2E Both");
    expect(onlyA.device_ids.split(",").map(Number)).toEqual([deviceA.id]);
    // "E2E Both" was only ever staged for A so far (B's stage is still
    // pending, not yet sent) — the selection reflects exactly that.
    expect(both.device_ids.split(",").map(Number)).toContain(deviceA.id);
    expect(both.device_ids.split(",").map(Number)).not.toContain(deviceB.id);
  });

  test("a successful section send shows a toast naming the count and destination (#416)", async ({ page }) => {
    // Before #416, the fan-out response was discarded entirely — the
    // basket emptying was the only signal anything happened, indistin-
    // guishable from Clear. This is the confirmation itself.
    const created = await page.request.post("/api/devices", {
      data: { name: "basket-toast-device" },
    });
    const device = await created.json();

    await stage(page, "artist", "E2E Toast Artist", device.id);
    await stage(page, "artist", "E2E Toast Artist Two", device.id);

    await gotoHome(page);
    await page.locator('[title="Basket"]').click();
    await Promise.all([
      page.waitForResponse((r) => r.url().includes("/api/basket/fan-out") && r.request().method() === "POST"),
      page.getByRole("button", { name: "Send" }).click(),
    ]);

    await expect(page.getByText(`2 items queued to ${device.name}`)).toBeVisible();
  });

  test("the device picker's Add & send now stages and sends in one step, and remembers the destination (#303)", async ({ page }) => {
    // #501: staging/sending a brand-new item now goes through the device
    // picker (opened here directly via openDevicePicker(), the same call
    // every real "Sync to…" button makes — driven this way for the same
    // reason the rest of this file drives the basket's own plumbing
    // directly: the seeded e2e library has no real album/artist to click
    // through a cover grid to reach it).
    const created = await page.request.post("/api/devices", {
      data: { name: "basket-memory-device" },
    });
    const device = await created.json();

    await gotoHome(page);
    await appData(page, "app.openDevicePicker('artist', 'E2E Memory Artist', 'library');");
    // A fresh device's section is empty, so the button carries no count yet.
    await expect(page.getByRole("button", { name: "Add & send now", exact: true })).toBeVisible();
    await page.getByRole("checkbox", { name: "basket-memory-device" }).check();
    await Promise.all([
      page.waitForResponse((r) => r.url().includes("/api/basket/fan-out") && r.request().method() === "POST"),
      page.getByRole("button", { name: "Add & send now", exact: true }).click(),
    ]);
    // addAndSendNow() keeps going after that response resolves (its own
    // $store.basket.load(), the toast, loadSelections(), THEN
    // _closePickerAfterAction() closes the picker) — waiting only for the
    // fan-out response races reopening the picker against that still-
    // running tail. picker.open flipping back to false is the real
    // completion signal for "safe to reopen it."
    await expect.poll(() => appData(page, "return app.picker.open;")).toBe(false);

    // Open the picker again for a different item, no manual re-selection
    // this time — the cheap smart-default (#303) should have remembered it.
    await appData(page, "app.openDevicePicker('artist', 'E2E Memory Artist Two', 'library');");
    await expect(page.getByRole("checkbox", { name: "basket-memory-device" })).toBeChecked();
    await Promise.all([
      page.waitForResponse((r) => r.url().includes("/api/basket/fan-out") && r.request().method() === "POST"),
      page.getByRole("button", { name: "Add & send now", exact: true }).click(),
    ]);

    const selectionsResp = await page.request.get("/api/selections");
    const selections = await selectionsResp.json();
    const sel = selections.find((s) => s.type === "artist" && s.target === "E2E Memory Artist Two");
    expect(sel).toBeTruthy();
    expect(sel.device_ids.split(",").map(Number)).toContain(device.id);
  });

  for (const count of [1, 2]) {
    test(`the picker with ${count} device(s): ${count === 1 ? "the only one is ticked" : "none is ticked for you"}`, async ({ page }) => {
      // The household's devices are shared by every test: the page is given
      // its own list.
      await page.route("**/api/devices", async (route) => {
        if (route.request().method() !== "GET") return route.fallback();
        const response = await route.fetch();
        const [first] = await response.json();
        await route.fulfill({ response, json: Array.from({ length: count }, (_, i) => ({ ...first, id: 9000 + i, name: `Player ${i + 1}` })) });
      });
      await page.request.post("/api/devices", { data: { name: "basket-only-device" } });
      await gotoHome(page);
      await appData(page, "app.openDevicePicker('artist', 'E2E Only Artist', 'never-used-surface');");
      const boxes = page.locator("[data-picker-device]").getByRole("checkbox");
      await expect(boxes).toHaveCount(count);
      const send = page.getByRole("button", { name: "Add & send now", exact: true });
      if (count === 1) {
        await expect(boxes).toBeChecked();
        await expect(send).toBeEnabled();
        await boxes.uncheck();
        await expect(send).toBeDisabled();
      } else {
        for (const box of await boxes.all()) await expect(box).not.toBeChecked();
        await expect(send).toBeDisabled();
      }
    });
  }

  test("a remembered destination that no longer exists is dropped when the picker opens", async ({ page }) => {
    // The reported failure: deleting a device left its id in
    // basket_last_destinations, the picker copied it into deviceIds, and
    // because the checkbox list only renders devices that still exist it
    // could be neither seen nor unchecked — every send from that surface
    // then failed wholesale with "Device not found".
    //
    // The server now prunes on deletion, so deleting a device here would
    // no longer leave anything for the picker to filter and this test
    // would pass without exercising the frontend at all. What it asserts
    // instead is the case the server-side prune cannot reach: an install
    // that already carried a dead id before the prune existed. That state
    // is reproducible exactly, because the PATCH below records ids without
    // checking them against `devices` — which is how the poison got in.
    const created = await page.request.post("/api/devices", {
      data: { name: "basket-stale-device" },
    });
    expect(created.ok()).toBeTruthy();
    const device = await created.json();

    const DEAD_DEVICE_ID = 999999;
    const remembered = await page.request.patch("/api/basket/last-destination", {
      data: { surface: "stale-surface", device_ids: [device.id, DEAD_DEVICE_ID] },
    });
    expect(remembered.ok()).toBeTruthy();

    // A distinct surface name, not the 'library' the memory test above
    // uses: these run against one shared server-side profile, so reusing
    // it would have this test's leftovers decide what a later one opens
    // pre-checked.
    await gotoHome(page);
    await appData(page, "app.openDevicePicker('artist', 'E2E Stale Target', 'stale-surface');");

    // The surviving device is still remembered — the filter drops the dead
    // id, it doesn't give up on the smart-default.
    await expect(page.getByRole("checkbox", { name: "basket-stale-device" })).toBeChecked();
    expect(await appData(page, "return app.picker.deviceIds;")).toEqual([device.id]);

    // And the send that used to 404 now goes through.
    await Promise.all([
      page.waitForResponse((r) => r.url().includes("/api/basket/fan-out") && r.request().method() === "POST"),
      page.getByRole("button", { name: "Add & send now", exact: true }).click(),
    ]);
    await expect.poll(() => appData(page, "return app.picker.open;")).toBe(false);

    const selections = await (await page.request.get("/api/selections")).json();
    const sel = selections.find((s) => s.type === "artist" && s.target === "E2E Stale Target");
    expect(sel).toBeTruthy();
    expect(sel.device_ids.split(",").map(Number)).toEqual([device.id]);

    // _rememberPickerDestination() saved the filtered list back, so the
    // install has healed itself — this is what stops the dead id coming
    // round again on the next pick. It sends that save without waiting for
    // it (the picker closes at once), so the profile is polled until the
    // save lands: read straight after the close, it could still hold the
    // dead id, as it did once on main (run 181).
    await expect.poll(async () => {
      const profile = await (await page.request.get("/api/profile")).json();
      return profile.basket_last_destinations["stale-surface"];
    }).toEqual([device.id]);
  });

  test("a remembered destination survives the picker being opened before the device list has loaded", async ({ page }) => {
    // The filter above must not treat "devices have not arrived yet" as
    // "every remembered device was deleted". init() fetches devices and
    // profile in one Promise.all and Alpine renders while those are still
    // pending, so the picker can be opened with devices still empty; without
    // the guard the whole remembered set is dropped, and the user -- shown
    // nothing pre-selected -- ticks a subset and has that saved over it.
    //
    // Emptying app.devices reproduces that state directly. Racing the real
    // fetch would test the timing of this harness rather than the branch.
    const created = await page.request.post("/api/devices", {
      data: { name: "basket-unloaded-device" },
    });
    expect(created.ok()).toBeTruthy();
    const device = await created.json();

    const remembered = await page.request.patch("/api/basket/last-destination", {
      data: { surface: "unloaded-surface", device_ids: [device.id] },
    });
    expect(remembered.ok()).toBeTruthy();

    await gotoHome(page);
    await appData(page, "app.devices = [];");
    await appData(page, "app.openDevicePicker('artist', 'E2E Unloaded Target', 'unloaded-surface');");

    // Kept, not filtered away as unknown.
    expect(await appData(page, "return app.picker.deviceIds;")).toEqual([device.id]);

    // And once the devices actually arrive, the filter is live again --
    // the guard must not have switched it off for the rest of the session.
    //
    // The reloads are started in the page and then waited for by polling the
    // state they write, not by returning their promises through evaluate:
    // awaiting a page promise across the protocol once failed with "Resulting
    // promise was garbage collected" although its request had been answered.
    await appData(page, "app.picker.open = false; app.loadDevices();");
    await expect.poll(() => appData(page, "return app.devices.map((d) => d.id);")).toContain(device.id);
    await page.request.patch("/api/basket/last-destination", {
      data: { surface: "unloaded-surface", device_ids: [device.id, 999999] },
    });
    await appData(page, "app.loadProfile();");
    await expect.poll(() => appData(page, "return app.profile.basket_last_destinations['unloaded-surface'];"))
      .toEqual([device.id, 999999]);
    await appData(page, "app.openDevicePicker('artist', 'E2E Unloaded Target Two', 'unloaded-surface');");
    expect(await appData(page, "return app.picker.deviceIds;")).toEqual([device.id]);
  });

  test("Add & send now's label names the count once the section already has something staged (#501)", async ({ page }) => {
    // The issue's own edge case: a quick add must not silently ride along
    // on a pile already built for that device without being visible first.
    const created = await page.request.post("/api/devices", {
      data: { name: "basket-count-device" },
    });
    const device = await created.json();
    await stage(page, "artist", "E2E Already Staged One", device.id);
    await stage(page, "artist", "E2E Already Staged Two", device.id);

    await gotoHome(page);
    await appData(page, "app.openDevicePicker('artist', 'E2E New One', 'library');");
    await page.getByRole("checkbox", { name: "basket-count-device" }).check();
    // 2 already staged + the 1 new one this click would add.
    await expect(page.getByRole("button", { name: "Add & send now (3 items)" })).toBeVisible();
  });

  test("a playlist basket item never renders as a bare row id, even when stale (#413)", async ({ page }) => {
    // #413's bug: the panel used to render a basket'd playlist as its raw
    // target string (String(p.id)) — a bare number, indistinguishable from
    // any other. Fixed by resolving a title server-side (list_basket).
    // There's no public API to seed a real playlist in this harness (only
    // provider sync creates one, and the seeded e2e library has no
    // provider connected), so this exercises the "stale/deleted playlist"
    // branch specifically — the same template code path, and the one case
    // this harness *can* reach: a target that was never a real playlist.
    // The happy-path title/source_provider resolution itself is covered at
    // the unit level (test_sync_state.ListBasketTests).
    const created = await page.request.post("/api/devices", { data: { name: "basket-413-device" } });
    const device = await created.json();
    await stage(page, "playlist", "999999", device.id);

    await gotoHome(page);
    await page.locator('[title="Basket"]').click();
    // The fix: always the translated fallback naming it as a playlist...
    await expect(page.getByText("Playlist #999999")).toBeVisible();
    // ...never a bare "999999" with nothing else — the old bug's exact
    // rendering, which this exact-match query would still find as a
    // substring of "Playlist #999999" if it weren't exact.
    await expect(page.getByText("999999", { exact: true })).not.toBeVisible();
  });

  test("clearing the basket closes the panel instead of orphaning it (#414)", async ({ page }) => {
    const created = await page.request.post("/api/devices", { data: { name: "basket-414-clear-device" } });
    const device = await created.json();
    await stage(page, "artist", "E2E Clear Artist", device.id);

    await gotoHome(page);
    await page.locator('[title="Basket"]').click();
    const panelHeading = page.getByRole("heading", { name: "Basket" });
    await expect(panelHeading).toBeVisible();

    // Wait for clear()'s own DELETE to actually land before asserting —
    // .click() resolves once the click is dispatched, not once the async
    // handler completes (#400's exact race, applied here too). Checking
    // "not visible" immediately after click() would trivially pass on
    // BOTH the buggy and fixed code, since the DOM hasn't reacted to
    // either yet at that instant.
    // Clear asks first; this test is about what happens once it's agreed.
    page.once("dialog", (dialog) => dialog.accept());
    await Promise.all([
      page.waitForResponse((r) => r.url().includes("/api/basket") && r.request().method() === "DELETE"),
      page.getByRole("button", { name: "Clear" }).click(),
    ]);

    // The whole point: not just that the panel's gone, but that the trigger
    // (the only other way to reach it) is gone too — nothing left orphaned.
    await expect(panelHeading).not.toBeVisible();
    await expect(page.locator('[title="Basket"]')).toBeHidden();
  });

  test("unstaging the last item via × closes the panel too, not just Clear (#414/#501)", async ({ page }) => {
    // #414's own report: pruning to zero one item at a time is arguably the
    // more likely route to an empty basket than the explicit Clear button.
    // #501: × now unstages one device's link (DELETE .../devices/<id>), not
    // the whole item — but for an item staged for only one device, the
    // observable effect (basket empties, panel closes) is identical.
    const created = await page.request.post("/api/devices", { data: { name: "basket-414-last-item-device" } });
    const device = await created.json();
    await stage(page, "artist", "E2E Last Item Artist", device.id);

    await gotoHome(page);
    await page.locator('[title="Basket"]').click();
    const panelHeading = page.getByRole("heading", { name: "Basket" });
    await expect(panelHeading).toBeVisible();

    // Same real-completion-signal requirement as the Clear case above —
    // the button's accessible name is its "×" text content, not its
    // title="Remove" attribute (text content wins when both are present).
    await Promise.all([
      page.waitForResponse((r) => /\/api\/basket\/\d+\/devices\/\d+$/.test(r.url()) && r.request().method() === "DELETE"),
      page.getByRole("button", { name: "×" }).click(),
    ]);

    await expect(panelHeading).not.toBeVisible();
    await expect(page.locator('[title="Basket"]')).toBeHidden();
  });
});
