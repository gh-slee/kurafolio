import { describe, expect, it } from "vitest";
import { btcQuantity } from "../src/v2/analysis-format";
import {
  breakdownBy,
  cryptoFigures,
  cryptoHoldings,
  cryptoPageState,
  cumulativeQuantity,
  dayKey,
  excludedCounts,
  filterCryptoHoldings,
  monthKey,
  monthlyAcquisitions,
  type CryptoAnalysis,
} from "../src/v2/crypto-model";
import { AnalysisDecimal } from "../src/v2/analysis-format";
import { catalogs } from "../src/lib/i18n";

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
const money = (amount: string, currency: string) => ({ amount, currency });
const available = (amount: string, count = 2): Figure => ({
  status: "available",
  known_subtotal: amount,
  complete_total: amount,
  counted_count: count,
  position_count: count,
  reasons: [],
});
const partial = (amount: string, count = 1, total = 2): Figure => ({
  status: "partial",
  known_subtotal: amount,
  complete_total: null,
  counted_count: count,
  position_count: total,
  reasons: ["cost_unavailable"],
});
const unusable = (
  reason: Figure["reasons"][number] = "no_positions",
): Figure => ({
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
  btc: boolean,
  quantity: string,
  converted: string,
  costConverted: string,
  gainConverted: string,
  codes: Row["codes"] = [],
  gaps: Row["gaps"] = [],
): Row {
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
    btc_equivalent: btc,
    value: money(instrumentId === "I-BTC" ? "1000.00" : "2000.00", "USD"),
    value_converted: converted,
    value_as_of: "2026-12-01T14:59:00+00:00",
    value_basis: "quote",
    cost: money(instrumentId === "I-BTC" ? "1000.00" : "2600.00", "CAD"),
    cost_converted: costConverted,
    cost_status: "known",
    book_cost_cad: null,
    unrealized_gain: money(
      instrumentId === "I-BTC" ? "250.00" : "-100.00",
      "CAD",
    ),
    unrealized_gain_converted: gainConverted,
    codes,
    gaps,
  };
}
function base(): CryptoAnalysis {
  const rows = [
    row(
      x1,
      "I-BTC",
      "BTC",
      "bitcoin",
      true,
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
      true,
      "0.020",
      "2500.00",
      "2600.00",
      "-100.00",
      ["valued_as_btc_equivalent"],
    ),
  ];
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
    rows,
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
      excluded: {
        pending: 0,
        cancelled: 0,
        unsupported: 0,
        void: 0,
        mirror: 0,
        not_acquisition: 0,
        non_crypto_purchase: 0,
        balance_observation: 0,
      },
      spending: available("3600.00"),
      purchase_rate: {
        status: "available",
        rate: money("120000.00", "CAD"),
        reasons: [],
      },
    },
  };
}
function empty(): CryptoAnalysis {
  const figure = unusable("no_eligible_acquisitions");
  return {
    ...base(),
    calculation_id: "synthetic-crypto-empty",
    rows: [],
    observations: [],
    assumptions: [],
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
      excluded: {
        pending: 0,
        cancelled: 0,
        unsupported: 0,
        void: 0,
        mirror: 0,
        not_acquisition: 0,
        non_crypto_purchase: 0,
        balance_observation: 0,
      },
      spending: figure,
      purchase_rate: {
        status: "unavailable",
        rate: null,
        reasons: ["no_eligible_acquisitions"],
      },
    },
  };
}
const eq = (actual: string | null, expected: string) =>
  expect(actual != null && new AnalysisDecimal(actual).eq(expected)).toBe(true);

describe("crypto page model", () => {
  it("AC-ANL-012C-01 formats BTC quantities with eight decimals", () => {
    expect(btcQuantity("0.030")).toBe("0.03000000");
    expect(btcQuantity("1")).toBe("1.00000000");
    expect(btcQuantity("-0.005")).toBe("−0.00500000");
    expect(btcQuantity(null)).toBe("—");
  });

  it("AC-ANL-012C-01 reads the headline, purchased quantity and rate", () => {
    const figures = cryptoFigures(base());
    eq(figures.purchased, "0.030");
    expect(figures.net).toBeNull();
    eq(figures.value.amount, "3750.00");
    eq(figures.spending.amount, "3600.00");
    expect(figures.spending.counted).toBe(2);
    expect(figures.spending.total).toBe(2);
    eq(figures.rate?.amount ?? null, "120000.00");
    expect(figures.rate?.currency).toBe("CAD");
    expect(figures.gainPercent).toBe("4.17");
    expect(figures.lastPurchase).toBe("2026-10-20T16:30:00Z");
    expect(figures.quote.price?.amount).toBe("100000.00");
  });

  it("AC-ANL-012C-01 groups monthly purchases in UTC", () => {
    const rows = monthlyAcquisitions(base(), "UTC");
    expect(rows.map((item) => item.month)).toEqual(["2026-09", "2026-10"]);
    const [september, october] = rows;
    eq(september.bought, "0.010");
    expect(september.spend).toEqual([money("1000", "CAD")]);
    expect(september.purchases).toBe(1);
    expect(september.costKnown).toBe(1);
    eq(september.rate?.amount ?? null, "100000.00");
    eq(october.bought, "0.020");
    expect(october.spend).toEqual([money("2600", "CAD")]);
    expect(october.purchases).toBe(1);
    eq(october.rate?.amount ?? null, "130000.00");
  });

  it("AC-ANL-012C-01 uses the reporting zone at a month boundary", () => {
    expect(monthKey("2026-10-01T02:00:00Z", "America/Toronto")).toBe("2026-09");
    expect(monthKey("2026-10-01T02:00:00Z", "UTC")).toBe("2026-10");
    expect(monthKey("2026-10-01T02:00:00Z", "Not/AZone")).toBe("2026-10");
    expect(dayKey("2026-09-15", "America/Toronto")).toBe("2026-09-15");
  });

  it("AC-ANL-012C-01 keeps mixed cost currencies apart", () => {
    const doc = base();
    doc.crypto.activities = [
      activity(
        "G1",
        "BUY",
        "X1",
        "I-BTC",
        "0.010",
        money("100.00", "CAD"),
        "2026-10-02",
      ),
      activity(
        "G2",
        "BUY",
        "X2",
        "I-LBTC",
        "0.020",
        money("50.00", "USD"),
        "2026-10-03",
      ),
    ];
    const [october] = monthlyAcquisitions(doc, "UTC");
    expect(october.spend).toEqual([money("100", "CAD"), money("50", "USD")]);
    expect(october.rate).toBeNull();
    expect(october.rateReasons).toEqual(["cost_currency_mixed"]);
  });

  it("AC-ANL-012C-01 counts a split purchase once and marks its allocation", () => {
    const doc = base();
    doc.crypto.activities = [
      activity(
        "G1",
        "BUY",
        "X1",
        "I-BTC",
        "0.010",
        money("500.00", "CAD"),
        "2026-10-02",
      ),
      activity(
        "G1",
        "BUY",
        "X2",
        "I-LBTC",
        "0.020",
        money("500.00", "CAD"),
        "2026-10-02",
      ),
    ];
    const [october] = monthlyAcquisitions(doc, "UTC");
    expect(october.spend).toEqual([money("500", "CAD")]);
    expect(october.purchases).toBe(1);
    expect(october.rate).toBeNull();
    expect(october.rateReasons).toEqual(["cost_allocation_unresolved"]);
  });

  it("AC-ANL-012C-01 ignores a non-BTC activity", () => {
    const doc = base();
    doc.rows.push({
      ...row(
        x1,
        "I-ETH",
        "ETH",
        "ethereum",
        false,
        "1.0",
        "500.00",
        "400.00",
        "100.00",
      ),
    });
    doc.crypto.activities.push(
      activity(
        "G3",
        "BUY",
        "X1",
        "I-ETH",
        "1.0",
        money("400.00", "CAD"),
        "2026-10-25",
      ),
    );
    expect(monthlyAcquisitions(doc, "UTC")).toHaveLength(2);
    expect(cumulativeQuantity(doc, "UTC").points).toHaveLength(2);
  });

  it("AC-ANL-012C-01 reads the net quantity only after a counted sale", () => {
    const doc = base();
    doc.crypto.sales_counted = true;
    doc.crypto.sales_counted_count = 1;
    doc.crypto.btc_equivalent_quantity = "0.025";
    doc.value = available("3125.00");
    const figures = cryptoFigures(doc);
    eq(figures.purchased, "0.030");
    eq(figures.net, "0.025");
    eq(figures.value.amount, "3125.00");
    const withoutNet = {
      ...doc,
      crypto: { ...doc.crypto, btc_equivalent_quantity: null },
    };
    eq(cryptoFigures(withoutNet).purchased, "0.030");
    expect(cryptoFigures(withoutNet).net).toBeNull();
    const withoutPurchased = {
      ...doc,
      crypto: { ...doc.crypto, btc_equivalent_purchased_quantity: null },
    };
    expect(cryptoFigures(withoutPurchased).purchased).toBeNull();
  });

  it("AC-ANL-012C-01 plots purchases only and leaves sales out", () => {
    const basePoints = cumulativeQuantity(base(), "UTC").points;
    expect(basePoints).toEqual([
      { day: "2026-09-15", total: "0.01" },
      { day: "2026-10-20", total: "0.03" },
    ]);
    const doc = base();
    doc.crypto.sales_counted = true;
    doc.crypto.activities.push(
      activity("G3", "SELL", "X1", "I-BTC", "-0.005", null, "2026-11-01"),
    );
    expect(
      cumulativeQuantity(doc, "UTC").points.map((point) => point.day),
    ).toEqual(["2026-09-15", "2026-10-20"]);
    const undated = base();
    undated.crypto.activities.push(
      activity(
        "G4",
        "BUY",
        "X1",
        "I-BTC",
        "0.001",
        money("100.00", "CAD"),
        "legacy",
      ),
      activity("G5", "SELL", "X1", "I-BTC", "-0.001", null, "legacy"),
    );
    expect(cumulativeQuantity(undated, "UTC").undated).toBe(1);
  });

  it("AC-ANL-012C-01 sums cumulative purchases in local day order", () => {
    const doc = base();
    doc.crypto.activities = [
      activity(
        "G1",
        "BUY",
        "X1",
        "I-BTC",
        "0.020",
        money("2000.00", "CAD"),
        "2026-10-20",
      ),
      activity(
        "G2",
        "BUY",
        "X1",
        "I-BTC",
        "0.010",
        money("1000.00", "CAD"),
        "2026-10-19T23:00:00-04:00",
      ),
    ];
    doc.crypto.btc_equivalent_purchased_quantity = "0.030";
    const points = cumulativeQuantity(doc, "America/Toronto").points;
    expect(points).toEqual([
      { day: "2026-10-19", total: "0.01" },
      { day: "2026-10-20", total: "0.03" },
    ]);
    eq(points.at(-1)?.total ?? null, "0.030");
  });

  it("AC-ANL-012C-01 keeps a sale-only month in the monthly table", () => {
    const doc = base();
    doc.crypto.sales_counted = true;
    doc.crypto.sales_counted_count = 1;
    doc.crypto.activities.push(
      activity("G3", "SELL", "X1", "I-BTC", "-0.005", null, "2026-11-01"),
    );
    const rows = monthlyAcquisitions(doc, "UTC");
    expect(rows).toHaveLength(3);
    const november = rows[2];
    expect(november.month).toBe("2026-11");
    eq(november.bought, "0");
    eq(november.sold, "0.005");
    expect(november.purchases).toBe(0);
    expect(november.rate).toBeNull();
    expect(november.rateReasons).toEqual([]);
  });

  it("AC-ANL-012C-01 breaks value down by source and network", () => {
    const bySource = breakdownBy(base(), "source");
    expect(
      bySource.groups.map((group) => [group.label, group.amount, group.share]),
    ).toEqual([
      ["Example Broker", "2500", "66.67"],
      ["Example Exchange", "1250", "33.33"],
    ]);
    const byNetwork = breakdownBy(base(), "network");
    expect(
      byNetwork.groups.map((group) => [group.label, group.amount]),
    ).toEqual([
      ["liquid", "2500"],
      ["bitcoin", "1250"],
    ]);
    expect(byNetwork.unvalued).toBe(0);
  });

  it("AC-ANL-012C-02 lists only the excluded counts the document carries", () => {
    const doc = base();
    doc.crypto.excluded.not_acquisition = 2;
    doc.crypto.excluded.balance_observation = 1;
    expect(excludedCounts(doc)).toEqual([
      { code: "not_acquisition", count: 2 },
      { code: "balance_observation", count: 1 },
    ]);
  });

  it("AC-ANL-012C-03 keeps a partial cost visible without inventing a rate", () => {
    const doc = base();
    const lbtc = doc.rows[1];
    doc.rows[1] = {
      ...lbtc,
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
    const figures = cryptoFigures(doc);
    eq(figures.spending.amount, "1000.00");
    expect(figures.spending.counted).toBe(1);
    expect(figures.spending.total).toBe(2);
    expect(figures.rate).toBeNull();
    expect(figures.rateReasons).toEqual(["cost_unavailable"]);
    const october = monthlyAcquisitions(doc, "UTC")[1];
    expect(october.spend).toEqual([]);
    expect(october.costKnown).toBe(0);
    expect(october.purchases).toBe(1);
    expect(october.rateReasons).toEqual(["cost_unavailable"]);
    const holdings = cryptoHoldings(doc);
    expect(holdings[1].cost).toBeNull();
    expect(holdings[1].gain).toBeNull();
    expect(filterCryptoHoldings(holdings, "lbtc")).toHaveLength(1);
  });

  it("AC-ANL-012C-04 distinguishes empty, snapshots-only and content", () => {
    expect(cryptoPageState(empty())).toBe("empty");
    const snapshots = empty();
    snapshots.crypto.excluded.balance_observation = 1;
    expect(cryptoPageState(snapshots)).toBe("snapshotsOnly");
    expect(cryptoPageState(base())).toBe("content");
    const observed = empty();
    observed.observations = [
      {
        account_id: "A1",
        observed_at: "2026-11-30",
        coverage_status: "complete",
        position_count: 1,
      },
    ];
    expect(cryptoPageState(observed)).toBe("empty");
  });

  it("AC-ANL-012C-05 keeps every crypto catalog key free of banned wording", () => {
    const keys = Object.keys(catalogs["en-CA"]).filter((key) =>
      key.startsWith("anl012c."),
    );
    expect(keys.length).toBeGreaterThan(0);
    const bannedEn =
      /opening|self-custod|wallet|funding|cash[ -]?flow|return|coinbase|bank of canada|wealthsimple|bull bitcoin/i;
    const bannedZh =
      /\u671f\u521d|\u81ea\u8a17\u7ba1|\u81ea\u6258\u7ba1|\u81ea\u884c\u4fdd\u7ba1|\u9322\u5305|\u94b1\u5305|\u5165\u91d1|\u73fe\u91d1\u6d41|\u73b0\u91d1\u6d41|\u5831\u916c|\u56de\u62a5/;
    for (const locale of ["en-CA", "zh-TW", "zh-CN"] as const) {
      for (const key of keys) {
        expect(catalogs[locale], `${locale} ${key}`).toHaveProperty(key);
        expect(catalogs[locale][key], `${locale} ${key}`).not.toMatch(bannedEn);
        expect(catalogs[locale][key], `${locale} ${key}`).not.toMatch(bannedZh);
      }
    }
  });
});
