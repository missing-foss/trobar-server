// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const AxeBuilder = require("../support/axe");

// The login page over plain http, where a browser drops a Secure cookie and
// logging in only brings the page back.
//
// The test server runs with SESSION_COOKIE_SECURE=0, and whether a browser
// keeps the cookie depends on the address. So the page is the server's own,
// told the cookie is Secure, and opened at an address this file chooses.
test.use({ storageState: { cookies: [], origins: [] } });

async function open(page, baseURL, origin, { secure = true, lang = "en" } = {}) {
  await page.route(origin + "/**", async (route) => {
    const res = await route.fetch({
      url: route.request().url().replace(origin, new URL(baseURL).origin),
      headers: { ...route.request().headers(), "accept-language": lang },
    });
    if (new URL(route.request().url()).pathname !== "/login") return route.fulfill({ response: res });
    const html = await res.text();
    expect(html).toContain('data-secure-cookie="0"');
    return route.fulfill({
      response: res,
      body: secure ? html.replace('data-secure-cookie="0"', 'data-secure-cookie="1"') : html,
    });
  });
  await page.goto(origin + "/login");
  await expect(page.locator('input[name="username"]')).toBeVisible();
}

const notice = (page) => page.locator("#needs-https");

for (const [lang, says] of [["en", "Logging in needs https"], ["fr", "Se connecter demande https"]]) {
  test(`over http the page says logging in needs https (${lang})`, async ({ page, baseURL }) => {
    await open(page, baseURL, "http://trobar.example", { lang });
    await expect(notice(page)).toBeVisible();
    await expect(notice(page)).toContainText(says);
    await expect(notice(page).locator("code")).toHaveText("SESSION_COOKIE_SECURE=0");
    await expect(notice(page).getByRole("link")).toHaveAttribute("href", /getting-started\/installation\/#without-https$/);
    expect(await page.context().cookies("https://trobar.example"), "the trial cookie is gone").toEqual([]);
    const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
    expect(violations).toEqual([]);
  });
}

test("over https there is nothing to say", async ({ page, baseURL }) => {
  await open(page, baseURL, "https://trobar.example");
  await expect(notice(page)).toBeHidden();
});

test("nor over https in a browser that keeps no cookies", async ({ page, baseURL }) => {
  await page.addInitScript(() => Object.defineProperty(document, "cookie", { get: () => "", set() {} }));
  await open(page, baseURL, "https://trobar.example");
  await expect(notice(page)).toBeHidden();
});

test("nor on the machine itself, where this browser keeps the cookie", async ({ page, baseURL }) => {
  await open(page, baseURL, "http://127.0.0.1:9");
  await expect(notice(page)).toBeHidden();
  expect(await page.context().cookies(), "the trial cookie is gone").toEqual([]);
});

test("nor when the server's login cookie isn't Secure", async ({ page, baseURL }) => {
  await open(page, baseURL, "http://trobar.example", { secure: false });
  await expect(notice(page)).toBeHidden();
});
