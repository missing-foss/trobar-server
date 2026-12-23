// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check

// AxeBuilder, with a time budget for each scan.
//
// A scan's cost depends on the host far more than on the page: on a quiet
// runner a whole one-scan test takes a few seconds, while on a loaded one the
// tests that passed took up to 29 s, against a default budget of 30 s. So
// every analyze() first adds SCAN_MS to the running test's timeout. A test
// that scans four states gets four budgets, and a test that scans nothing
// keeps the default.
//
// Specs take AxeBuilder from here rather than from @axe-core/playwright.

const { test } = require("@playwright/test");
const Base = require("@axe-core/playwright").default;

const SCAN_MS = 30_000;

class AxeBuilder extends Base {
  async analyze() {
    const info = test.info();
    // 0 means no timeout at all; leave it so.
    if (info.timeout) info.setTimeout(info.timeout + SCAN_MS);
    return super.analyze();
  }
}

module.exports = AxeBuilder;
module.exports.SCAN_MS = SCAN_MS;
