/** Capture only the disposable synthetic browser fixture, never an external instance. */
import { chromium, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { createServer } from "node:net";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { cryptoB, totalB } from "../tests/browser/total-fixtures.ts";

if (
  process.argv
    .slice(2)
    .some(
      (argument) =>
        ![
          "--first-run-only",
          "--overview-only",
          "--imports-only",
          "--v2-shell-only",
          "--v2-home-total-only",
        ].includes(argument),
    )
)
  throw new Error(
    "Only --first-run-only, --overview-only, --imports-only, --v2-shell-only or --v2-home-total-only is supported; external inputs are forbidden",
  );
const firstRunOnly = process.argv.includes("--first-run-only");
const overviewOnly = process.argv.includes("--overview-only");
const importsOnly = process.argv.includes("--imports-only");
const v2ShellOnly = process.argv.includes("--v2-shell-only");
const homeTotalOnly = process.argv.includes("--v2-home-total-only");
const v2Only = v2ShellOnly || homeTotalOnly;
if (
  [firstRunOnly, overviewOnly, importsOnly, v2ShellOnly, homeTotalOnly].filter(
    Boolean,
  ).length > 1
)
  throw new Error("Capture modes are mutually exclusive");
const root = path.resolve(import.meta.dirname, "../..");
const rawPort = process.env.KURAFOLIO_E2E_PORT ?? "8765";
const port = Number(rawPort);
if (/[^0-9]/.test(rawPort) || port < 1 || port > 65535) {
  throw new Error("KURAFOLIO_E2E_PORT must be an integer from 1 to 65535");
}
const origin = new URL(`http://localhost:${port}`).origin;
const output = path.join(root, "assets/readme");
const pause = (delay) => new Promise((resolve) => setTimeout(resolve, delay));
const listener = createServer();
// Refuse to reuse a process that could contain somebody's real portfolio.
await new Promise((resolve, reject) => {
  listener.once("error", reject);
  listener.listen(port, "127.0.0.1", resolve);
});
await new Promise((resolve) => listener.close(resolve));
const server = spawn(
  process.env.KURAFOLIO_TEST_PYTHON ?? "python3",
  [path.join(root, "scripts/web_browser_fixture.py")],
  {
    cwd: root,
    stdio: "ignore",
    env: {
      ...process.env,
      PYTHONDONTWRITEBYTECODE: "1",
      KURAFOLIO_E2E_PORT: new URL(origin).port,
    },
  },
);
let launchError;
server.once("error", (error) => {
  launchError = error;
});
let browser;
try {
  let ready = false;
  for (let attempt = 0; attempt < 120; attempt++) {
    if (launchError) throw launchError;
    if (server.exitCode !== null)
      throw new Error("Synthetic fixture exited before readiness");
    try {
      const response = await fetch(origin + "/healthz");
      if (response.ok) {
        ready = true;
        break;
      }
    } catch {
      /* The isolated fixture is still preparing its invented reports. */
    }
    await pause(1000);
  }
  if (!ready) throw new Error("Synthetic fixture did not become ready");
  browser = await chromium.launch(
    process.env.KURAFOLIO_BROWSER_CHANNEL
      ? { channel: process.env.KURAFOLIO_BROWSER_CHANNEL }
      : {},
  );
  const page = await browser.newPage({
    viewport: { width: 1440, height: 1200 },
    deviceScaleFactor: 1,
    reducedMotion: "reduce",
    colorScheme: "light",
    timezoneId: "America/Toronto",
  });
  const failures = [];
  const external = [];
  const files = [];
  page.on("pageerror", (error) => failures.push(error.message));
  await page.route("**/*", (route) => {
    const url = new URL(route.request().url());
    if (url.protocol === "data:" || url.origin === origin)
      return route.continue();
    external.push(url.origin);
    return route.abort();
  });
  await mkdir(output, { recursive: true });
  async function capture(
    filename,
    signedIn = true,
    scrollTop = true,
    expectedPortfolio = "SYNTHETIC demonstration",
  ) {
    if (new URL(page.url()).origin !== origin)
      throw new Error("Unexpected capture origin");
    if (signedIn) {
      const selected = await page
        .getByRole("combobox", { name: "Portfolio", exact: true })
        .locator("option:checked")
        .textContent();
      if (
        selected !== expectedPortfolio ||
        !["SYNTHETIC demonstration", "Empty synthetic portfolio"].includes(
          expectedPortfolio,
        )
      )
        throw new Error("Unexpected portfolio; refusing to capture");
    }
    // Login and password-change screenshots must contain no entered credentials.
    for (const field of await page.locator('input[type="password"]').all())
      if (await field.inputValue())
        throw new Error("Entered credential present; refusing to capture");
    await page.evaluate(async (top) => {
      await document.fonts.ready;
      if (top) window.scrollTo(0, 0);
      await new Promise((resolve) => requestAnimationFrame(resolve));
    }, scrollTop);
    await page.screenshot({
      path: path.join(output, filename),
      fullPage: [
        "web-overview.png",
        "web-overview-dark.png",
        "web-imports.png",
      ].includes(filename),
      animations: "disabled",
    });
    files.push(filename);
  }
  // The fixture is a SQLite instance. The V2 shell is selected by its startup
  // probe, so a synthetic probe answer selects it. The Stock/Bond capture also
  // mocks the preferences read and invented analysis documents; the other
  // placeholder pages request no finance data.
  // ANL-012B fixture G consists only of invented holdings and prices.
  function investmentsCapture(filled) {
    const number = (amount, currency) => ({ amount, currency });
    const figure = (amount) => ({
      status: amount === null ? "unavailable" : "available",
      known_subtotal: amount,
      complete_total: amount,
      counted_count: amount === null ? 0 : 2,
      position_count: amount === null ? 0 : 2,
      reasons: amount === null ? ["no_positions"] : [],
    });
    const details = [
      [
        "A1",
        "Example TFSA",
        "XEQT",
        "XTSE",
        "CAD",
        "100",
        "3200.00",
        "3200.00",
        "2800.00",
        "2800.00",
        "400.00",
        "400.00",
        "2026-11-28",
      ],
      [
        "A2",
        "Example RRSP",
        "VTI",
        "ARCX",
        "USD",
        "10",
        "2500.00",
        "3125.00",
        "2000.00",
        "2500.00",
        "500.00",
        "625.00",
        "2026-11-27T21:00:00Z",
      ],
      [
        "A1",
        "Example TFSA",
        "USD",
        null,
        "USD",
        "100",
        "100.00",
        "125.00",
        null,
        null,
        null,
        null,
        "2026-11-28",
      ],
      [
        "A2",
        "Example RRSP",
        "CAD",
        null,
        "CAD",
        "150",
        "150.00",
        "150.00",
        null,
        null,
        null,
        null,
        "2026-11-27T21:00:00Z",
      ],
    ];
    const rows = filled
      ? details.map(
          ([
            id,
            label,
            ticker,
            mic,
            currency,
            quantity,
            value,
            converted,
            cost,
            convertedCost,
            gain,
            convertedGain,
            asOf,
          ]) => ({
            asset_class: mic ? "securities" : "cash",
            account: { id, label, category: "synthetic", role: "investment" },
            instrument: {
              id: ticker,
              kind: mic ? "SECURITY" : "CASH",
              currency,
              ticker: mic ? ticker : null,
              mic,
              symbol: ticker,
              network: null,
            },
            quantity,
            btc_equivalent: false,
            value: number(value, currency),
            value_converted: converted,
            value_basis: mic ? "source_reported" : "par",
            value_as_of: asOf,
            cost: cost === null ? null : number(cost, currency),
            cost_converted: convertedCost,
            cost_status: mic ? "known" : "not_applicable",
            book_cost_cad: null,
            unrealized_gain: gain === null ? null : number(gain, currency),
            unrealized_gain_converted: convertedGain,
            codes: mic ? ["source_reported_value"] : [],
            gaps: [],
          }),
        )
      : [];
    const value = figure(filled ? "6325.00" : null);
    return {
      scope: "securities",
      contract_version: 1,
      calculation_id: "synthetic-investments",
      fact_generation: { accepted: "0", mapping: "0" },
      valuation_time: "2026-12-01T15:00:00Z",
      report_currency: "CAD",
      references: {
        btc: { status: "unavailable", as_of: null, price: null, source: null },
        fx: [],
        fx_pivot: "USD",
      },
      value,
      cost: figure(filled ? "5300.00" : null),
      unrealized_gain: figure(filled ? "1025.00" : null),
      rows,
      lines: [
        {
          asset_class: "securities",
          native_known: filled
            ? [number("3200.00", "CAD"), number("2500.00", "USD")]
            : [],
          value,
        },
        {
          asset_class: "cash",
          native_known: filled
            ? [number("150.00", "CAD"), number("100.00", "USD")]
            : [],
          value: figure(filled ? "275.00" : null),
        },
      ],
      observations: rows.slice(0, 2).map((row) => ({
        account_id: row.account.id,
        observed_at: row.value_as_of,
        coverage_status: "complete",
        position_count: 2,
      })),
      assumptions: [],
      gaps: [],
    };
  }

  // ANL-012C fixture C is invented BTC and LBTC purchases with a USD quote.
  function cryptoCapture() {
    const number = (amount, currency) => ({ amount, currency });
    const figure = (status, known, complete, counted, positions, reasons) => ({
      status,
      known_subtotal: known,
      complete_total: complete,
      counted_count: counted,
      position_count: positions,
      reasons,
    });
    const available = (amount) => figure("available", amount, amount, 2, 2, []);
    return {
      scope: "crypto",
      contract_version: 1,
      calculation_id: "synthetic-crypto",
      fact_generation: { accepted: "0", mapping: "0" },
      valuation_time: "2026-12-01T15:00:00.000000Z",
      report_currency: "CAD",
      references: {
        btc: {
          status: "available",
          as_of: "2026-12-01T14:59:00+00:00",
          price: number("100000.00", "USD"),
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
        {
          asset_class: "crypto",
          account: {
            id: "X1",
            label: "Example Exchange",
            category: "synthetic",
            role: "crypto",
          },
          instrument: {
            id: "I-BTC",
            kind: "CRYPTO",
            currency: "USD",
            ticker: null,
            mic: null,
            symbol: "BTC",
            network: "bitcoin",
          },
          quantity: "0.010",
          btc_equivalent: true,
          value: number("1000.00", "USD"),
          value_converted: "1250.00",
          value_as_of: "2026-12-01T14:59:00+00:00",
          value_basis: "quote",
          cost: number("1000.00", "CAD"),
          cost_converted: "1000.00",
          cost_status: "known",
          book_cost_cad: null,
          unrealized_gain: number("250.00", "CAD"),
          unrealized_gain_converted: "250.00",
          codes: [],
          gaps: [],
        },
        {
          asset_class: "crypto",
          account: {
            id: "X2",
            label: "Example Broker",
            category: "synthetic",
            role: "crypto",
          },
          instrument: {
            id: "I-LBTC",
            kind: "CRYPTO",
            currency: "USD",
            ticker: null,
            mic: null,
            symbol: "LBTC",
            network: "liquid",
          },
          quantity: "0.020",
          btc_equivalent: true,
          value: number("2000.00", "USD"),
          value_converted: "2500.00",
          value_as_of: "2026-12-01T14:59:00+00:00",
          value_basis: "quote",
          cost: number("2600.00", "CAD"),
          cost_converted: "2600.00",
          cost_status: "known",
          book_cost_cad: null,
          unrealized_gain: number("-100.00", "CAD"),
          unrealized_gain_converted: "-100.00",
          codes: ["valued_as_btc_equivalent"],
          gaps: [],
        },
      ],
      observations: [],
      lines: [
        {
          asset_class: "crypto",
          native_known: [number("3000.00", "USD")],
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
          {
            economic_group_id: "G1",
            kind: "BUY",
            account_id: "X1",
            instrument_id: "I-BTC",
            quantity: "0.010",
            cost: number("1000.00", "CAD"),
            occurred_at: "2026-09-15",
            has_crypto_fee: false,
          },
          {
            economic_group_id: "G2",
            kind: "BUY",
            account_id: "X2",
            instrument_id: "I-LBTC",
            quantity: "0.020",
            cost: number("2600.00", "CAD"),
            occurred_at: "2026-10-20T16:30:00Z",
            has_crypto_fee: false,
          },
        ],
        excluded: {},
        spending: available("3600.00"),
        purchase_rate: {
          status: "available",
          rate: number("120000.00", "CAD"),
          reasons: [],
        },
      },
    };
  }

  async function captureV2Shell() {
    const v2 = await browser.newPage({
      viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 1,
      reducedMotion: "reduce",
      colorScheme: "light",
      timezoneId: "America/Toronto",
    });
    v2.on("pageerror", (error) => failures.push(error.message));
    await v2.route("**/*", (route) => {
      const url = new URL(route.request().url());
      if (url.protocol === "data:" || url.origin === origin)
        return route.continue();
      external.push(url.origin);
      return route.abort();
    });
    await v2.route(origin + "/api/v2/auth/csrf", (route) =>
      route.fulfill({
        json: { authenticated: true, csrf_token: "0".repeat(64) },
      }),
    );
    await v2.route(origin + "/api/v2/auth/activity", (route) =>
      route.fulfill({ status: 204 }),
    );
    await v2.route(origin + "/api/v2/me", (route) =>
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
    let filled = false;
    let homeTotal = homeTotalOnly;
    await v2.route(origin + "/api/v2/me/preferences", (route) =>
      route.fulfill({
        json: {
          locale: "en-CA",
          time_zone: "UTC",
          reporting_currency: "CAD",
          revision: 0,
        },
      }),
    );
    await v2.route(origin + "/api/v2/analysis/securities?*", (route) =>
      route.fulfill({ json: investmentsCapture(filled) }),
    );
    await v2.route(origin + "/api/v2/analysis/crypto?*", (route) =>
      route.fulfill({ json: homeTotal ? cryptoB() : cryptoCapture() }),
    );
    await v2.route(origin + "/api/v2/analysis/total?*", (route) =>
      route.fulfill({ json: totalB() }),
    );
    async function shot(filename, fullPage = false) {
      if (new URL(v2.url()).origin !== origin)
        throw new Error("Unexpected capture origin");
      await v2.evaluate(async () => {
        await document.fonts.ready;
        window.scrollTo(0, 0);
        await new Promise((resolve) => requestAnimationFrame(resolve));
      });
      await v2.screenshot({
        path: path.join(output, filename),
        animations: "disabled",
        fullPage,
      });
      files.push(filename);
    }
    if (!homeTotalOnly) {
      await v2.goto(origin + "/app/investments");
      await v2
        .getByRole("heading", { level: 1, name: "Stock/Bond", exact: true })
        .waitFor();
      await v2
        .getByRole("link", { name: "Enable a source", exact: true })
        .waitFor();
      await shot("web-v2-shell.png");
      filled = true;
      await v2.reload();
      await v2.getByText("CA$6,325.00", { exact: true }).waitFor();
      await v2
        .getByRole("table", { name: "Cash by account", exact: true })
        .waitFor();
      await v2
        .locator('[role="img"][aria-label^="Value by"] svg')
        .last()
        .waitFor();
      await shot("web-v2-investments.png", true);
      await v2.goto(origin + "/app/crypto");
      await v2
        .getByRole("heading", { level: 1, name: "Crypto", exact: true })
        .waitFor();
      await v2.getByText("CA$3,750.00", { exact: true }).waitFor();
      await v2
        .getByRole("table", { name: "Purchases by month", exact: true })
        .waitFor();
      await shot("web-v2-crypto.png", true);
    }
    homeTotal = true;
    await v2.goto(origin + "/app");
    await v2.getByText("CA$4,750.00", { exact: true }).waitFor();
    await shot("web-v2-home.png", true);
    await v2.goto(origin + "/app/total");
    await v2
      .getByRole("table", { name: "Source coverage", exact: true })
      .waitFor();
    await v2.getByRole("cell", { name: "Sep 15, 2026", exact: true }).waitFor();
    await v2
      .locator('[role="img"][aria-label^="Value by"] svg')
      .last()
      .waitFor();
    await shot("web-v2-total.png", true);
    await v2.setViewportSize({ width: 375, height: 812 });
    await v2.emulateMedia({ colorScheme: "dark" });
    await v2.goto(origin + "/app");
    await v2.getByRole("heading", { level: 1, name: "Home" }).waitFor();
    await v2.getByText("CA$4,750.00", { exact: true }).waitFor();
    await v2.getByRole("button", { name: "Menu", exact: true }).click();
    await v2.getByRole("dialog", { name: "Menu" }).waitFor();
    await expect(v2).toHaveURL(origin + "/app");
    await shot("web-v2-shell-phone.png");
    await v2.close();
  }
  if (v2Only) await captureV2Shell();
  else {
    await page.goto(origin);
    await page.getByRole("heading", { name: "Sign in", exact: true }).waitFor();
    await page.getByLabel("Username", { exact: true }).fill("example-owner");
    await page
      .getByLabel("Password", { exact: true })
      .fill("example-browser-only-password");
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await page
      .getByRole("heading", { name: "CA$1,930.00", exact: true })
      .waitFor();
    await page
      .getByRole("combobox", { name: "Appearance", exact: true })
      .selectOption("light");
    await page
      .getByRole("img", {
        name: "Value over recorded observations",
        exact: true,
      })
      .waitFor();
    if (!firstRunOnly) {
      if (!importsOnly) {
        await expect(page.locator(".evidence-status")).toBeVisible();
        await expect(page.locator(".processing-status")).toHaveCount(0);
        await capture("web-overview.png");
        await page
          .getByRole("combobox", { name: "Appearance", exact: true })
          .selectOption("dark");
        await expect(page.locator("html")).toHaveAttribute(
          "data-theme",
          "dark",
        );
        await capture("web-overview-dark.png");
        await page
          .getByRole("combobox", { name: "Appearance", exact: true })
          .selectOption("light");
      }
      const pages = importsOnly
        ? [["Import & jobs", "web-imports.png"]]
        : overviewOnly
          ? []
          : [
              ["Holdings", "web-holdings.png"],
              ["Exposure", "web-exposure.png"],
              ["History", "web-history.png"],
              ["Bitcoin & flows", "web-bitcoin.png"],
              ["Import & jobs", "web-imports.png"],
              ["Financial records", "web-records.png"],
              ["Analysis reports", "web-reports.png"],
              ["Settings", "web-settings.png"],
            ];
      for (const [title, filename] of pages) {
        await page.getByRole("link", { name: title, exact: true }).click();
        await page.getByRole("heading", { name: title, level: 1 }).waitFor();
        if (title === "Holdings") {
          await page.getByRole("table").first().waitFor();
          await page.getByText("VEQT", { exact: true }).first().waitFor();
        } else if (title === "Exposure") {
          await page
            .getByRole("cell", {
              name: "Synthetic Alpha Corporation",
              exact: true,
            })
            .waitFor();
          await page
            .getByRole("img", { name: "Sector · CAD", exact: true })
            .waitFor();
        } else if (title === "History") {
          await page
            .getByRole("img", {
              name: "Value over recorded observations",
              exact: true,
            })
            .waitFor();
        } else if (title === "Bitcoin & flows") {
          await page.getByRole("table").first().waitFor();
        } else if (title === "Import & jobs") {
          await page
            .locator('input[name="csv"]')
            .setInputFiles([
              path.join(root, "examples/data/wealthsimple-holdings.csv"),
              path.join(root, "examples/data/bull-orders.csv"),
            ]);
          await expect(
            page.locator(".import-stages [aria-current='step']"),
          ).toContainText("Prepare inputs");
          await page
            .getByRole("button", { name: "Upload & preview", exact: true })
            .waitFor();
        } else if (title === "Financial records") {
          await page
            .getByLabel("BTC equivalent quantity", { exact: true })
            .fill("0.00950000");
          await page
            .getByLabel("Balance observed at (with UTC offset)", {
              exact: true,
            })
            .fill("2024-02-02T12:00:00-05:00");
          await page
            .getByLabel("Evidence source", { exact: true })
            .fill("Synthetic wallet declaration");
        } else if (title === "Analysis reports") {
          await page
            .getByRole("article", { name: "Read the report" })
            .waitFor();
          await expect(
            page
              .getByRole("navigation", { name: "Contents", exact: true })
              .getByRole("link")
              .first(),
          ).toBeVisible();
        } else if (title === "Settings") {
          await page.locator('select[name="locale"]').waitFor();
        }
        await capture(filename);
        if (title === "Analysis reports") {
          await page
            .getByRole("article", { name: "Read the report" })
            .evaluate((element) => element.scrollIntoView({ block: "start" }));
          await capture("web-report-reader.png", true, false);
        }
      }
    }
    if (!overviewOnly && !importsOnly) {
      await page
        .getByRole("combobox", { name: "Appearance", exact: true })
        .selectOption("light");
      await page
        .getByRole("combobox", { name: "Portfolio", exact: true })
        .selectOption({ label: "Empty synthetic portfolio" });
      await page
        .getByRole("heading", {
          name: "Start with your first observation",
          exact: true,
        })
        .waitFor();
      await capture(
        "web-getting-started.png",
        true,
        true,
        "Empty synthetic portfolio",
      );
      await page.getByRole("button", { name: "Sign out", exact: true }).click();
      await page
        .getByRole("heading", { name: "Sign in", exact: true })
        .waitFor();
      if (!firstRunOnly) await capture("web-login.png", false);
    }
    if (!firstRunOnly && !overviewOnly && !importsOnly) await captureV2Shell();
  }
  if (failures.length || external.length)
    throw new Error(
      "Browser errors or external requests occurred during capture",
    );
  const evidence = {
    fixture: "scripts/web_browser_fixture.py",
    source: v2Only
      ? "Synthetic V2 route mocks in capture-readme.mjs"
      : "examples/demo.py, examples/data and synthetic V2 route mocks",
    portfolios: v2Only
      ? []
      : firstRunOnly
        ? ["Empty synthetic portfolio"]
        : overviewOnly || importsOnly
          ? ["SYNTHETIC demonstration"]
          : ["SYNTHETIC demonstration", "Empty synthetic portfolio"],
    valuation: firstRunOnly || v2Only ? null : "2024-02-01T10:00:00-05:00",
    synthetic: true,
    browser: browser.version(),
    viewport: v2Only ? null : { width: 1440, height: 1200 },
    v2_viewports: files.includes("web-v2-home.png")
      ? [
          { width: 1440, height: 900 },
          { width: 375, height: 812 },
        ]
      : [],
    files,
    input_examples: v2Only
      ? "V2 shell and example holdings from synthetic route responses"
      : firstRunOnly
        ? "Empty portfolio guidance only; no uploads or declarations"
        : importsOnly
          ? "Public example CSVs selected locally; no upload, preview or confirmation"
          : overviewOnly
            ? "Read-only synthetic overview; no uploads or declarations"
            : "Public example CSVs and an unsaved invented wallet declaration; no import or record confirmation",
    external_requests: external.length,
    browser_errors: failures.length,
  };
  const review = path.join(root, "work/readme-capture");
  await mkdir(review, { recursive: true });
  await writeFile(
    path.join(
      review,
      homeTotalOnly
        ? "v2-home-total-provenance.json"
        : v2ShellOnly
          ? "v2-shell-provenance.json"
          : firstRunOnly
            ? "first-run-provenance.json"
            : importsOnly
              ? "imports-provenance.json"
              : overviewOnly
                ? "overview-provenance.json"
                : "provenance.json",
    ),
    JSON.stringify(evidence, null, 2) + "\n",
  );
  console.log(JSON.stringify(evidence));
} finally {
  await browser?.close();
  if (server.pid && server.exitCode === null && server.signalCode === null) {
    server.kill("SIGTERM");
    for (
      let attempt = 0;
      attempt < 100 && server.exitCode === null && server.signalCode === null;
      attempt++
    )
      await pause(100);
    if (server.exitCode === null && server.signalCode === null)
      server.kill("SIGKILL");
  }
}
