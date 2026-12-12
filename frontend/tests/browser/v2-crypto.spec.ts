import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { readFileSync } from "node:fs";
import type { CryptoAnalysis } from "../../src/v2/crypto-model";
import type { Preferences } from "../../src/v2/preferences";

type Row = CryptoAnalysis["rows"][number];
type Figure = CryptoAnalysis["value"];
type Activity = CryptoAnalysis["crypto"]["activities"][number];
type Account = Row["account"];

const x1: Account = {
  id: "X1",
  label: "Example Exchange",
  category: "synthetic",
  role: "crypto",
};
const x2: Account = {
  id: "X2",
  label: "Example Broker",
  category: "synthetic",
  role: "crypto",
};
const defaultPreferences: Preferences = {
  locale: "en-CA",
  time_zone: "UTC",
  reporting_currency: "CAD",
  revision: 0,
};
const money = (amount: string, currency: string) => ({ amount, currency });
const available = (amount: string, count = 2): Figure => ({
  status: "available",
  known_subtotal: amount,
  complete_total: amount,
  counted_count: count,
  position_count: count,
  reasons: [],
});
const partial = (
  amount: string,
  count = 1,
  total = 2,
  reasons: Figure["reasons"] = ["cost_unavailable"],
): Figure => ({
  status: "partial",
  known_subtotal: amount,
  complete_total: null,
  counted_count: count,
  position_count: total,
  reasons,
});
const unusable = (reason: Figure["reasons"][number]): Figure => ({
  status: "unavailable",
  known_subtotal: null,
  complete_total: null,
  counted_count: 0,
  position_count: 0,
  reasons: [reason],
});
const activity = (
  group: string,
  kind: "BUY" | "SELL",
  accountId: string,
  instrumentId: string,
  quantity: string,
  cost: { amount: string; currency: string } | null,
  occurredAt: string,
): Activity => ({
  economic_group_id: group,
  kind,
  account_id: accountId,
  instrument_id: instrumentId,
  quantity,
  cost,
  occurred_at: occurredAt,
  has_crypto_fee: false,
});
function row(
  account: Account,
  instrumentId: string,
  symbol: string,
  network: string,
  quantity: string,
  converted: string,
  costConverted: string,
  gainConverted: string,
  codes: Row["codes"] = [],
): Row {
  const btc = instrumentId === "I-BTC";
  return {
    asset_class: "crypto",
    account,
    instrument: {
      id: instrumentId,
      kind: "CRYPTO",
      currency: "USD",
      ticker: null,
      mic: null,
      symbol,
      network,
    },
    quantity,
    btc_equivalent: true,
    value: money(btc ? "1000.00" : "2000.00", "USD"),
    value_converted: converted,
    value_as_of: "2026-12-01T14:59:00+00:00",
    value_basis: "quote",
    cost: money(btc ? "1000.00" : "2600.00", "CAD"),
    cost_converted: costConverted,
    cost_status: "known",
    book_cost_cad: null,
    unrealized_gain: money(btc ? "250.00" : "-100.00", "CAD"),
    unrealized_gain_converted: gainConverted,
    codes,
    gaps: [],
  };
}
function base(): CryptoAnalysis {
  return {
    scope: "crypto",
    contract_version: 1,
    report_currency: "CAD",
    calculation_id: "synthetic-crypto",
    fact_generation: { accepted: "0", mapping: "0" },
    valuation_time: "2026-12-01T15:00:00.000000Z",
    references: {
      btc: {
        status: "available",
        as_of: "2026-12-01T14:59:00+00:00",
        price: money("100000.00", "USD"),
        source: "Coinbase Exchange",
      },
      fx: [
        {
          currency: "CAD",
          per_pivot: "1.25",
          effective_date: "2026-11-30",
          source: "Bank of Canada",
        },
      ],
      fx_pivot: "USD",
    },
    assumptions: ["acquisitions_assumed_held"],
    gaps: [],
    rows: [
      row(
        x1,
        "I-BTC",
        "BTC",
        "bitcoin",
        "0.010",
        "1250.00",
        "1000.00",
        "250.00",
      ),
      row(
        x2,
        "I-LBTC",
        "LBTC",
        "liquid",
        "0.020",
        "2500.00",
        "2600.00",
        "-100.00",
        ["valued_as_btc_equivalent"],
      ),
    ],
    observations: [],
    lines: [
      {
        asset_class: "crypto",
        native_known: [money("3000.00", "USD")],
        value: available("3750.00"),
      },
    ],
    value: available("3750.00"),
    cost: available("3600.00"),
    unrealized_gain: available("150.00"),
    crypto: {
      basis: "acquisitions_assumed_held",
      state: "tracked",
      btc_equivalent_quantity: "0.030",
      btc_equivalent_purchased_quantity: "0.030",
      purchases_counted: 2,
      sales_counted: false,
      sales_counted_count: 0,
      activities: [
        activity(
          "G1",
          "BUY",
          "X1",
          "I-BTC",
          "0.010",
          money("1000.00", "CAD"),
          "2026-09-15",
        ),
        activity(
          "G2",
          "BUY",
          "X2",
          "I-LBTC",
          "0.020",
          money("2600.00", "CAD"),
          "2026-10-20T16:30:00Z",
        ),
      ],
      excluded: {},
      spending: available("3600.00"),
      purchase_rate: {
        status: "available",
        rate: money("120000.00", "CAD"),
        reasons: [],
      },
    },
  };
}
function good(currency: "CAD" | "USD"): CryptoAnalysis {
  if (currency === "CAD") return base();
  const doc = base();
  doc.report_currency = "USD";
  doc.rows = [
    row(x1, "I-BTC", "BTC", "bitcoin", "0.010", "1000.00", "800.00", "200.00"),
    row(
      x2,
      "I-LBTC",
      "LBTC",
      "liquid",
      "0.020",
      "2000.00",
      "2080.00",
      "-80.00",
      ["valued_as_btc_equivalent"],
    ),
  ];
  doc.lines = [
    {
      asset_class: "crypto",
      native_known: [money("3000.00", "USD")],
      value: available("3000.00"),
    },
  ];
  doc.value = available("3000.00");
  doc.cost = available("2880.00");
  doc.unrealized_gain = available("120.00");
  doc.crypto.spending = available("2880.00");
  return doc;
}
function transfers(): CryptoAnalysis {
  const doc = base();
  doc.crypto.excluded = { not_acquisition: 2, balance_observation: 1 };
  doc.observations = [
    {
      account_id: "X1",
      observed_at: "2026-11-30",
      coverage_status: "complete",
      position_count: 1,
    },
  ];
  return doc;
}
function unknownCost(): CryptoAnalysis {
  const doc = base();
  doc.rows[1] = {
    ...doc.rows[1],
    cost: null,
    cost_converted: null,
    cost_status: "unavailable",
    unrealized_gain: null,
    unrealized_gain_converted: null,
    gaps: ["cost_unavailable"],
  };
  doc.cost = partial("1000.00");
  doc.unrealized_gain = partial("250.00");
  doc.crypto.spending = partial("1000.00");
  doc.crypto.activities[1] = { ...doc.crypto.activities[1], cost: null };
  doc.crypto.purchase_rate = {
    status: "unavailable",
    rate: null,
    reasons: ["cost_unavailable"],
  };
  doc.gaps = [
    { code: "cost_unavailable", account_id: "X2", instrument_id: "I-LBTC" },
  ];
  return doc;
}
function countedSale(): CryptoAnalysis {
  const doc = base();
  doc.crypto.sales_counted = true;
  doc.crypto.sales_counted_count = 1;
  doc.crypto.btc_equivalent_quantity = "0.025";
  doc.crypto.btc_equivalent_purchased_quantity = "0.030";
  doc.crypto.activities.push(
    activity("G3", "SELL", "X1", "I-BTC", "-0.005", null, "2026-11-01"),
  );
  doc.rows[0] = {
    ...doc.rows[0],
    quantity: "0.005",
    value: money("500.00", "USD"),
    value_converted: "625.00",
    cost: money("1000.00", "CAD"),
    cost_converted: "1000.00",
    unrealized_gain: null,
    unrealized_gain_converted: null,
    codes: ["sales_counted"],
  };
  doc.value = available("3125.00");
  doc.cost = available("3600.00");
  doc.unrealized_gain = partial("-100.00", 1, 2, ["sales_counted"]);
  doc.assumptions = ["acquisitions_assumed_held", "sales_counted"];
  doc.lines = [
    {
      asset_class: "crypto",
      native_known: [money("2500.00", "USD")],
      value: available("3125.00"),
    },
  ];
  return doc;
}
function empty(): CryptoAnalysis {
  const figure = unusable("no_eligible_acquisitions");
  return {
    ...base(),
    calculation_id: "synthetic-crypto-empty",
    references: {
      btc: { status: "unavailable", as_of: null, price: null, source: null },
      fx: [],
      fx_pivot: "USD",
    },
    rows: [],
    observations: [],
    assumptions: [],
    gaps: [],
    lines: [{ asset_class: "crypto", native_known: [], value: figure }],
    value: figure,
    cost: figure,
    unrealized_gain: figure,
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
      spending: figure,
      purchase_rate: {
        status: "unavailable",
        rate: null,
        reasons: ["no_eligible_acquisitions"],
      },
    },
  };
}
function snapshotsOnly(): CryptoAnalysis {
  const doc = empty();
  doc.crypto.excluded = { balance_observation: 1 };
  return doc;
}
function v2Error(route: Route, status: number, code: string) {
  return route.fulfill({ status, json: { error: { code } } });
}

async function mockCryptoPage(
  page: Page,
  {
    initialCurrency = "CAD",
    analysis = (code: string) => good(code === "USD" ? "USD" : "CAD"),
    beforeAnalysis,
  }: {
    initialCurrency?: string;
    analysis?: (code: string) => CryptoAnalysis;
    beforeAnalysis?: (route: Route, count: number) => Promise<boolean>;
  } = {},
) {
  let preferences = {
    ...defaultPreferences,
    reporting_currency: initialCurrency,
  };
  const requests: string[] = [];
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
    await route.fulfill({ json: preferences });
  });
  await page.route("**/api/v2/analysis/crypto?*", async (route) => {
    const code =
      new URL(route.request().url()).searchParams.get("currency") ?? "";
    requests.push(code);
    if (!(await beforeAnalysis?.(route, requests.length)))
      await route.fulfill({ json: analysis(code) });
  });
  return { requests };
}

const crypto = "/app/crypto";
const headline = (page: Page) => page.locator(".analysis-headline-value");
const keyFigures = (page: Page) =>
  page.locator("section").filter({
    has: page.getByRole("heading", { name: "Key figures", exact: true }),
  });
const table = (page: Page, name: string) =>
  page.getByRole("table", { name, exact: true });

const unexpectedRequests = new WeakMap<Page, string[]>();
test.beforeEach(async ({ page }) => {
  const unexpected: string[] = [];
  unexpectedRequests.set(page, unexpected);
  page.on("request", (request) => {
    const { pathname } = new URL(request.url());
    if (/^\/api\/(v1\/|v2\/import|v2\/sources)/.test(pathname))
      unexpected.push(pathname);
  });
});
test.afterEach(({ page }) => {
  expect(unexpectedRequests.get(page)).toEqual([]);
});

test("AC-ANL-012C-01 shows the purchased quantity, figures and monthly rows", async ({
  page,
}) => {
  await mockCryptoPage(page);
  await page.goto(crypto);
  await expect(headline(page)).toHaveText("CA$3,750.00");
  await expect(page.locator(".analysis-headline-gain")).toContainText(
    "CA$150.00",
  );
  await expect(page.locator(".analysis-headline-gain")).toContainText("4.17%");
  const figures = keyFigures(page);
  await expect(figures).toContainText("0.03000000 BTC");
  await expect(figures).not.toContainText("After counted sales");
  await expect(figures).not.toContainText("Sales reported in your imports");
  await expect(figures).toContainText("CA$3,600.00");
  await expect(figures).toContainText("2 of 2 purchases have a known cost");
  await expect(figures).toContainText("120,000.00 CAD per BTC");
  await expect(figures).toContainText("US$100,000.00");
  const monthly = table(page, "Purchases by month");
  const september = monthly.getByRole("row").filter({ hasText: "Sep 2026" });
  await expect(september).toContainText("0.01000000");
  await expect(september).toContainText("1,000.00 CAD");
  await expect(september).toContainText("1 of 1");
  await expect(september).toContainText("100,000.00 CAD per BTC");
  const october = monthly.getByRole("row").filter({ hasText: "Oct 2026" });
  await expect(october).toContainText("0.02000000");
  await expect(october).toContainText("2,600.00 CAD");
  await expect(october).toContainText("130,000.00 CAD per BTC");
  const cumulative = table(page, "Cumulative acquisitions");
  await expect(cumulative).toContainText("0.01000000");
  await expect(cumulative).toContainText("0.03000000");
});

test("AC-ANL-012C-01 chooses the reporting currency and keeps the cost currency", async ({
  page,
}) => {
  const { requests } = await mockCryptoPage(page);
  await page.goto(crypto);
  await expect(headline(page)).toHaveText("CA$3,750.00");
  await page
    .getByRole("combobox", { name: "Reporting currency" })
    .selectOption("USD");
  await expect(headline(page)).toHaveText("US$3,000.00");
  await expect(keyFigures(page)).toContainText("US$2,880.00");
  await expect(table(page, "Value by source (USD)")).toBeVisible();
  await expect(keyFigures(page)).toContainText("120,000.00 CAD per BTC");
  expect(requests.at(-1)).toBe("USD");
});

test("AC-ANL-012C-01 shows the net quantity and purchases-only chart after a sale", async ({
  page,
}) => {
  await mockCryptoPage(page, { analysis: () => countedSale() });
  await page.goto(crypto);
  await expect(headline(page)).toHaveText("CA$3,125.00");
  const figures = keyFigures(page);
  await expect(figures).toContainText("0.03000000 BTC");
  await expect(figures).toContainText("After counted sales: 0.02500000 BTC");
  await expect(figures).toContainText(
    "Sales reported in your imports are subtracted from the estimated value.",
  );
  const monthly = table(page, "Purchases by month");
  await expect(
    monthly.getByRole("columnheader", { name: "Sold (BTC)" }),
  ).toBeVisible();
  const november = monthly.getByRole("row").filter({ hasText: "Nov 2026" });
  await expect(november).toContainText("0.00000000");
  await expect(november).toContainText("0.00500000");
  const cumulative = table(page, "Cumulative acquisitions");
  await expect(cumulative.getByRole("row")).toHaveCount(3);
  await expect(cumulative).toContainText("0.03000000");
  await expect(
    page.getByText("Purchases only; sales are not subtracted.", {
      exact: true,
    }),
  ).toBeVisible();
});

test("AC-ANL-012C-01 breaks value down by source and network", async ({
  page,
}) => {
  await mockCryptoPage(page);
  await page.goto(crypto);
  const source = table(page, "Value by source (CAD)");
  const sourceBroker = source
    .getByRole("row")
    .filter({ hasText: "Example Broker" });
  await expect(sourceBroker).toContainText("2,500.00");
  await expect(sourceBroker).toContainText("66.67%");
  const sourceExchange = source
    .getByRole("row")
    .filter({ hasText: "Example Exchange" });
  await expect(sourceExchange).toContainText("1,250.00");
  await expect(sourceExchange).toContainText("33.33%");
  const network = table(page, "Value by network (CAD)");
  await expect(
    network.getByRole("row").filter({ hasText: "Liquid" }),
  ).toContainText("2,500.00");
  await expect(
    network.getByRole("row").filter({ hasText: "Bitcoin" }),
  ).toContainText("1,250.00");
  const holdings = table(page, "Holdings");
  const lbtc = holdings.getByRole("row").filter({ hasText: "LBTC" });
  await expect(lbtc).toContainText("LBTC · BTC-equivalent");
  await expect(lbtc).toContainText("0.02000000 LBTC");
  await expect(lbtc).toContainText("−100.00");
});

test("AC-ANL-012C-02 keeps transfers and balance snapshots out of acquisitions", async ({
  page,
}) => {
  await mockCryptoPage(page, { analysis: () => transfers() });
  await page.goto(crypto);
  await expect(headline(page)).toHaveText("CA$3,750.00");
  await expect(keyFigures(page)).toContainText("0.03000000 BTC");
  await expect(table(page, "Purchases by month").getByRole("row")).toHaveCount(
    3,
  );
  await expect(table(page, "Cumulative acquisitions")).toContainText(
    "0.03000000",
  );
  const details = page
    .locator("details")
    .filter({ hasText: "Not counted as purchases" });
  await expect(details).toContainText(
    "2 transfers or other activities that are not purchases",
  );
  await expect(details).toContainText("1 balance snapshot");
});

test("AC-ANL-012C-03 shows the known part of spending without inventing a rate", async ({
  page,
}) => {
  await mockCryptoPage(page, { analysis: () => unknownCost() });
  await page.goto(crypto);
  const figures = keyFigures(page);
  await expect(figures).toContainText("CA$1,000.00");
  await expect(figures).toContainText("Partial");
  await expect(figures).toContainText("1 of 2 purchases have a known cost");
  await expect(page.locator(".analysis-headline-gain")).toContainText(
    "CA$250.00",
  );
  await expect(page.locator(".analysis-headline-gain")).toContainText(
    "Partial",
  );
  await expect(page.locator(".analysis-headline-gain")).not.toContainText("%");
  const rateDetails = figures
    .locator("details")
    .filter({ hasText: "Not available" });
  await rateDetails.locator("summary").first().click();
  await expect(rateDetails).toContainText(
    "The source did not provide a usable cost.",
  );
  const october = table(page, "Purchases by month")
    .getByRole("row")
    .filter({ hasText: "Oct 2026" });
  await expect(october).toContainText("—");
  await expect(october).toContainText("0 of 1");
  const x2Row = table(page, "Holdings")
    .getByRole("row")
    .filter({ hasText: "LBTC" });
  await expect(x2Row).toContainText("—");
  await expect(page.getByRole("main")).not.toContainText("2,750.00");
});

test("AC-ANL-012C-04 offers a source for empty data and never renders zero", async ({
  page,
}) => {
  await mockCryptoPage(page, { analysis: () => empty() });
  await page.goto(crypto);
  await expect(
    page.getByRole("link", { name: "Enable a source", exact: true }),
  ).toHaveAttribute("href", "/app/sources");
  await expect(page.getByRole("main")).not.toContainText(
    /0\.00|0\.00000000|CA\$0|\$0/,
  );
});

test("AC-ANL-012C-04 offers an import for balances without purchases", async ({
  page,
}) => {
  await mockCryptoPage(page, { analysis: () => snapshotsOnly() });
  await page.goto(crypto);
  await expect(
    page.getByText(
      "Your imports contain balances but no purchases. Balances are not counted as purchases.",
    ),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Import a file", exact: true }),
  ).toHaveAttribute("href", "/app/import");
  await expect(page.getByRole("link", { name: "Enable a source" })).toHaveCount(
    0,
  );
});

test("AC-ANL-012C-04 shows data without waiting for a source catalog", async ({
  page,
}) => {
  const sourceRequests: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/v2/sources"))
      sourceRequests.push(request.url());
  });
  await mockCryptoPage(page);
  await page.goto(crypto);
  await expect(headline(page)).toHaveText("CA$3,750.00");
  await expect(table(page, "Value by source (CAD)")).toBeVisible();
  expect(sourceRequests).toEqual([]);
});

test("AC-ANL-012C-04 retries a failed Crypto analysis", async ({ page }) => {
  await mockCryptoPage(page, {
    beforeAnalysis: async (route, count) => {
      if (count === 1) {
        await v2Error(route, 500, "internal_error");
        return true;
      }
      return false;
    },
  });
  await page.goto(crypto);
  await expect(page.getByRole("alert")).toContainText(
    "Couldn’t load the Crypto analysis.",
  );
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(headline(page)).toHaveText("CA$3,750.00");
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("AC-ANL-012C-04 keeps the loading structure and never renders zero", async ({
  page,
}) => {
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  await mockCryptoPage(page, {
    beforeAnalysis: async (_route, count) => {
      if (count === 1) await held;
      return false;
    },
  });
  await page.goto(crypto);
  try {
    const main = page.getByRole("main");
    await expect(main.getByRole("heading", { level: 1 })).toHaveText("Crypto");
    for (const name of [
      "Value history",
      "Key figures",
      "By source and network",
      "Cumulative acquisitions",
      "Purchases by month",
    ]) {
      await expect(
        main.getByRole("heading", { level: 2, name, exact: true }),
      ).toBeVisible();
    }
    await expect(main.locator('[aria-busy="true"]')).toHaveCount(6);
    expect(await main.innerText()).not.toContain("0");
  } finally {
    release();
  }
  await expect(headline(page)).toHaveText("CA$3,750.00");
});

test("AC-ANL-012C-04 keeps values and shows a stale alert after a failed refresh", async ({
  page,
}) => {
  await mockCryptoPage(page, {
    beforeAnalysis: async (route, count) => {
      if (count === 2) {
        await v2Error(route, 503, "instance_not_ready");
        return true;
      }
      return false;
    },
  });
  await page.goto(crypto);
  await expect(headline(page)).toHaveText("CA$3,750.00");
  await page.getByRole("button", { name: "Refresh", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("Couldn’t refresh");
  await expect(
    page.getByText("Showing the last available values.", { exact: false }),
  ).toBeVisible();
  await expect(headline(page)).toHaveText("CA$3,750.00");
});

test("AC-ANL-012C-05 keeps provider names and banned wording out of every locale", async ({
  page,
}) => {
  await mockCryptoPage(page);
  await page.goto(crypto);
  const main = page.getByRole("main");
  const language = page.getByRole("complementary").getByRole("combobox");
  for (const [locale, h1, breakdown] of [
    ["en-CA", "Crypto", "By source and network"],
    ["zh-TW", "加密資產", "依來源與網路"],
    ["zh-CN", "加密资产", "按来源和网络"],
  ] as const) {
    await language.selectOption(locale);
    await expect(page.locator("html")).toHaveAttribute("lang", locale);
    await expect(main.getByRole("heading", { level: 1 })).toHaveText(h1);
    const outside = await main.evaluate((root, title) => {
      const clone = root.cloneNode(true) as HTMLElement;
      for (const section of clone.querySelectorAll("section")) {
        if (section.querySelector("h2")?.textContent === title)
          section.remove();
      }
      return clone.innerText;
    }, breakdown);
    expect(outside).not.toMatch(
      /opening|self-custod|example exchange|example broker|coinbase|bank of canada|wealthsimple|bull bitcoin/i,
    );
    expect(outside).not.toMatch(
      /\u671f\u521d|\u81ea\u8a17\u7ba1|\u81ea\u6258\u7ba1|\u81ea\u884c\u4fdd\u7ba1/,
    );
    const section = main.locator("section").filter({
      has: page.getByRole("heading", { level: 2, name: breakdown }),
    });
    await expect(section).toContainText("Example Exchange");
    await expect(section).toContainText("Example Broker");
    await expect(main).not.toContainText("Coinbase Exchange");
    await expect(main).not.toContainText("Bank of Canada");
  }
});

test("AC-ANL-012C-06 is keyboard reachable, accessible, labeled and responsive", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await mockCryptoPage(page);
  await page.goto(crypto);
  const main = page.getByRole("main");
  const primary = main.getByRole("heading", { level: 1 });
  await expect(primary).toHaveCount(1);
  await expect(headline(page)).toHaveText("CA$3,750.00");
  const holdings = table(page, "Holdings");
  const controls = [
    main.getByRole("combobox", { name: "Reporting currency" }),
    main.getByRole("button", { name: "Refresh", exact: true }),
    main.getByRole("searchbox", { name: "Search by source, asset or network" }),
    ...(await holdings.getByRole("button").all()),
  ];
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
  await expect(table(page, "Cumulative acquisitions")).toContainText(
    "0.03000000",
  );
  const cumulativeChart = main.getByRole("img", {
    name: "BTC-equivalent purchased over time",
    exact: true,
  });
  await expect(cumulativeChart).toBeVisible();
  await expect(
    main.getByText("−100.00", { exact: true }).first(),
  ).toBeVisible();
  await expect(main).not.toContainText(/[a-z]+_[a-z]+/);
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
    await expect(primary).toHaveText(catalog["wlP0011a.crypto"]);
    for (const key of [
      "anl012b.history",
      "anl012b.keyFigures",
      "anl012c.breakdown",
      "anl012c.cumulative",
      "anl012c.monthly",
    ]) {
      await expect(
        main.getByRole("heading", {
          level: 2,
          name: catalog[key],
          exact: true,
        }),
      ).toBeVisible();
    }
    const monthly = main.getByRole("table", {
      name: catalog["anl012c.monthly"],
      exact: true,
    });
    await expect(monthly).toContainText(
      catalog["anl012c.costKnownOf"]
        .replace("{counted}", "1")
        .replace("{total}", "1"),
    );
  }
});
