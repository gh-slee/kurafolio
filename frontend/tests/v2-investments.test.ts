import { describe, expect, it, vi } from "vitest";
import {
  formatSourceTime,
  nativeAmount,
  newestSourceTime,
  share,
} from "../src/v2/analysis-format";
import { toolbarState } from "../src/v2/analysis-toolbar-model";
import { marketStatusKey, marketToolbarTimes } from "../src/v2/market";
import { V2Error } from "../src/v2/api";
import {
  allocation,
  headline,
  historyAxis,
  keyFigures,
  reasonMessage,
  type Reason,
  type SecuritiesAnalysis,
} from "../src/v2/investments-model";
import { analysisCurrency, saveReportingCurrency } from "../src/v2/preferences";
import { catalogs } from "../src/lib/i18n";

const preferences = {
  locale: "en-CA",
  time_zone: "UTC",
  reporting_currency: "CAD",
  revision: 0,
} as const;
const valuationTime = "2026-12-01T15:00:00Z";
const sourceTimes = ["2026-11-28", "2026-11-27T21:00:00Z"];
const figure = (
  amount: string,
  count: number,
): SecuritiesAnalysis["value"] => ({
  status: "available",
  known_subtotal: amount,
  complete_total: amount,
  counted_count: count,
  position_count: count,
  reasons: [],
});
function row(
  accountId: string,
  ticker: string,
  currency: string,
  native: string,
  converted: string,
  assetClass: "securities" | "cash",
): SecuritiesAnalysis["rows"][number] {
  return {
    account: {
      id: accountId,
      label: accountId === "A1" ? "Example TFSA" : "Example RRSP",
      category: "synthetic",
      role: "investment",
    },
    instrument: {
      id: ticker,
      ticker,
      symbol: ticker,
      currency,
      kind: assetClass === "cash" ? "CASH" : "SECURITY",
      mic: null,
      network: null,
    },
    asset_class: assetClass,
    quantity: null,
    btc_equivalent: false,
    value: { amount: native, currency },
    value_converted: converted,
    value_basis: assetClass === "cash" ? "par" : "source_reported",
    value_as_of: sourceTimes[0],
    cost: null,
    cost_converted: null,
    cost_status: assetClass === "cash" ? "not_applicable" : "known",
    book_cost_cad: null,
    unrealized_gain: null,
    unrealized_gain_converted: null,
    codes: [],
    gaps: [],
  };
}
const good: SecuritiesAnalysis = {
  scope: "securities",
  contract_version: 1,
  report_currency: "CAD",
  calculation_id: "synthetic",
  fact_generation: { accepted: "0", mapping: "0" },
  valuation_time: valuationTime,
  assumptions: [],
  gaps: [],
  references: {
    btc: { status: "unavailable", as_of: null, price: null, source: null },
    fx: [],
    fx_pivot: "USD",
  },
  lines: [],
  rows: [
    row("A1", "XEQT", "CAD", "3200.00", "3200.00", "securities"),
    row("A2", "VTI", "USD", "2500.00", "3125.00", "securities"),
    row("A1", "USD", "USD", "100.00", "125.00", "cash"),
    row("A2", "CAD", "CAD", "150.00", "150.00", "cash"),
  ],
  observations: sourceTimes.map((observed_at, index) => ({
    account_id: `A${index + 1}`,
    observed_at,
    coverage_status: "complete",
    position_count: 2,
  })),
  value: figure("6325.00", 2),
  cost: figure("5300.00", 2),
  unrealized_gain: figure("1025.00", 2),
};

describe("toolbar", () => {
  const input = {
    hasData: true,
    fetching: false,
    failed: false,
    valuationTime,
    sourceTimes,
  };
  it("toolbar: no data shows loading without times", () => {
    expect(toolbarState({ ...input, hasData: false })).toEqual({
      kind: "loading",
    });
  });
  it.each([
    ["ready", false, false],
    ["updating", true, false],
    ["stale", false, true],
  ])("toolbar: %s keeps the previous check time", (kind, fetching, failed) => {
    expect(toolbarState({ ...input, fetching, failed })).toEqual({
      kind,
      asOf: "2026-11-28",
      lastChecked: valuationTime,
    });
  });
  it("toolbar: market status times override analysis times when present", () => {
    expect(
      toolbarState({
        ...input,
        marketAsOf: "2026-12-02T15:00:00Z",
        marketChecked: "2026-12-02T15:05:00Z",
      }),
    ).toEqual({
      kind: "ready",
      asOf: "2026-12-02T15:00:00Z",
      lastChecked: "2026-12-02T15:05:00Z",
    });
    expect(
      toolbarState({ ...input, marketAsOf: null, marketChecked: null }),
    ).toEqual({
      kind: "ready",
      asOf: "2026-11-28",
      lastChecked: valuationTime,
    });
  });
  it("market status query key is scoped by user", () => {
    expect(marketStatusKey("synthetic-user")).toEqual([
      "v2",
      "synthetic-user",
      "market",
      "status",
    ]);
  });
});

describe("market toolbar times", () => {
  const input = {
    hasData: true,
    fetching: false,
    failed: false,
    valuationTime,
    sourceTimes,
  };
  const listing = (
    kind: "security" | "crypto",
    as_of: string | null,
    checked_at: string | null,
  ) => ({
    key: kind === "crypto" ? "CRYPTO:BTC-USD" : "XTSE:VEQT",
    kind,
    mic: kind === "crypto" ? null : "XTSE",
    symbol: kind === "crypto" ? "BTC" : "VEQT",
    status: "fresh" as const,
    price: { amount: "10", currency: "CAD" },
    as_of,
    checked_at,
    reason: null,
    needs_newer_import: false,
  });

  it("excludes newer Bitcoin times from the Stock/Bond toolbar", () => {
    const status = {
      listings: [
        listing(
          "security",
          "2026-12-02T15:00:00.000000Z",
          "2026-12-02T15:05:00.000000Z",
        ),
        listing(
          "crypto",
          "2026-12-02T16:00:00.000000Z",
          "2026-12-02T16:05:00.000000Z",
        ),
      ],
    };
    expect(marketToolbarTimes(status)).toEqual({
      asOf: "2026-12-02T15:00:00.000000Z",
      checkedAt: "2026-12-02T15:05:00.000000Z",
    });
    expect(
      toolbarState({
        ...input,
        marketAsOf: marketToolbarTimes(status).asOf,
        marketChecked: marketToolbarTimes(status).checkedAt,
      }),
    ).toEqual({
      kind: "ready",
      asOf: "2026-12-02T15:00:00.000000Z",
      lastChecked: "2026-12-02T15:05:00.000000Z",
    });
  });

  it("falls back to analysis times when only Bitcoin is listed", () => {
    const status = {
      listings: [
        listing(
          "crypto",
          "2026-12-02T16:00:00.000000Z",
          "2026-12-02T16:05:00.000000Z",
        ),
      ],
    };
    const times = marketToolbarTimes(status);
    expect(times).toEqual({ asOf: null, checkedAt: null });
    expect(
      toolbarState({
        ...input,
        marketAsOf: times.asOf,
        marketChecked: times.checkedAt,
      }),
    ).toEqual({
      kind: "ready",
      asOf: "2026-11-28",
      lastChecked: valuationTime,
    });
  });
});

it("AC-ANL-012B-01 allocates converted values and cash without mixing native currencies", () => {
  const pairs = (key: "account" | "class" | "currency") =>
    allocation(good, key).groups.map(({ amount, share }) => [amount, share]);
  expect(pairs("account")).toEqual([
    ["3325", "50.38"],
    ["3275", "49.62"],
  ]);
  expect(pairs("class")).toEqual([
    ["6325", "95.83"],
    ["275", "4.17"],
  ]);
  expect(pairs("currency")).toEqual([
    ["3350", "50.76"],
    ["3250", "49.24"],
  ]);
});

it("AC-ANL-012B-01 counts shared row/observation IDs once and includes an observation-only account", () => {
  expect(keyFigures(good).accounts).toBe(2);
  expect(
    keyFigures({
      ...good,
      observations: [
        ...good.observations,
        { ...good.observations[0], account_id: "A3", position_count: 0 },
      ],
    }).accounts,
  ).toBe(3);
});

it("AC-ANL-012B-03 selects a supported preference and distinguishes unsupported and failed reads", () => {
  expect(
    analysisCurrency({ ...preferences, reporting_currency: "USD" }, false),
  ).toEqual({ currency: "USD", note: null });
  expect(
    analysisCurrency({ ...preferences, reporting_currency: "EUR" }, false),
  ).toEqual({ currency: "CAD", note: "unsupported" });
  expect(analysisCurrency(undefined, true)).toEqual({
    currency: "CAD",
    note: "unavailable",
  });
});

it.each(["retry", "already saved", "second conflict"])(
  "AC-ANL-012B-03 handles a preference revision conflict: %s",
  async (mode) => {
    const conflict = new V2Error(409, "revision_conflict");
    const latest = {
      ...preferences,
      locale: "zh-TW" as const,
      time_zone: "Asia/Taipei",
      revision: 1,
    };
    const saved = { ...latest, reporting_currency: "USD", revision: 2 };
    const read = vi.fn(async () => (mode === "already saved" ? saved : latest));
    const put = vi.fn().mockRejectedValueOnce(conflict);
    if (mode === "second conflict") put.mockRejectedValueOnce(conflict);
    else put.mockResolvedValueOnce(saved);
    const result = saveReportingCurrency(preferences, "USD", { read, put });
    if (mode === "second conflict") await expect(result).rejects.toBe(conflict);
    else await expect(result).resolves.toEqual(saved);
    expect(read).toHaveBeenCalledTimes(1);
    expect(put).toHaveBeenNthCalledWith(1, {
      locale: "en-CA",
      time_zone: "UTC",
      reporting_currency: "USD",
      expected_revision: 0,
    });
    if (mode === "already saved") expect(put).toHaveBeenCalledTimes(1);
    else {
      expect(put).toHaveBeenCalledTimes(2);
      expect(put).toHaveBeenNthCalledWith(2, {
        locale: "zh-TW",
        time_zone: "Asia/Taipei",
        reporting_currency: "USD",
        expected_revision: 1,
      });
    }
  },
);

it("AC-ANL-012B-04 retains a known subtotal and leaves a partial gain percentage unknown", () => {
  const partial = (amount: string): SecuritiesAnalysis["value"] => ({
    ...figure(amount, 2),
    status: "partial",
    complete_total: null,
    position_count: 3,
    reasons: ["value_unavailable"],
  });
  const xyz = {
    ...row("A2", "XYZ", "USD", "0", "0", "securities"),
    quantity: "5",
    value: null,
    value_converted: null,
    value_basis: null,
    value_as_of: null,
    cost: { amount: "300.00", currency: "USD" },
    cost_converted: "375.00",
    gaps: ["value_unavailable"] as const,
  };
  const doc: SecuritiesAnalysis = {
    ...good,
    rows: [...good.rows, { ...xyz, gaps: [...xyz.gaps] }],
    value: partial("6325.00"),
    cost: figure("5675.00", 3),
    unrealized_gain: partial("1025.00"),
  };
  expect(headline(doc)).toEqual({
    value: { amount: "6325.00", partial: true, reasons: ["value_unavailable"] },
    gain: { amount: "1025.00", partial: true, reasons: ["value_unavailable"] },
    gainPercent: null,
  });
  expect(allocation(doc, "currency").unvalued).toBe(1);
});

it("AC-ANL-012B-07 gives history one ordered label per date", () => {
  const axis = (...dates: string[]) =>
    historyAxis(
      dates.map((date) => ({ date })),
      "en-CA",
    );
  expect(axis("2026-11-01")).toEqual(["Nov 1, 2026"]);
  expect(axis("2026-11-02", "2026-11-01")).toEqual([
    "Nov 1, 2026",
    "Nov 2, 2026",
  ]);
  expect(
    axis("2026-11-04", "2026-11-02", "2026-11-04", "2026-11-01", "2026-11-03"),
  ).toEqual(["Nov 1, 2026", "Nov 2, 2026", "Nov 3, 2026", "Nov 4, 2026"]);
});

it("AC-ANL-012B-08 translates every contract reason in all three catalogs", () => {
  const codes = {
    acquisitions_assumed_held: true,
    crypto_fees_not_deducted: true,
    missing_from_newer_snapshot_is_sold: true,
    sales_counted: true,
    source_reported_value: true,
    valued_as_btc_equivalent: true,
    corporate_action_unresolved: true,
    cost_allocation_unresolved: true,
    cost_currency_mixed: true,
    cost_unavailable: true,
    fx_unavailable: true,
    no_eligible_acquisitions: true,
    no_positions: true,
    quote_currency_mismatch: true,
    quote_unavailable: true,
    sale_shape_unsupported: true,
    sales_exceed_purchases: true,
    unsupported_position: true,
    valuation_not_implemented: true,
    value_cost_currency_differs: true,
    value_unavailable: true,
  } satisfies Record<Reason, true>;
  for (const code of Object.keys(codes) as Reason[]) {
    for (const catalog of Object.values(catalogs)) {
      expect(catalog[reasonMessage(code)]).toBeTruthy();
      expect(catalog[reasonMessage(code)]).not.toContain("_");
    }
  }
});

it("format keeps calendar dates, native currency and decimal shares", () => {
  expect(formatSourceTime("2026-11-01", "en-CA", "America/Toronto")).toBe(
    "Nov 1, 2026",
  );
  expect(
    formatSourceTime("2026-11-01T01:00:00Z", "en-CA", "America/Toronto"),
  ).toMatch(/Oct 31.*EDT/);
  expect(formatSourceTime("legacy date", "en-CA", "UTC")).toBe("legacy date");
  expect(
    newestSourceTime([
      "2026-11-01",
      "2026-11-01T01:00:00+01:00:30",
      "legacy date",
    ]),
  ).toBe("2026-11-01");
  expect(nativeAmount({ amount: "-1234.5", currency: "EUR" }, "en-CA")).toBe(
    "−1,234.50 EUR",
  );
  expect(share("1", "3")).toBe("33.33");
});

it("format does not turn legacy text with an invalid instant into a timestamp", () => {
  const legacy = [
    "2026-11-01T01:00:00Z:30",
    "2026-11-01T24:00:00Z",
    "2026-11-01T01:00:00+01:00:60",
  ];
  for (const token of legacy) {
    expect(formatSourceTime(token, "en-CA", "America/Toronto")).toBe(token);
  }
  expect(newestSourceTime(["2026-11-01", ...legacy])).toBe("2026-11-01");
});
