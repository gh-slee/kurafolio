import type { CryptoAnalysis } from "../../src/v2/crypto-model";
import type { TotalAnalysis } from "../../src/v2/investments-model";

type Figure = TotalAnalysis["value"];
type Row = TotalAnalysis["rows"][number];
type Currency = TotalAnalysis["report_currency"];
const money = (amount: string, currency: string) => ({ amount, currency });
const available = (value: string, count: number): Figure => ({
  status: "available",
  known_subtotal: value,
  complete_total: value,
  counted_count: count,
  position_count: count,
  reasons: [],
});
const unavailable = (reason: Figure["reasons"][number]): Figure => ({
  status: "unavailable",
  known_subtotal: null,
  complete_total: null,
  counted_count: 0,
  position_count: 0,
  reasons: [reason],
});
const partial = (value: string, counted: number, count: number): Figure => ({
  status: "partial",
  known_subtotal: value,
  complete_total: null,
  counted_count: counted,
  position_count: count,
  reasons: ["value_unavailable"],
});
const a1: Row["account"] = {
  id: "A1",
  label: "Example TFSA",
  role: "investment",
  category: "synthetic",
};
const x1: Row["account"] = {
  id: "X1",
  label: "Example Exchange",
  role: "crypto",
  category: "synthetic",
};
const quotedAt = "2026-12-01T14:59:00+00:00";
const observedAt = "2026-11-28";
const noPosition = unavailable("no_positions");
const noCrypto = unavailable("no_eligible_acquisitions");

const oracle = {
  CAD: {
    equity: ["3200.00", "2800.00", "400.00"],
    cash: "300.00",
    crypto: ["1250.00", "1000.00", "250.00"],
    total: ["4750.00", "3800.00", "650.00"],
  },
  USD: {
    equity: ["2560.00", "2240.00", "320.00"],
    cash: "240.00",
    crypto: ["1000.00", "800.00", "200.00"],
    total: ["3800.00", "3040.00", "520.00"],
  },
  TWD: {
    equity: ["81920.00", "71680.00", "10240.00"],
    cash: "7680.00",
    crypto: ["32000.00", "25600.00", "6400.00"],
    total: ["121600.00", "97280.00", "16640.00"],
  },
} as const;

export function totalB(currency: Currency = "CAD"): TotalAnalysis {
  const amounts = oracle[currency as keyof typeof oracle];
  if (amounts === undefined) {
    throw new Error(`Unsupported synthetic currency: ${currency}`);
  }
  const equity: Row = {
    asset_class: "securities",
    account: a1,
    instrument: {
      id: "I-XEQT",
      kind: "SECURITY",
      currency: "CAD",
      ticker: "XEQT",
      mic: "XTSE",
      symbol: null,
      network: null,
    },
    quantity: "100",
    btc_equivalent: false,
    value: money("3200.00", "CAD"),
    value_converted: amounts.equity[0],
    value_basis: "source_reported",
    value_as_of: observedAt,
    cost: money("2800.00", "CAD"),
    cost_converted: amounts.equity[1],
    cost_status: "known",
    book_cost_cad: null,
    unrealized_gain: money("400.00", "CAD"),
    unrealized_gain_converted: amounts.equity[2],
    codes: ["source_reported_value"],
    gaps: [],
  };
  const cash: Row = {
    ...equity,
    asset_class: "cash",
    instrument: {
      id: "I-CAD",
      kind: "CASH",
      currency: "CAD",
      ticker: null,
      mic: null,
      symbol: null,
      network: null,
    },
    quantity: "300.00",
    value: money("300.00", "CAD"),
    value_converted: amounts.cash,
    value_basis: "par",
    cost: null,
    cost_converted: null,
    cost_status: "not_applicable",
    unrealized_gain: null,
    unrealized_gain_converted: null,
    codes: [],
  };
  const crypto: Row = {
    ...equity,
    asset_class: "crypto",
    account: x1,
    instrument: {
      id: "I-BTC",
      kind: "CRYPTO",
      currency: null,
      ticker: null,
      mic: null,
      symbol: "BTC",
      network: "bitcoin",
    },
    quantity: "0.010",
    btc_equivalent: true,
    value: money("1000.00", "USD"),
    value_converted: amounts.crypto[0],
    value_basis: "quote",
    value_as_of: quotedAt,
    cost: money("1000.00", "CAD"),
    cost_converted: amounts.crypto[1],
    unrealized_gain: money("250.00", "CAD"),
    unrealized_gain_converted: amounts.crypto[2],
    codes: [],
  };
  return {
    scope: "total",
    contract_version: 1,
    calculation_id: "synthetic-total",
    fact_generation: { accepted: "0", mapping: "0" },
    valuation_time: "2026-12-01T15:00:00.000000Z",
    report_currency: currency,
    references: {
      btc: {
        status: "available",
        as_of: quotedAt,
        price: money("100000.00", "USD"),
        source: "Synthetic quote",
      },
      fx: [
        {
          base: "USD",
          quote: "CAD",
          rate: "1.25",
          effective_date: "2026-11-30",
          source: "Synthetic FX",
        },
        {
          base: "USD",
          quote: "TWD",
          rate: "32.00",
          effective_date: "2026-11-30",
          source: "Synthetic FX",
        },
      ],
    },
    rows: [equity, cash, crypto],
    observations: [
      {
        account_id: "A1",
        observed_at: observedAt,
        coverage_status: "complete",
        position_count: 2,
      },
      {
        account_id: "X1",
        observed_at: "2026-11-30",
        coverage_status: "complete",
        position_count: 1,
      },
    ],
    lines: [equity, cash, crypto].map((row) => ({
      asset_class: row.asset_class,
      native_known: row.value ? [row.value] : [],
      value: available(row.value_converted!, 1),
    })),
    value: available(amounts.total[0], 3),
    cost: available(amounts.total[1], 2),
    unrealized_gain: available(amounts.total[2], 2),
    assumptions: ["acquisitions_assumed_held"],
    gaps: [],
  };
}
export function totalP(): TotalAnalysis {
  const doc = totalB();
  const xyz: Row = {
    ...doc.rows[0],
    instrument: {
      id: "I-XYZ",
      kind: "SECURITY",
      currency: "USD",
      ticker: "XYZ",
      mic: "XNAS",
      symbol: null,
      network: null,
    },
    quantity: "5",
    value: null,
    value_converted: null,
    value_basis: null,
    value_as_of: null,
    cost: money("300.00", "USD"),
    cost_converted: "375.00",
    unrealized_gain: null,
    unrealized_gain_converted: null,
    gaps: ["value_unavailable"],
    codes: [],
  };
  return {
    ...doc,
    rows: [...doc.rows, xyz],
    value: partial("4750.00", 3, 4),
    cost: available("4175.00", 3),
    unrealized_gain: partial("650.00", 2, 3),
    gaps: [
      { account_id: "A1", instrument_id: "I-XYZ", code: "value_unavailable" },
    ],
    lines: [
      { ...doc.lines[0], value: partial("3200.00", 1, 2) },
      ...doc.lines.slice(1),
    ],
  };
}
export function totalS(): TotalAnalysis {
  const doc = totalB();
  return {
    ...doc,
    rows: doc.rows.slice(0, 2),
    observations: doc.observations.slice(0, 1),
    lines: [
      ...doc.lines.slice(0, 2),
      { asset_class: "crypto", native_known: [], value: noCrypto },
    ],
    assumptions: [],
    value: available("3500.00", 2),
    cost: available("2800.00", 1),
    unrealized_gain: available("400.00", 1),
  };
}
export function totalE(): TotalAnalysis {
  const doc = totalS();
  return {
    ...doc,
    rows: [],
    observations: [],
    value: noPosition,
    cost: noPosition,
    unrealized_gain: noPosition,
    lines: doc.lines.map((line) => ({
      asset_class: line.asset_class,
      native_known: [],
      value: line.asset_class === "crypto" ? noCrypto : noPosition,
    })),
  };
}
export function totalO(): TotalAnalysis {
  return { ...totalE(), observations: [totalB().observations[1]] };
}
export function cryptoB(currency: Currency = "CAD"): CryptoAnalysis {
  const doc = totalB(currency);
  const sentinel = available("9999.00", 1);
  return {
    ...doc,
    scope: "crypto",
    rows: doc.rows.slice(2),
    observations: doc.observations.slice(1),
    lines: doc.lines.slice(2),
    value: sentinel,
    cost: sentinel,
    unrealized_gain: sentinel,
    crypto: {
      state: "tracked",
      basis: "acquisitions_assumed_held",
      btc_equivalent_quantity: "0.010",
      btc_equivalent_purchased_quantity: "0.010",
      purchases_counted: 1,
      sales_counted: false,
      sales_counted_count: 0,
      spending: sentinel,
      excluded: {},
      purchase_rate: {
        status: "available",
        rate: money("100000.00", "CAD"),
        reasons: [],
      },
      activities: [
        {
          account_id: "X1",
          instrument_id: "I-BTC",
          economic_group_id: "G1",
          kind: "BUY",
          quantity: "0.010",
          cost: money("1000.00", "CAD"),
          occurred_at: "2026-09-15",
          has_crypto_fee: false,
        },
      ],
    },
  };
}
