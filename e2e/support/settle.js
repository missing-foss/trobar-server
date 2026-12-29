// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check

// Waiting for the page to finish what it started, instead of a fixed
// waitForTimeout() that is too short on a slow CI runner and wasted time on a
// fast one (#259).
//
// trackFetches() must run before the test's FIRST page.goto(): it is an init
// script, and a later goto() that only changes the hash ("/" then "/#/library")
// is not a new document, so the script would never run. It wraps window.fetch so the
// page counts its own requests until each response body has been read. A tab
// opened with goToTab() fires its loads through fetch, and a test that then
// overwrites Alpine state has to wait for those loads, or a late response
// replaces what the test set.

/** @param {import("@playwright/test").Page} page */
async function trackFetches(page) {
  await page.addInitScript(() => {
    const pending = new Map();
    let next = 0;
    let finished = 0;
    const done = (id) => { pending.delete(id); finished++; };
    const realFetch = window.fetch.bind(window);
    // @ts-ignore -- test hooks, read by settled() below
    window.__e2eInflight = () => pending.size;
    // @ts-ignore
    window.__e2eFinished = () => finished;
    // @ts-ignore
    window.__e2ePending = () => [...pending.values()];
    window.fetch = async (...args) => {
      const id = next++;
      const input = args[0];
      pending.set(id, typeof input === "string" ? input : (input && input.url) || String(input));
      let response;
      try {
        response = await realFetch(...args);
      } catch (e) {
        done(id);
        throw e;
      }
      // Counted until the body is read too: the app reads it next.
      response.clone().arrayBuffer().catch(() => {}).finally(() => done(id));
      return response;
    };
  });
}

const STALL_MS = 10_000;

/**
 * Waits until no fetch is in flight. A page that asks for a lot on a slow
 * runner is given the time it needs, up to the test's own timeout: only when
 * no request has finished for STALL_MS does it fail.
 * @param {import("@playwright/test").Page} page
 */
async function idle(page) {
  for (;;) {
    // @ts-ignore -- set by trackFetches()
    const before = await page.evaluate(() => (window.__e2eFinished ? window.__e2eFinished() : -1));
    try {
      await page.waitForFunction((n) =>
        // @ts-ignore
        typeof window.__e2eInflight === "function" && (window.__e2eInflight() === 0 || window.__e2eFinished() !== n),
        before, { timeout: STALL_MS });
    } catch (e) {
      // @ts-ignore
      const pending = await page.evaluate(() => (window.__e2ePending ? window.__e2ePending() : "no tracker"));
      throw new Error(`no request finished for ${STALL_MS / 1000} s, still in flight: ${JSON.stringify(pending)}`);
    }
    // @ts-ignore
    if (await page.evaluate(() => window.__e2eInflight() === 0)) return;
  }
}

/**
 * Resolves once no fetch is in flight and every script the page loaded on
 * demand (window.loadScript, e.g. Chart.js behind a chart) has loaded, then
 * lets one macrotask pass so the code that awaited them has set its state and
 * Alpine has rendered it. Repeats while that settling started more work.
 * @param {import("@playwright/test").Page} page
 */
async function settled(page) {
  for (let round = 0; round < 5; round++) {
    await idle(page);
    // @ts-ignore -- the app's own lazy-script registry (index.html, loadScript)
    const scripts = await page.evaluate(() => Object.keys(window._lazyScripts || {}).length);
    // A message, not a timer: a test may have stopped the page's clock, and
    // then no timer ever fires.
    await page.evaluate(() =>
      // @ts-ignore
      Promise.allSettled(Object.values(window._lazyScripts || {}))
        .then(() => new Promise((resolve) => {
          const { port1, port2 } = new MessageChannel();
          port1.onmessage = () => { port1.close(); resolve(undefined); };
          port2.postMessage(null);
        })));
    const stable = await page.evaluate((n) =>
      // @ts-ignore
      window.__e2eInflight() === 0 && Object.keys(window._lazyScripts || {}).length === n, scripts);
    if (stable) return;
  }
  throw new Error("the page kept starting new loads for 5 rounds");
}

module.exports = { trackFetches, settled };
