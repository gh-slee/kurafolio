import { expect, test, type Page } from "@playwright/test";
import type { CryptoAnalysis } from "../../src/v2/crypto-model";
import type { SecuritiesAnalysis } from "../../src/v2/investments-model";
import { totalE } from "./total-fixtures";

const destinations = [
  ["/app", "Home"],
  ["/app/investments", "Stock/Bond"],
  ["/app/investments/exposures", "Exposures"],
  ["/app/crypto", "Crypto"],
  ["/app/total", "Total"],
  ["/app/import", "Import Data"],
  ["/app/sources", "Parser Plugin Store"],
  ["/app/settings", "App Settings"],
  ["/app/profile", "Profile"],
] as const;

// A signed-in synthetic member; APP-011B covers the identity pages.
async function mockSession(page: Page) {
  await page.route("**/api/v2/me", (route) =>
    route.fulfill({
      json: {
        authenticated: true,
        user: {
          id: "00000000-0000-4000-8000-000000000002",
          username: "example-member",
          role: "member",
        },
        portfolio: { id: "00000000-0000-4000-8000-0000000000ff" },
      },
    }),
  );
  await page.route("**/api/v2/auth/activity", (route) =>
    route.fulfill({ status: 204 }),
  );
}

async function mockV2(page: Page) {
  await page.route("**/api/v2/auth/csrf", (route) =>
    route.fulfill({
      json: { authenticated: true, csrf_token: "a".repeat(64) },
    }),
  );
  await mockSession(page);
  let preferences = {
    locale: "en-CA",
    time_zone: "UTC",
    reporting_currency: "CAD",
    revision: 0,
  };
  await page.route("**/api/v2/me/preferences", (route) => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON();
      preferences = {
        ...preferences,
        ...(body.locale ? { locale: body.locale } : {}),
        ...(body.time_zone ? { time_zone: body.time_zone } : {}),
        ...(body.reporting_currency
          ? { reporting_currency: body.reporting_currency }
          : {}),
        revision: preferences.revision + 1,
      };
    }
    return route.fulfill({ json: preferences });
  });
  const emptyRealm = {
    incarnation: "00000000-0000-4000-8000-0000000000aa",
    restore_epoch: "0",
  };
  await page.route("**/api/v2/sources?*", (route) =>
    route.fulfill({
      json: {
        items: [],
        next_after: null,
        catalog_revision: "1",
        state_revision: "1",
        realm: emptyRealm,
      },
    }),
  );
  await page.route("**/api/v2/source-connections?*", (route) =>
    route.fulfill({
      json: {
        items: [],
        next_after: null,
        catalog_revision: "1",
        state_revision: "1",
        realm: emptyRealm,
      },
    }),
  );
  await page.route("**/api/v2/import-sets?*", (route) =>
    route.fulfill({ json: { items: [], next_cursor: null } }),
  );
  const none = {
    status: "unavailable",
    known_subtotal: null,
    complete_total: null,
    counted_count: 0,
    position_count: 0,
    reasons: ["no_positions"],
  } satisfies SecuritiesAnalysis["value"];
  const empty: SecuritiesAnalysis = {
    scope: "securities",
    contract_version: 1,
    calculation_id: "synthetic-empty",
    fact_generation: { accepted: "0", mapping: "0" },
    valuation_time: "2026-12-01T15:00:00Z",
    report_currency: "CAD",
    references: {
      btc: { status: "unavailable", as_of: null, price: null, source: null },
      fx: [],
    },
    rows: [],
    observations: [],
    assumptions: [],
    gaps: [],
    lines: [
      { asset_class: "securities", native_known: [], value: none },
      { asset_class: "cash", native_known: [], value: none },
    ],
    value: none,
    cost: none,
    unrealized_gain: none,
  };
  await page.route("**/api/v2/analysis/securities?*", (route) =>
    route.fulfill({ json: empty }),
  );
  const cryptoEmpty = {
    status: "unavailable",
    known_subtotal: null,
    complete_total: null,
    counted_count: 0,
    position_count: 0,
    reasons: ["no_eligible_acquisitions"],
  } satisfies CryptoAnalysis["value"];
  const emptyCrypto: CryptoAnalysis = {
    scope: "crypto",
    contract_version: 1,
    calculation_id: "synthetic-empty",
    fact_generation: { accepted: "0", mapping: "0" },
    valuation_time: "2026-12-01T15:00:00Z",
    report_currency: "CAD",
    references: {
      btc: { status: "unavailable", as_of: null, price: null, source: null },
      fx: [],
    },
    rows: [],
    observations: [],
    assumptions: [],
    gaps: [],
    lines: [{ asset_class: "crypto", native_known: [], value: cryptoEmpty }],
    value: cryptoEmpty,
    cost: cryptoEmpty,
    unrealized_gain: cryptoEmpty,
    crypto: {
      basis: "acquisitions_assumed_held",
      state: "no_eligible_acquisitions",
      btc_equivalent_quantity: null,
      btc_equivalent_purchased_quantity: null,
      purchases_counted: 0,
      sales_counted: false,
      sales_counted_count: 0,
      activities: [],
      excluded: {},
      spending: cryptoEmpty,
      purchase_rate: {
        status: "unavailable",
        rate: null,
        reasons: ["no_eligible_acquisitions"],
      },
    },
  };
  await page.route("**/api/v2/analysis/crypto?*", (route) =>
    route.fulfill({ json: emptyCrypto }),
  );
  await page.route("**/api/v2/analysis/total?*", (route) =>
    route.fulfill({ json: totalE() }),
  );
}

test("V2 routes preserve the eight destinations and nested Exposures", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await mockV2(page);
  const legacyRequests: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/v1/")) {
      legacyRequests.push(request.url());
    }
  });

  await page.goto("/");
  await expect(page).toHaveURL(/\/app$/);
  const nav = page.getByRole("navigation", { name: "Main navigation" });
  await expect(nav.locator(":scope > ul > li")).toHaveCount(8);
  await expect(
    nav.locator(":scope > ul > li > ul").getByRole("link"),
  ).toHaveText("Exposures");

  for (const [path, name] of destinations) {
    const link = nav.getByRole("link", { name, exact: true });
    await link.click();
    expect(new URL(page.url()).pathname).toBe(path);
    await expect(link).toHaveAttribute("aria-current", "page");
    const heading = page.getByRole("heading", { level: 1 });
    await expect(heading).toHaveText(name);
    await expect(heading).toBeFocused();
    await expect(page).toHaveTitle(`${name} · Kurafolio`);
  }
  expect(legacyRequests).toEqual([]);

  for (const path of [
    "/app/investments",
    "/app/investments/exposures",
    "/app/crypto",
    "/app",
    "/app/total",
  ]) {
    await page.goto(path);
    await page.getByRole("link", { name: "Enable a source" }).click();
    await expect(page).toHaveURL(/\/app\/sources$/);
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(
      "Parser Plugin Store",
    );
  }
  await page.goto("/app/settings");
  await expect(page.getByRole("link", { name: "Enable a source" })).toHaveCount(
    0,
  );

  // APP-011 bans these shipped concepts from the V2 shell and Home.
  // Home content itself is ANL-012D, which owns the per-locale check.
  await page.goto("/app");
  const shell = page.locator("body");
  for (const banned of [
    /portfolio/i,
    /edition/i,
    /financial records/i,
    /next steps/i,
    /saved evidence/i,
    /recorded cash flows/i,
    /partial source scope/i,
    /carried forward/i,
    /report edition/i,
  ]) {
    await expect(shell).not.toContainText(banned);
  }

  await page.goto("/app/missing/nested");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "Page not found",
  );
  await page.getByRole("link", { name: "Back to Home" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Home");
});

test("the phone menu fits the viewport and manages keyboard focus", async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.emulateMedia({ colorScheme: "dark" });
  await mockV2(page);
  for (const [path, name] of destinations) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(name);
    const main = await page.getByRole("main").boundingBox();
    expect(main?.y).toBeLessThanOrEqual(120);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBe(375);
  }
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");

  const menu = page.getByRole("button", { name: "Menu" });
  await menu.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Menu" });
  await expect(dialog).toBeVisible();
  const links = dialog.getByRole("navigation").getByRole("link");
  await expect(links).toHaveCount(9);
  for (const link of await links.all()) {
    const rect = await link.boundingBox();
    expect(rect?.height).toBeGreaterThanOrEqual(42);
  }
  expect(
    await dialog.evaluate(
      (element) => element.scrollWidth <= element.clientWidth,
    ),
  ).toBe(true);

  const close = dialog.getByRole("button", { name: "Close" });
  await expect(close).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(dialog.getByRole("combobox")).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(close).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(menu).toBeFocused();

  await page.keyboard.press("Enter");
  const exposures = dialog.getByRole("link", { name: "Exposures" });
  await exposures.focus();
  await page.keyboard.press("Enter");
  await expect(dialog).toBeHidden();
  await expect(
    page.getByRole("heading", { level: 1, name: "Exposures" }),
  ).toBeFocused();
});

test("V2 remembers the interface language across reloads", async ({ page }) => {
  await mockV2(page);
  await page.goto("/app");
  for (const [locale, heading] of [
    ["zh-TW", "首頁"],
    ["zh-CN", "首页"],
    ["en-CA", "Home"],
  ]) {
    const saved = page.waitForResponse(
      (response) =>
        response.url().endsWith("/api/v2/me/preferences") &&
        response.request().method() === "PUT",
    );
    await page.getByRole("combobox").selectOption(locale);
    await saved;
    await expect(page.locator("html")).toHaveAttribute("lang", locale);
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("lang", locale);
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(heading);
  }
});

test("a failed V2 probe can retry without opening the SQLite shell", async ({
  page,
}) => {
  await mockSession(page);
  let attempts = 0;
  await page.route("**/api/v2/auth/csrf", (route) => {
    attempts++;
    return attempts === 1
      ? route.fulfill({ status: 503, json: {} })
      : route.fulfill({
          json: { authenticated: true, csrf_token: "a".repeat(64) },
        });
  });
  await page.goto("/app");
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page.getByRole("navigation")).toHaveCount(0);
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Home");
  expect(attempts).toBe(2);
});

test("the startup probe explains maintenance in the remembered language", async ({
  page,
}) => {
  await mockSession(page);
  await page.addInitScript(() =>
    localStorage.setItem("kurafolio-v2-locale", "zh-TW"),
  );
  let attempts = 0;
  await page.route("**/api/v2/auth/csrf", (route) => {
    attempts++;
    return attempts === 1
      ? route.fulfill({
          status: 503,
          json: {
            error: { code: "maintenance", message: "", request_id: "x" },
          },
        })
      : route.fulfill({
          json: { authenticated: true, csrf_token: "a".repeat(64) },
        });
  });
  await page.goto("/app");
  await expect(page.getByRole("alert")).toHaveText(
    "系統正在維護，請稍候一分鐘再試。",
  );
  await page.getByRole("button", { name: "重試" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("首頁");
});

test("SQLite session cache clears do not restart shell selection", async ({
  page,
}) => {
  let probes = 0;
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/v2/auth/csrf") probes++;
  });
  await page.goto("/");
  await page.getByLabel("Username", { exact: true }).fill("example-owner");
  await page
    .getByLabel("Password", { exact: true })
    .fill("example-browser-only-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Overview");
  await page
    .getByRole("combobox", { name: "Interface language" })
    .selectOption("zh-TW");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("資產總覽");
  await expect(
    page.getByRole("heading", { name: "CA$1,930.00" }),
  ).toBeVisible();
  expect(probes).toBe(1);
});
