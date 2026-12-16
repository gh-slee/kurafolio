import AxeBuilder from "@axe-core/playwright";
import {
  expect,
  test,
  type Locator,
  type Route,
  type Page,
} from "@playwright/test";
import type { TotalAnalysis } from "../../src/v2/investments-model";
import en from "../../src/locales/en-CA.json" with { type: "json" };
import tw from "../../src/locales/zh-TW.json" with { type: "json" };
import cn from "../../src/locales/zh-CN.json" with { type: "json" };
import { cryptoB, totalB } from "./total-fixtures";

export const catalogs = { "en-CA": en, "zh-TW": tw, "zh-CN": cn };
export const bannedHomeKeys = [
  "evidenceStatusTitle",
  "incomplete",
  "status.carried_forward",
  "status.provided",
  "evidenceNextActions",
  "evidenceDetails",
  "edition",
] as const;
export const totalUrl = "/app/total";
export const homeUrl = "/app";
export function gate() {
  let resolve!: () => void;
  const promise = new Promise<void>((release) => {
    resolve = release;
  });
  return { promise, resolve };
}

const forbidden = new WeakMap<Page, string[]>();
export const analysisTest = test.extend<{ noOtherReads: void }>({
  noOtherReads: [
    async ({ page }, use) => {
      const seen: string[] = [];
      forbidden.set(page, seen);
      page.on("request", (request) => {
        const { pathname } = new URL(request.url());
        if (
          /^\/api\/(?:v1(?:\/|$)|v2\/(?:import|sources|analysis\/securities)(?:\/|$))/.test(
            pathname,
          )
        )
          seen.push(pathname);
      });
      await use();
      expect(forbidden.get(page)).toEqual([]);
    },
    { auto: true },
  ],
});

export async function mockTotal(
  page: Page,
  {
    document = totalB,
    locale = "en-CA",
    beforeTotal,
    beforeCrypto,
  }: {
    document?: (currency: TotalAnalysis["report_currency"]) => TotalAnalysis;
    locale?: keyof typeof catalogs;
    beforeTotal?: (route: Route, count: number) => Promise<boolean>;
    beforeCrypto?: (route: Route, count: number) => Promise<boolean>;
  } = {},
) {
  let preferences = {
    locale,
    reporting_currency: "CAD",
    time_zone: "UTC",
    revision: 0,
  };
  const totalReads: string[] = [];
  const cryptoReads: string[] = [];
  await page.route("**/api/v2/auth/csrf", (route) =>
    route.fulfill({
      json: { authenticated: true, csrf_token: "a".repeat(64) },
    }),
  );
  await page.route("**/api/v2/auth/activity", (route) =>
    route.fulfill({ status: 204 }),
  );
  await page.route("**/api/v2/me", (route) =>
    route.fulfill({
      json: {
        authenticated: true,
        user: {
          id: "synthetic-user",
          username: "example-member",
          role: "member",
        },
        portfolio: { id: "synthetic-portfolio" },
      },
    }),
  );
  await page.route("**/api/v2/me/preferences", async (route) => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON();
      if (body.expected_revision !== preferences.revision) {
        await route.fulfill({
          status: 409,
          json: { error: { code: "revision_conflict" } },
        });
        return;
      }
      preferences = {
        ...preferences,
        reporting_currency:
          body.reporting_currency ?? preferences.reporting_currency,
        locale: body.locale ?? preferences.locale,
        revision: preferences.revision + 1,
      };
    }
    await route.fulfill({ json: preferences });
  });
  const currency = (route: Route) => {
    const code = new URL(route.request().url()).searchParams.get("currency");
    if (code === "CAD" || code === "USD" || code === "TWD") return code;
    throw new Error(`Unexpected reporting currency: ${code}`);
  };
  await page.route("**/api/v2/analysis/total?*", async (route) => {
    const code = currency(route);
    totalReads.push(code);
    if (!(await beforeTotal?.(route, totalReads.length)))
      await route.fulfill({ json: document(code) });
  });
  await page.route("**/api/v2/analysis/crypto?*", async (route) => {
    const code = currency(route);
    cryptoReads.push(code);
    if (!(await beforeCrypto?.(route, cryptoReads.length)))
      await route.fulfill({ json: cryptoB(code) });
  });
  return { totalReads, cryptoReads };
}

export async function unavailable(route: Route) {
  await route.fulfill({
    status: 503,
    json: {
      error: {
        code: "analysis_unavailable",
        message: "Analysis unavailable",
        request_id: "synthetic",
      },
    },
  });
  return true;
}

export async function keyboardAndLayout(page: Page, controls: Locator[]) {
  const main = page.getByRole("main");
  const primary = main.getByRole("heading", { level: 1 });
  await expect(primary).toHaveCount(1);
  await primary.focus();
  for (const control of controls) {
    for (
      let step = 0;
      step < 120 &&
      !(await control.evaluate((item) => document.activeElement === item));
      step++
    ) {
      await page.keyboard.press("Tab");
    }
    await expect(control).toBeFocused();
    expect(
      await control.evaluate(
        (item) =>
          item.matches(":focus-visible") &&
          getComputedStyle(item).outlineStyle !== "none",
      ),
    ).toBe(true);
  }
  for (const [colorScheme, width] of [
    ["light", 1024],
    ["dark", 375],
  ] as const) {
    await page.setViewportSize({ width, height: 812 });
    await page.emulateMedia({ colorScheme });
    await expect(page.locator("html")).toHaveAttribute(
      "data-theme",
      colorScheme,
    );
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  }
}
