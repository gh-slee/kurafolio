import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { readFileSync } from "node:fs";
import { createServer as createNetServer } from "node:net";
import { fileURLToPath } from "node:url";
import { createServer as createViteServer } from "vite";
import type { SecuritiesAnalysis } from "../../src/v2/investments-model";
import type { Preferences } from "../../src/v2/preferences";

type Row = SecuritiesAnalysis["rows"][number];
type Figure = SecuritiesAnalysis["value"];
const a1: Row["account"] = {
  id: "A1",
  label: "Example TFSA",
  category: "synthetic",
  role: "investment",
};
const a2: Row["account"] = {
  id: "A2",
  label: "Example RRSP",
  category: "synthetic",
  role: "investment",
};
const asOf1 = "2026-11-28";
const asOf2 = "2026-11-27T21:00:00Z";
const defaultPreferences: Preferences = {
  locale: "en-CA",
  time_zone: "UTC",
  reporting_currency: "CAD",
  revision: 0,
};

function available(amount: string, count: number): Figure {
  return {
    status: "available",
    known_subtotal: amount,
    complete_total: amount,
    counted_count: count,
    position_count: count,
    reasons: [],
  };
}
const none: Figure = {
  status: "unavailable",
  known_subtotal: null,
  complete_total: null,
  counted_count: 0,
  position_count: 0,
  reasons: ["no_positions"],
};
const empty: SecuritiesAnalysis = {
  scope: "securities",
  contract_version: 1,
  report_currency: "CAD",
  calculation_id: "synthetic-empty",
  fact_generation: { accepted: "0", mapping: "0" },
  references: {
    btc: { status: "unavailable", as_of: null, price: null, source: null },
    fx: [],
    fx_pivot: "USD",
  },
  valuation_time: "2026-12-01T15:00:00Z",
  assumptions: [],
  gaps: [],
  rows: [],
  observations: [],
  lines: [
    { asset_class: "securities", native_known: [], value: none },
    { asset_class: "cash", native_known: [], value: none },
  ],
  value: none,
  cost: none,
  unrealized_gain: none,
};
const money = (amount: string, currency: string) => ({ amount, currency });
function security(
  account: Row["account"],
  ticker: string,
  mic: string,
  units: string,
  currency: string,
  value: string,
  cost: string,
  gain: string,
  converted: [string, string, string],
  asOf: string,
): Row {
  return {
    asset_class: "securities",
    account,
    instrument: {
      id: ticker,
      kind: "SECURITY",
      currency,
      ticker,
      mic,
      symbol: ticker,
      network: null,
    },
    quantity: units,
    btc_equivalent: false,
    value: money(value, currency),
    cost: money(cost, currency),
    unrealized_gain: money(gain, currency),
    value_as_of: asOf,
    value_basis: "source_reported",
    value_converted: converted[0],
    cost_converted: converted[1],
    unrealized_gain_converted: converted[2],
    cost_status: "known",
    book_cost_cad: null,
    codes: ["source_reported_value"],
    gaps: [],
  };
}
function cash(
  account: Row["account"],
  native: string,
  currency: string,
  converted: string,
  asOf: string,
): Row {
  return {
    asset_class: "cash",
    account,
    instrument: {
      id: `cash-${currency}`,
      kind: "CASH",
      currency,
      ticker: null,
      mic: null,
      symbol: currency,
      network: null,
    },
    quantity: native,
    btc_equivalent: false,
    value: money(native, currency),
    value_as_of: asOf,
    value_basis: "par",
    value_converted: converted,
    cost: null,
    cost_converted: null,
    cost_status: "not_applicable",
    book_cost_cad: null,
    unrealized_gain: null,
    unrealized_gain_converted: null,
    codes: [],
    gaps: [],
  };
}
function good(currency: "CAD" | "USD"): SecuritiesAnalysis {
  const cad = currency === "CAD";
  return {
    ...empty,
    calculation_id: `synthetic-${currency}`,
    report_currency: currency,
    rows: [
      security(
        a1,
        "XEQT",
        "XTSE",
        "100",
        "CAD",
        "3200.00",
        "2800.00",
        "400.00",
        cad
          ? ["3200.00", "2800.00", "400.00"]
          : ["2560.00", "2240.00", "320.00"],
        asOf1,
      ),
      security(
        a2,
        "VTI",
        "ARCX",
        "10",
        "USD",
        "2500.00",
        "2000.00",
        "500.00",
        cad
          ? ["3125.00", "2500.00", "625.00"]
          : ["2500.00", "2000.00", "500.00"],
        asOf2,
      ),
      cash(a1, "100.00", "USD", cad ? "125.00" : "100.00", asOf1),
      cash(a2, "150.00", "CAD", cad ? "150.00" : "120.00", asOf2),
    ],
    observations: [
      {
        account_id: a1.id,
        observed_at: asOf1,
        coverage_status: "complete",
        position_count: 2,
      },
      {
        account_id: a2.id,
        observed_at: asOf2,
        coverage_status: "complete",
        position_count: 2,
      },
    ],
    lines: [
      {
        asset_class: "securities",
        native_known: [money("3200.00", "CAD"), money("2500.00", "USD")],
        value: available(cad ? "6325.00" : "5060.00", 2),
      },
      {
        asset_class: "cash",
        native_known: [money("150.00", "CAD"), money("100.00", "USD")],
        value: available(cad ? "275.00" : "220.00", 2),
      },
    ],
    value: available(cad ? "6325.00" : "5060.00", 2),
    cost: available(cad ? "5300.00" : "4240.00", 2),
    unrealized_gain: available(cad ? "1025.00" : "820.00", 2),
  };
}
function partial(): SecuritiesAnalysis {
  const doc = good("CAD");
  const unknown: Row = {
    ...security(
      a2,
      "XYZ",
      "ARCX",
      "5",
      "USD",
      "0.00",
      "300.00",
      "0.00",
      ["0.00", "375.00", "0.00"],
      asOf2,
    ),
    value: null,
    value_converted: null,
    value_as_of: null,
    value_basis: null,
    unrealized_gain: null,
    unrealized_gain_converted: null,
    codes: [],
    gaps: ["value_unavailable"],
  };
  const incomplete = (amount: string): Figure => ({
    ...available(amount, 2),
    complete_total: null,
    position_count: 3,
    reasons: ["value_unavailable"],
    status: "partial",
  });
  return {
    ...doc,
    rows: [...doc.rows, unknown],
    observations: [
      doc.observations[0],
      { ...doc.observations[1], position_count: 3 },
    ],
    lines: [{ ...doc.lines[0], value: incomplete("6325.00") }, doc.lines[1]],
    value: incomplete("6325.00"),
    cost: available("5675.00", 3),
    unrealized_gain: incomplete("1025.00"),
    gaps: [
      {
        account_id: a2.id,
        instrument_id: unknown.instrument.id,
        code: "value_unavailable",
      },
    ],
  };
}
function v2Error(route: Route, status: number, code: string) {
  return route.fulfill({ status, json: { error: { code } } });
}

async function mockPage(
  page: Page,
  {
    initialCurrency = "CAD",
    analysis = (code: string) => good(code === "USD" ? "USD" : "CAD"),
    beforeAnalysis,
    beforePreferences,
  }: {
    initialCurrency?: string;
    analysis?: (code: string) => SecuritiesAnalysis;
    beforeAnalysis?: (route: Route, count: number) => Promise<boolean>;
    beforePreferences?: (route: Route) => Promise<boolean>;
  } = {},
) {
  let preferences = {
    ...defaultPreferences,
    reporting_currency: initialCurrency,
  };
  const requests: string[] = [];
  const saves: unknown[] = [];
  await page.route("**/api/v2/auth/csrf", (route) =>
    route.fulfill({
      json: { authenticated: true, csrf_token: "a".repeat(64) },
    }),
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
  await page.route("**/api/v2/auth/activity", (route) =>
    route.fulfill({ status: 204 }),
  );
  await page.route("**/api/v2/me/preferences", async (route) => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON();
      saves.push(body);
      if (await beforePreferences?.(route)) return;
      if (body.expected_revision !== preferences.revision) {
        await v2Error(route, 409, "revision_conflict");
        return;
      }
      preferences = {
        ...preferences,
        reporting_currency: body.reporting_currency,
        revision: preferences.revision + 1,
      };
    }
    if (
      route.request().method() !== "PUT" &&
      (await beforePreferences?.(route))
    )
      return;
    await route.fulfill({ json: preferences });
  });
  await page.route("**/api/v2/market/status", (route) =>
    v2Error(route, 404, "not_found"),
  );
  await page.route("**/api/v2/analysis/securities?*", async (route) => {
    const code =
      new URL(route.request().url()).searchParams.get("currency") ?? "";
    requests.push(code);
    if (!(await beforeAnalysis?.(route, requests.length)))
      await route.fulfill({ json: analysis(code) });
  });
  return { requests, saves };
}

const unexpectedRequests = new WeakMap<Page, string[]>();
test.beforeEach(async ({ page }) => {
  const unexpected: string[] = [];
  unexpectedRequests.set(page, unexpected);
  page.on("request", (request) => {
    const { pathname } = new URL(request.url());
    if (/^\/api\/(v1\/|v2\/import)/.test(pathname)) unexpected.push(pathname);
  });
});
test.afterEach(({ page }) => {
  expect(unexpectedRequests.get(page)).toEqual([]);
});

const investments = "/app/investments";
const headline = (page: Page) => page.locator(".analysis-headline-value");

test("AC-ANL-012B-01 shows converted values, and holdings filter and sort", async ({
  page,
}) => {
  await mockPage(page);
  await page.goto(investments);
  await expect(headline(page)).toHaveText("CA$6,325.00");
  await expect(page.locator(".analysis-headline-gain").first()).toContainText(
    "CA$1,025.00",
  );
  await expect(page.locator(".analysis-headline-gain").first()).toContainText(
    "19.34%",
  );
  await expect(page.getByRole("main")).not.toContainText(
    /bitcoin|btc|edition/i,
  );
  const holdings = page.getByRole("table", { name: "Holdings", exact: true });
  for (const [ticker, value, weight] of [
    ["XEQT", "3,200.00", "50.59%"],
    ["VTI", "3,125.00", "49.41%"],
  ]) {
    const row = holdings.getByRole("row").filter({ hasText: ticker });
    await expect(
      row.getByRole("cell", { name: value, exact: true }),
    ).toBeVisible();
    await expect(
      row.getByRole("cell", { name: weight, exact: true }),
    ).toBeVisible();
  }
  const valueSort = holdings.getByRole("button", {
    name: "Value (CAD)",
    exact: true,
  });
  await valueSort.click();
  await expect(
    holdings.getByRole("columnheader", { name: "Value (CAD)", exact: true }),
  ).toHaveAttribute("aria-sort", "ascending");
  await expect(holdings.locator("tbody tr").first()).toContainText("VTI");
  await valueSort.click();
  await expect(holdings.locator("tbody tr").first()).toContainText("XEQT");
  await page.getByRole("searchbox", { name: "Search holdings" }).fill("xeqt");
  await expect(
    holdings.getByRole("row").filter({ hasText: "VTI" }),
  ).toHaveCount(0);
  await page.getByRole("searchbox").fill("");
  await page
    .getByRole("combobox", { name: "Account", exact: true })
    .selectOption({ label: "Example RRSP" });
  await expect(
    holdings.getByRole("row").filter({ hasText: "XEQT" }),
  ).toHaveCount(0);
  await page
    .getByRole("combobox", { name: "Native currency" })
    .selectOption("CAD");
  await expect(
    holdings.getByRole("row").filter({ hasText: "VTI" }),
  ).toHaveCount(0);
});

test("AC-ANL-012B-02 keeps cash in its own table", async ({ page }) => {
  await mockPage(page);
  await page.goto(investments);
  const cash = page.getByRole("table", {
    name: "Cash by account",
    exact: true,
  });
  const a1 = cash.getByRole("row").filter({ hasText: "Example TFSA" });
  const a2 = cash.getByRole("row").filter({ hasText: "Example RRSP" });
  await expect(
    a1.getByRole("cell", { name: "100.00 USD", exact: true }),
  ).toBeVisible();
  await expect(
    a1.getByRole("cell", { name: "125.00", exact: true }),
  ).toBeVisible();
  await expect(
    a2.getByRole("cell", { name: "150.00 CAD", exact: true }),
  ).toBeVisible();
  await expect(
    a2.getByRole("cell", { name: "150.00", exact: true }),
  ).toBeVisible();
  await expect(cash).not.toContainText(
    /XEQT|VTI|Book cost|Unrealized gain|Weight/,
  );
  await expect(
    page.getByRole("table", { name: "Holdings", exact: true }),
  ).not.toContainText(/150\.00 CAD|100\.00 USD/);
});

test("AC-ANL-012B-03 persists USD and reloads directly in USD", async ({
  page,
}) => {
  const { requests, saves } = await mockPage(page);
  await page.goto(investments);
  await expect(headline(page)).toHaveText("CA$6,325.00");
  await page
    .getByRole("combobox", { name: "Reporting currency" })
    .selectOption("USD");
  await expect(headline(page)).toHaveText("US$5,060.00");
  expect(requests).toEqual(["CAD", "USD"]);
  expect(saves).toEqual([
    {
      locale: "en-CA",
      time_zone: "UTC",
      reporting_currency: "USD",
      expected_revision: 0,
    },
  ]);
  const holdings = page.getByRole("table", { name: "Holdings", exact: true });
  await expect(
    holdings.getByRole("columnheader", { name: "Value (USD)", exact: true }),
  ).toBeVisible();
  const allocation = page.getByRole("table", {
    name: "Value by account (USD)",
    exact: true,
  });
  for (const [label, amount, share] of [
    ["Example TFSA", "2,660.00", "50.38%"],
    ["Example RRSP", "2,620.00", "49.62%"],
  ]) {
    const row = allocation.getByRole("row").filter({ hasText: label });
    await expect(
      row.getByRole("cell", { name: amount, exact: true }),
    ).toBeVisible();
    await expect(
      row.getByRole("cell", { name: share, exact: true }),
    ).toBeVisible();
  }
  for (const by of ["account", "asset class", "currency"]) {
    await expect(
      page.getByRole("img", { name: `Value by ${by} (USD)`, exact: true }),
    ).toBeVisible();
  }
  requests.length = 0;
  await page.reload();
  await expect(headline(page)).toHaveText("US$5,060.00");
  expect(requests).toEqual(["USD"]);
});

test("AC-ANL-012B-03 shows CAD without overwriting an unsupported preference", async ({
  page,
}) => {
  const { requests, saves } = await mockPage(page, { initialCurrency: "EUR" });
  await page.goto(investments);
  await expect(
    page.getByText("EUR is not available on this page. Showing CAD."),
  ).toBeVisible();
  await expect(headline(page)).toHaveText("CA$6,325.00");
  expect(requests).toEqual(["CAD"]);
  expect(saves).toEqual([]);
});

test("AC-ANL-012B-03 waits for preferences without displaying zero or sending a CAD request", async ({
  page,
}) => {
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  const { requests } = await mockPage(page, {
    initialCurrency: "USD",
    beforePreferences: async () => {
      await held;
      return false;
    },
  });
  await page.goto(investments);
  try {
    const main = page.getByRole("main");
    await expect(
      main.getByRole("heading", { name: "Value history", exact: true }),
    ).toBeVisible();
    await expect(
      main.getByRole("combobox", { name: "Reporting currency" }),
    ).toBeDisabled();
    await expect(main).not.toContainText(/0\.00|\$0/);
    expect(requests).toEqual([]);
  } finally {
    release();
  }
  await expect(headline(page)).toHaveText("US$5,060.00");
  expect(requests).toEqual(["USD"]);
});

test("AC-ANL-012B-03 keeps the visit currency when saving the default fails", async ({
  page,
}) => {
  let fail = true;
  const { saves } = await mockPage(page, {
    beforePreferences: async (route) => {
      if (route.request().method() !== "PUT" || !fail) return false;
      fail = false;
      await v2Error(route, 503, "instance_not_ready");
      return true;
    },
  });
  await page.goto(investments);
  await expect(headline(page)).toHaveText("CA$6,325.00");
  await page
    .getByRole("combobox", { name: "Reporting currency" })
    .selectOption("USD");
  await expect(headline(page)).toHaveText("US$5,060.00");
  await expect(page.getByRole("alert")).toHaveText(
    "Couldn’t save USD as your default.",
  );
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(
    page.getByRole("combobox", { name: "Reporting currency" }),
  ).toBeEnabled();
  expect(saves).toHaveLength(2);
  await page.reload();
  await expect(headline(page)).toHaveText("US$5,060.00");
});

test("AC-ANL-012B-04 labels a partial subtotal without inventing a total or percent", async ({
  page,
}) => {
  await mockPage(page, { analysis: partial });
  await page.goto(investments);
  await expect(headline(page)).toContainText("CA$6,325.00");
  await headline(page).getByText("Partial", { exact: true }).click();
  await expect(
    headline(page).getByText("A holding’s value is unavailable."),
  ).toBeVisible();
  await expect(headline(page)).not.toContainText(/total/i);
  const xyz = page
    .getByRole("table", { name: "Holdings", exact: true })
    .getByRole("row")
    .filter({ hasText: "XYZ" });
  await expect(xyz.getByRole("cell").nth(4)).toHaveText("—");
  const gain = page.locator(".analysis-headline-gain").first();
  await expect(gain).toContainText("CA$1,025.00");
  await expect(gain).toContainText("Partial");
  await expect(gain).not.toContainText("%");
  await expect(page.getByText("CA$5,675.00", { exact: true })).toBeVisible();
});

test("AC-ANL-012B-05 retains prior values during refresh and retries a stale response", async ({
  page,
}) => {
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  await mockPage(page, {
    beforeAnalysis: async (route, n) => {
      if (n === 2) {
        await held;
        await v2Error(route, 503, "instance_not_ready");
        return true;
      }
      if (n === 3) {
        await route.fulfill({
          json: { ...good("CAD"), valuation_time: "2026-12-02T15:00:00Z" },
        });
        return true;
      }
      return false;
    },
  });
  await page.goto(investments);
  await expect(headline(page)).toHaveText("CA$6,325.00");
  const checked = page.getByText(/^Prices and rates checked/);
  await expect(checked).toContainText("Dec 1, 2026");
  await page.getByRole("button", { name: "Refresh", exact: true }).click();
  try {
    await expect(
      page.getByRole("status").filter({ hasText: "Updating…" }),
    ).toBeVisible();
    await expect(headline(page)).toHaveText("CA$6,325.00");
  } finally {
    release();
  }
  await expect(page.getByRole("alert")).toContainText("Couldn’t refresh");
  await expect(checked).toContainText("Dec 1, 2026");
  await expect(headline(page)).toHaveText("CA$6,325.00");
  await page.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(checked).toContainText("Dec 2, 2026");
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("AC-ANL-113-01 AC-ANL-113-02 AC-ANL-113-03 keeps the last values when a currency switch fails", async ({
  page,
}) => {
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  const { requests } = await mockPage(page, {
    beforeAnalysis: async (route, n) => {
      if (n === 2) {
        // First USD request: hold it, then answer 503.
        await held;
        await v2Error(route, 503, "instance_not_ready");
        return true;
      }
      return false;
    },
  });
  await page.goto(investments);
  const main = page.getByRole("main");
  const holdings = page.getByRole("table", { name: "Holdings", exact: true });
  const checked = page.getByText(/^Prices and rates checked/);
  await expect(headline(page)).toHaveText("CA$6,325.00");
  await expect(checked).toContainText("Dec 1, 2026");
  await page
    .getByRole("combobox", { name: "Reporting currency" })
    .selectOption("USD");
  try {
    await expect(
      page.getByRole("status").filter({ hasText: "Updating…" }),
    ).toBeVisible();
    await expect(headline(page)).toHaveText("CA$6,325.00");
  } finally {
    release();
  }
  await expect(page.getByRole("alert")).toContainText("Couldn’t refresh");
  await expect(headline(page)).toHaveText("CA$6,325.00");
  await expect(
    holdings.getByRole("columnheader", { name: "Value (CAD)", exact: true }),
  ).toBeVisible();
  await expect(
    holdings.getByRole("columnheader", { name: "Value (USD)", exact: true }),
  ).toHaveCount(0);
  await expect(
    holdings
      .getByRole("row")
      .filter({ hasText: "XEQT" })
      .getByRole("cell", { name: "3,200.00", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("table", { name: "Value by account (CAD)", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("table", { name: "Value by account (USD)", exact: true }),
  ).toHaveCount(0);
  await expect(main).not.toContainText("US$");
  await expect(checked).toContainText("Dec 1, 2026");
  await expect(
    page.getByRole("heading", { level: 1, name: "Stock/Bond", exact: true }),
  ).toBeVisible();
  await expect(holdings).toBeVisible();
  await page.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(headline(page)).toHaveText("US$5,060.00");
  await expect(
    holdings.getByRole("columnheader", { name: "Value (USD)", exact: true }),
  ).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
  expect(requests).toEqual(["CAD", "USD", "USD"]);
});

test("AC-ANL-012B-06 offers Sources without showing zero for an empty document", async ({
  page,
}) => {
  await mockPage(page, { analysis: () => empty });
  await page.goto(investments);
  await expect(
    page.getByRole("link", { name: "Enable a source", exact: true }),
  ).toHaveAttribute("href", "/app/sources");
  await expect(page.getByRole("main")).not.toContainText(/0\.00|\$0/);
});

test("AC-ANL-012B-07 has no synthetic plot before daily prices arrive", async ({
  page,
}) => {
  await mockPage(page);
  await page.goto(investments);
  const history = page.locator("section").filter({
    has: page.getByRole("heading", { name: "Value history", exact: true }),
  });
  await expect(
    history.getByText(
      "A value history appears when daily prices are available.",
    ),
  ).toBeVisible();
  await expect(history.getByRole("button")).toHaveCount(0);
  await expect(history.getByRole("img")).toHaveCount(0);
});

test("AC-MKT-009B toolbar refresh polls market status and refetches analysis", async ({
  page,
}) => {
  let statusCalls = 0;
  await mockPage(page, {
    beforeAnalysis: async (route, count) => {
      if (count === 2) {
        await route.fulfill({
          json: { ...good("CAD"), valuation_time: "2026-12-02T15:00:00Z" },
        });
        return true;
      }
      return false;
    },
  });
  await page.route("**/api/v2/market/status", async (route) => {
    statusCalls += 1;
    const fresh = statusCalls > 1;
    await route.fulfill({
      json: {
        as_of: fresh ? "2026-12-02T15:00:00.000000Z" : null,
        last_checked_at: fresh ? "2026-12-02T15:05:00.000000Z" : null,
        running: false,
        refresh_available: true,
        completed_round: fresh ? "1" : "0",
        listings: [],
      },
    });
  });
  await page.route("**/api/v2/market/refresh", (route) =>
    route.fulfill({
      status: 202,
      json: {
        outcome: "queued",
        round: "1",
        checked_at: "2026-12-02T15:00:00.000000Z",
        running: true,
      },
    }),
  );
  await page.goto(investments);
  await expect(headline(page)).toHaveText("CA$6,325.00");
  const checked = page.getByText(/^Prices and rates checked/);
  await expect(checked).toContainText("Dec 1, 2026");
  await page.getByRole("button", { name: "Refresh", exact: true }).click();
  await expect(
    page.getByRole("status").filter({ hasText: "Updating…" }),
  ).toBeVisible();
  await expect(checked).toContainText("Dec 2, 2026");
  await expect(page.getByRole("alert")).toHaveCount(0);
  expect(statusCalls).toBeGreaterThan(1);
});

test("AC-MKT-009B development StrictMode remount keeps Refresh polling alive", async ({
  page,
}) => {
  const port = await new Promise<number>((resolve, reject) => {
    const probe = createNetServer();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const address = probe.address();
      if (typeof address !== "object" || address == null) {
        reject(new Error("no synthetic port"));
        return;
      }
      probe.close(() => resolve(address.port));
    });
  });
  const server = await createViteServer({
    root: fileURLToPath(new URL("../..", import.meta.url)),
    logLevel: "silent",
    server: { host: "127.0.0.1", port, strictPort: true, hmr: false },
  });
  try {
    await server.listen();
    let refreshRequested = false;
    let statusCalls = 0;
    await mockPage(page);
    await page.route("**/api/v2/market/status", async (route) => {
      statusCalls += 1;
      await route.fulfill({
        json: {
          as_of: refreshRequested ? "2026-12-02T15:00:00.000000Z" : null,
          last_checked_at: refreshRequested
            ? "2026-12-02T15:05:00.000000Z"
            : null,
          running: false,
          refresh_available: true,
          completed_round: refreshRequested ? "1" : "0",
          listings: refreshRequested
            ? [
                {
                  key: "XTSE:VEQT",
                  kind: "security",
                  mic: "XTSE",
                  symbol: "VEQT",
                  status: "fresh",
                  price: { amount: "10", currency: "CAD" },
                  as_of: "2026-12-02T15:00:00.000000Z",
                  checked_at: "2026-12-02T15:05:00.000000Z",
                  reason: null,
                  needs_newer_import: false,
                },
              ]
            : [],
        },
      });
    });
    await page.route("**/api/v2/market/refresh", (route) => {
      refreshRequested = true;
      return route.fulfill({
        status: 202,
        json: {
          outcome: "queued",
          round: "1",
          checked_at: "2026-12-02T15:00:00.000000Z",
          running: true,
        },
      });
    });
    await page.goto(`http://127.0.0.1:${port}/app/investments`);
    await expect(headline(page)).toHaveText("CA$6,325.00");
    const checked = page.getByText(/^Prices and rates checked/);
    await expect(checked).toContainText("Dec 1, 2026");
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    await expect(checked).toContainText("Dec 2, 2026");
    await expect(
      page.getByRole("status").filter({ hasText: "Updating…" }),
    ).toHaveCount(0);
    await expect(page.getByRole("alert")).toHaveCount(0);
    expect(statusCalls).toBeGreaterThan(1);
  } finally {
    await server.close();
  }
});

test("AC-MKT-009B market refresh failure keeps previous values with Retry", async ({
  page,
}) => {
  await mockPage(page);
  await page.route("**/api/v2/market/status", (route) =>
    route.fulfill({
      json: {
        as_of: null,
        last_checked_at: null,
        running: false,
        refresh_available: true,
        completed_round: "0",
        listings: [],
      },
    }),
  );
  await page.route("**/api/v2/market/refresh", (route) =>
    v2Error(route, 500, "internal_error"),
  );
  await page.goto(investments);
  await expect(headline(page)).toHaveText("CA$6,325.00");
  await page.getByRole("button", { name: "Refresh", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("Couldn’t refresh");
  await expect(headline(page)).toHaveText("CA$6,325.00");
  await expect(
    page.getByRole("button", { name: "Retry", exact: true }),
  ).toBeVisible();
});

for (const [name, fixture] of [
  ["good", () => good("CAD")],
  ["partial", partial],
] as const) {
  test(`AC-ANL-012B-08 uses plain status text and distinct accessible table names (${name})`, async ({
    page,
  }) => {
    await mockPage(page, { analysis: fixture });
    await page.goto(investments);
    await expect(headline(page)).toContainText("CA$6,325.00");
    const main = page.getByRole("main");
    for (const summary of await main.locator("summary").all())
      await summary.click();
    await expect(main).not.toContainText(/\b[a-z]+_[a-z_]+\b/);
    await expect(main.locator("table caption")).toHaveCount(0);
    await expect(
      main.getByRole("table", { name: "Holdings", exact: true }),
    ).toBeVisible();
  });
}

test("AC-ANL-012B-09 has keyboard focus, accessible charts, locales and responsive layout", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await mockPage(page);
  await page.goto(investments);
  const main = page.getByRole("main");
  const primary = main.getByRole("heading", { level: 1 });
  await expect(primary).toHaveCount(1);
  await expect(headline(page)).toHaveText("CA$6,325.00");

  // Walk the actual document tab order from the heading.
  const holdings = main.getByRole("table", { name: "Holdings", exact: true });
  const controls = [
    main.getByRole("combobox", { name: "Reporting currency" }),
    main.getByRole("button", { name: "Refresh", exact: true }),
    main.getByRole("searchbox", { name: "Search holdings" }),
    main.getByRole("combobox", { name: "Account", exact: true }),
    main.getByRole("combobox", { name: "Native currency", exact: true }),
    ...(await holdings.getByRole("button").all()),
  ];
  await primary.focus();
  for (const control of controls) {
    for (
      let step = 0;
      step < 30 &&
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
    await expect(
      main.getByRole("table", { name: "Value by account (CAD)", exact: true }),
    ).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  }

  await page.setViewportSize({ width: 1024, height: 768 });
  const language = page.getByRole("complementary").getByRole("combobox");
  for (const locale of ["zh-TW", "zh-CN"] as const) {
    await language.selectOption(locale);
    await expect(page.locator("html")).toHaveAttribute("lang", locale);
    const catalog: Record<string, string> = JSON.parse(
      readFileSync(
        new URL(`../../src/locales/${locale}.json`, import.meta.url),
        "utf8",
      ),
    );
    await expect(primary).toHaveText(catalog["wlP0011a.investments"]);
    for (const suffix of [
      "history",
      "keyFigures",
      "allocation",
      "holdings",
      "cash",
    ]) {
      await expect(
        main.getByRole("heading", {
          level: 2,
          name: catalog[`anl012b.${suffix}`],
          exact: true,
        }),
      ).toBeVisible();
    }
    await page.setViewportSize({ width: 375, height: 812 });
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    await page.setViewportSize({ width: 1024, height: 768 });
  }
});
