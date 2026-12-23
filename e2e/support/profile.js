// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// Profile > Accounts is in collapsible sections. A spec about what is inside
// them opens them all first, as a person would, once the profile has loaded.
const SECTIONS = ["signin", "streaming", "scrobblers", "plays"];

async function openProfileSections(page) {
  await page.evaluate(async (ids) => {
    const d = window.Alpine.$data(document.querySelector("[x-data]"));
    await d.loadProfile();
    d.setSections("profile", Object.fromEntries(ids.map((id) => [id, true])));
  }, SECTIONS);
}

module.exports = { openProfileSections };
