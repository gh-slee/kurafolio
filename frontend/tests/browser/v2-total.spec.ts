import { expect, type Page } from "@playwright/test";
import { formatSourceTime } from "../../src/v2/analysis-format";
import {
  catalogs,
  gate,
  homeUrl,
  keyboardAndLayout,
  mockTotal,
  analysisTest as test,
  totalUrl,
  unavailable,
} from "./total-browser";
import { totalE, totalO, totalP, totalS } from "./total-fixtures";

const heading = (page: Page) => page.locator(".analysis-headline");
const main = (page: Page) => page.getByRole("main");
const table = (page: Page, name: string) =>
  main(page).getByRole("table", { name, exact: true });
const row = (page: Page, name: string, text: string) =>
  table(page, name)
    .getByRole("row")
    .filter({ has: page.getByRole("cell", { name: text, exact: true }) });

test("AC-ANL-012D-01 Total first use has only an enable action and no figure", async ({
  page,
}) => {
  const { cryptoReads } = await mockTotal(page, { document: totalE });
  await page.goto(totalUrl);
  await expect(main(page).getByRole("heading", { level: 1 })).toHaveText(
    "Total",
  );
  await expect(
    main(page).getByRole("link", { name: "Enable a source" }),
  ).toHaveAttribute("href", "/app/sources");
  await expect(main(page).locator("a, button")).toHaveCount(1);
  await expect(main(page).locator(".analysis-toolbar")).toHaveCount(0);
  await expect(main(page)).not.toContainText(/CA\$|0\.00|\$0/);
  expect(cryptoReads).toEqual([]);
});

test("AC-ANL-012D-01 pending Total shows its structure but no zero", async ({
  page,
}) => {
  const hold = gate();
  await mockTotal(page, {
    document: totalE,
    beforeTotal: async () => {
      await hold.promise;
      return false;
    },
  });
  try {
    await page.goto(totalUrl);
    await expect(main(page).getByRole("heading", { level: 1 })).toHaveText(
      "Total",
    );
    await expect(main(page).getByRole("heading", { level: 2 })).toHaveCount(6);
    await expect(main(page).locator('[aria-busy="true"]')).toHaveCount(7);
    await expect(
      main(page).getByRole("combobox", { name: "Reporting currency" }),
    ).toBeDisabled();
    await expect(main(page)).not.toContainText("0");
  } finally {
    hold.resolve();
  }
  await expect(main(page).getByRole("link")).toHaveText("Enable a source");
});

test("AC-ANL-012D-01 Total snapshot-only state offers only the import action", async ({
  page,
}) => {
  const { cryptoReads } = await mockTotal(page, { document: totalO });
  await page.goto(totalUrl);
  await expect(main(page)).toContainText(
    catalogs["en-CA"]["anl012d.noHoldings"],
  );
  await expect(
    main(page).getByRole("link", { name: "Import a file" }),
  ).toHaveAttribute("href", "/app/import");
  await expect(main(page).locator("a, button")).toHaveCount(1);
  await expect(main(page).locator(".analysis-toolbar")).toHaveCount(0);
  await expect(main(page)).not.toContainText(/CA\$|0\.00|\$0/);
  expect(cryptoReads).toEqual([]);
});

test("AC-ANL-012D-02 Total securities and cash are valued but Crypto is not tracked", async ({
  page,
}) => {
  await mockTotal(page, { document: totalS });
  await page.goto(totalUrl);
  await expect(heading(page)).toContainText("Total value");
  await expect(heading(page)).toContainText("CA$3,500.00");
  for (const [asset, value] of [
    ["Securities", "3,200.00"],
    ["Cash", "300.00"],
    ["Crypto", "Not tracked yet"],
  ]) {
    await expect(row(page, "Value by asset class (CAD)", asset)).toContainText(
      value,
    );
  }
  await expect(
    main(page)
      .locator(".analysis-key-figures")
      .getByText("CA$300.00", { exact: true }),
  ).toBeVisible();
});

test("AC-ANL-012D-03 Total counts Bitcoin once and uses server values in each currency", async ({
  page,
}) => {
  const { totalReads, cryptoReads } = await mockTotal(page);
  await page.goto(totalUrl);
  const currency = main(page).getByRole("combobox", {
    name: "Reporting currency",
  });
  await expect(heading(page)).toContainText("CA$4,750.00");
  for (const [group, label, value, share] of [
    ["account", "Example TFSA", "3,500.00", "73.68%"],
    ["account", "Example Exchange", "1,250.00", "26.32%"],
    ["currency", "CAD", "3,500.00", "73.68%"],
    ["currency", "BTC (crypto)", "1,250.00", "26.32%"],
  ]) {
    const allocation = row(page, `Value by ${group} (CAD)`, label);
    await expect(allocation).toHaveCount(1);
    await expect(allocation).toContainText(value);
    await expect(allocation).toContainText(share);
  }
  for (const [code, value, btc] of [
    ["CAD", "CA$4,750.00", "1,250.00"],
    ["USD", "US$3,800.00", "1,000.00"],
    ["TWD", "NT$121,600.00", "32,000.00"],
  ]) {
    if (code !== "CAD") await currency.selectOption(code);
    await expect(heading(page)).toContainText(value);
    const allocation = row(page, `Value by asset class (${code})`, "Crypto");
    await expect(allocation).toHaveCount(1);
    await expect(allocation).toContainText(btc);
    await expect(allocation).toContainText("26.32%");
    const holdings = table(page, "Holdings");
    await expect(holdings.locator("tbody tr")).toHaveCount(2);
    await expect(
      holdings.getByRole("cell", { name: "BTC", exact: true }),
    ).toHaveCount(1);
    await expect(main(page)).not.toContainText("9,999");
  }
  await expect.poll(() => cryptoReads).toEqual(["CAD", "USD", "TWD"]);
  await page
    .getByRole("navigation")
    .getByRole("link", { name: "Home", exact: true })
    .click();
  await expect(page).toHaveURL(new RegExp(`${homeUrl}$`));
  await expect(
    main(page).getByText("NT$121,600.00", { exact: true }),
  ).toBeVisible();
  expect(totalReads).toEqual(["CAD", "USD", "TWD"]);
});

test("AC-ANL-012D-05 Total labels a known subtotal without a fabricated gain percent", async ({
  page,
}) => {
  await mockTotal(page, { document: totalP });
  await page.goto(totalUrl);
  await expect(heading(page)).toContainText("Known value");
  await expect(heading(page)).not.toContainText("Total value");
  const figure = heading(page).locator(".analysis-headline-value");
  await expect(figure).toContainText("CA$4,750.00");
  await expect(figure.getByText("Partial", { exact: true })).toHaveCount(1);
  await figure.getByText("Partial", { exact: true }).click();
  await expect(
    figure.getByText(catalogs["en-CA"]["anl012b.reasonValueUnavailable"]),
  ).toBeVisible();
  await expect(
    heading(page).locator(".analysis-headline-gain"),
  ).not.toContainText("%");
  const xyz = row(page, "Holdings", "XYZ");
  await expect(xyz.getByRole("cell").nth(5)).toHaveText("—");
  await expect(main(page)).toContainText("Securities: 1 of 2 holdings valued");
  const classRow = row(page, "Value by asset class (CAD)", "Securities");
  await expect(classRow).toContainText("Partial");
});

test("AC-ANL-012D-05 Total shows Not available when no holdings can be valued", async ({
  page,
}) => {
  await mockTotal(page, {
    document: () => {
      const doc = totalP();
      const unavailableValue = {
        ...doc.value,
        status: "unavailable",
        known_subtotal: null,
        counted_count: 0,
      } as const;
      return {
        ...doc,
        value: unavailableValue,
        unrealized_gain: { ...unavailableValue, position_count: 3 },
        lines: doc.lines.map((line) => ({
          ...line,
          native_known: [],
          value: {
            ...unavailableValue,
            position_count: line.value.position_count,
          },
        })),
        rows: doc.rows.map((row) => ({
          ...row,
          value: null,
          value_converted: null,
          value_basis: null,
          value_as_of: null,
          unrealized_gain: null,
          unrealized_gain_converted: null,
          gaps: ["value_unavailable"],
        })),
        gaps: doc.rows.map((row) => ({
          account_id: row.account.id,
          instrument_id: row.instrument.id,
          code: "value_unavailable",
        })),
      };
    },
  });
  await page.goto(totalUrl);
  await expect(heading(page)).toContainText("Known value");
  await expect(heading(page)).not.toContainText("Total value");
  const figure = heading(page).locator(".analysis-headline-value");
  await expect(figure.getByText("—", { exact: true })).toBeVisible();
  await expect(
    figure.getByText("Not available", { exact: true }),
  ).toBeVisible();
  await expect(figure).not.toContainText(/CA\$|0\.00|\$0/);
});

test("AC-ANL-012D-05 Total keeps values through updating and stale states", async ({
  page,
}) => {
  const hold = gate();
  const { cryptoReads } = await mockTotal(page, {
    beforeTotal: async (route, count) => {
      if (count !== 2) return false;
      await hold.promise;
      return unavailable(route);
    },
    beforeCrypto: async (route, count) => count === 2 && unavailable(route),
  });
  await page.goto(totalUrl);
  const exchange = row(page, "Source coverage", "Example Exchange");
  await expect(exchange).toContainText(
    formatSourceTime("2026-09-15", "en-CA", "UTC"),
  );
  try {
    await main(page).getByRole("button", { name: "Refresh" }).click();
    await expect(
      main(page).getByText("Updating…", { exact: true }),
    ).toBeVisible();
    await expect(heading(page)).toContainText("CA$4,750.00");
    await expect(exchange.getByRole("cell").nth(3)).toHaveText("—");
    await expect(main(page).getByRole("alert")).toHaveCount(0);
  } finally {
    hold.resolve();
  }
  await expect(main(page).getByRole("alert")).toHaveText(
    catalogs["en-CA"]["anl012b.refreshFailed"],
  );
  await expect(heading(page)).toContainText("CA$4,750.00");
  await main(page).getByRole("button", { name: "Retry" }).click();
  await expect(main(page).getByRole("alert")).toHaveCount(0);
  await expect(exchange).toContainText(
    formatSourceTime("2026-09-15", "en-CA", "UTC"),
  );
  expect(cryptoReads).toEqual(["CAD", "CAD", "CAD"]);
});

test("AC-ANL-012D-06 Total has keyboard controls, accessible charts and localized headings", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await mockTotal(page);
  await page.goto(totalUrl);
  await expect(heading(page)).toContainText("CA$4,750.00");
  const holdings = table(page, "Holdings");
  await keyboardAndLayout(page, [
    main(page).getByRole("combobox", { name: "Reporting currency" }),
    main(page).getByRole("button", { name: "Refresh", exact: true }),
    main(page).getByRole("searchbox"),
    main(page).getByRole("combobox", { name: "Account", exact: true }),
    main(page).getByRole("combobox", { name: "Asset class" }),
    ...(await holdings.getByRole("button").all()),
  ]);
  for (const [name, values] of [
    ["Value by account (CAD)", ["3,500.00", "1,250.00"]],
    ["Value by asset class (CAD)", ["3,200.00", "300.00", "1,250.00"]],
    ["Value by currency (CAD)", ["3,500.00", "1,250.00"]],
  ] as const) {
    const chart = main(page).getByRole("img", { name, exact: true });
    await expect(chart).toBeVisible();
    await expect(chart.locator("svg")).toBeVisible();
    for (const value of values)
      await expect(
        table(page, name).getByRole("cell", { name: value, exact: true }),
      ).toBeVisible();
  }
  await expect(holdings).toContainText(catalogs["en-CA"]["anl012b.fromSource"]);
  await expect(main(page)).not.toContainText(/[a-z]+_[a-z]+/);
  await page.setViewportSize({ width: 1024, height: 768 });
  const language = page.getByRole("complementary").getByRole("combobox");
  for (const locale of ["zh-TW", "zh-CN"] as const) {
    await language.selectOption(locale);
    const catalog = catalogs[locale];
    await expect(page.locator("html")).toHaveAttribute("lang", locale);
    await expect(main(page).getByRole("heading", { level: 1 })).toHaveText(
      catalog["wlP0011a.total"],
    );
    for (const key of [
      "anl012b.history",
      "anl012b.keyFigures",
      "anl012b.allocation",
      "anl012b.holdings",
      "anl012b.cash",
      "anl012d.coverage",
    ] as const) {
      await expect(
        main(page).getByRole("heading", {
          level: 2,
          name: catalog[key],
          exact: true,
        }),
      ).toBeVisible();
    }
  }
});

test("AC-ANL-012D-06 Total coverage shows labelled snapshots and latest transactions", async ({
  page,
}) => {
  await mockTotal(page);
  await page.goto(totalUrl);
  const date = (token: string) => formatSourceTime(token, "en-CA", "UTC");
  const coverage = table(page, "Source coverage");
  await expect(coverage.locator("tbody tr")).toHaveCount(2);
  await expect(
    coverage.locator("tbody tr").nth(0).getByRole("cell"),
  ).toHaveText([
    "Example Exchange",
    "Crypto",
    `${date("2026-11-30")} · complete`,
    date("2026-09-15"),
    "1 of 1",
  ]);
  await expect(
    coverage.locator("tbody tr").nth(1).getByRole("cell"),
  ).toHaveText([
    "Example TFSA",
    "Securities, Cash",
    `${date("2026-11-28")} · complete`,
    "—",
    "2 of 2",
  ]);
});
