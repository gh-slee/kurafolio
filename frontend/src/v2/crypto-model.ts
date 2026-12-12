import {
  AnalysisDecimal,
  newestSourceTime,
  share,
  sourceTime,
} from "./analysis-format";
import { figureValue, type Reason } from "./investments-model";
import type { components } from "./analysis-schema";

type Schema = components["schemas"];
export type CryptoAnalysis = Schema["CryptoAnalysis"];
type Activity = CryptoAnalysis["crypto"]["activities"][number];
type Money = { amount: string; currency: string };

export type ExcludedCode =
  | "pending"
  | "cancelled"
  | "unsupported"
  | "void"
  | "mirror"
  | "not_acquisition"
  | "non_crypto_purchase"
  | "balance_observation";

const excludedOrder: ExcludedCode[] = [
  "pending",
  "cancelled",
  "unsupported",
  "void",
  "mirror",
  "not_acquisition",
  "non_crypto_purchase",
  "balance_observation",
];

export function cryptoPageState(
  doc: CryptoAnalysis,
): "content" | "empty" | "snapshotsOnly" {
  if (doc.rows.length) return "content";
  if ((doc.crypto.excluded.balance_observation ?? 0) > 0)
    return "snapshotsOnly";
  return "empty";
}

export function cryptoFigures(doc: CryptoAnalysis) {
  const summary = {
    value: figureValue(doc.value),
    gain: figureValue(doc.unrealized_gain),
    gainPercent:
      doc.unrealized_gain.status === "available" &&
      doc.cost.status === "available"
        ? share(doc.unrealized_gain.complete_total, doc.cost.complete_total)
        : null,
  };
  const spending = {
    ...figureValue(doc.crypto.spending),
    counted: doc.crypto.spending.counted_count,
    total: doc.crypto.spending.position_count,
  };
  const rate =
    doc.crypto.purchase_rate.status === "available"
      ? doc.crypto.purchase_rate.rate
      : null;
  const rateReasons: Reason[] =
    doc.crypto.purchase_rate.status === "available"
      ? []
      : [...doc.crypto.purchase_rate.reasons];
  const quote =
    doc.references.btc.status === "available"
      ? {
          price: doc.references.btc.price,
          asOf: doc.references.btc.as_of,
        }
      : { price: null, asOf: null };
  const lastPurchase = newestSourceTime(
    doc.crypto.activities
      .filter((activity) => activity.kind === "BUY")
      .map((activity) => activity.occurred_at),
  );
  return {
    ...summary,
    purchased: doc.crypto.btc_equivalent_purchased_quantity,
    net: doc.crypto.sales_counted ? doc.crypto.btc_equivalent_quantity : null,
    spending,
    rate,
    rateReasons,
    quote,
    lastPurchase,
  };
}

function calendarParts(
  token: string,
  zone: string,
): { year: string; month: string; day: string } | null {
  const time = sourceTime(token);
  if (time.kind === "other") return null;
  if (time.kind === "date") {
    const [year, month, day] = token.split("-");
    return { year, month, day };
  }
  const at = time.sortKey;
  const format = (timeZone: string) => {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(at);
    return Object.fromEntries(
      parts
        .filter((part) => part.type !== "literal")
        .map((part) => [part.type, part.value]),
    ) as Record<string, string>;
  };
  let parts: Record<string, string>;
  try {
    parts = format(zone);
  } catch (error) {
    // Server and browser timezone databases may use different IANA aliases.
    if (!(error instanceof RangeError)) throw error;
    parts = format("UTC");
  }
  return { year: parts.year, month: parts.month, day: parts.day };
}

export function monthKey(token: string, zone: string): string | null {
  const parts = calendarParts(token, zone);
  return parts == null ? null : `${parts.year}-${parts.month}`;
}

export function dayKey(token: string, zone: string): string | null {
  const parts = calendarParts(token, zone);
  return parts == null ? null : `${parts.year}-${parts.month}-${parts.day}`;
}

function btcActivityKeys(doc: CryptoAnalysis): Set<string> {
  return new Set(
    doc.rows
      .filter((row) => row.btc_equivalent)
      .map((row) => `${row.account.id}\u0000${row.instrument.id}`),
  );
}

function btcActivities(doc: CryptoAnalysis): Activity[] {
  const keys = btcActivityKeys(doc);
  return doc.crypto.activities.filter((activity) =>
    keys.has(`${activity.account_id}\u0000${activity.instrument_id}`),
  );
}

export type MonthRow = {
  month: string | null;
  bought: string;
  sold: string | null;
  spend: Money[];
  costKnown: number;
  purchases: number;
  rate: Money | null;
  rateReasons: Reason[];
};

export function monthlyAcquisitions(
  doc: CryptoAnalysis,
  zone: string,
): MonthRow[] {
  const months = new Map<string | null, Activity[]>();
  for (const activity of btcActivities(doc)) {
    const key = monthKey(activity.occurred_at, zone);
    const group = months.get(key);
    if (group) group.push(activity);
    else months.set(key, [activity]);
  }
  const rows = [...months.entries()].map(([month, activities]) => {
    const buys = activities.filter((activity) => activity.kind === "BUY");
    const sells = activities.filter((activity) => activity.kind === "SELL");
    const bought = buys.reduce(
      (total, activity) => total.plus(new AnalysisDecimal(activity.quantity)),
      new AnalysisDecimal(0),
    );
    const sold = doc.crypto.sales_counted
      ? sells
          .reduce(
            (total, activity) =>
              total.plus(new AnalysisDecimal(activity.quantity)),
            new AnalysisDecimal(0),
          )
          .abs()
      : null;
    const groups = new Map<string, Activity[]>();
    for (const activity of buys) {
      const legs = groups.get(activity.economic_group_id);
      if (legs) legs.push(activity);
      else groups.set(activity.economic_group_id, [activity]);
    }
    const spend = new Map<string, InstanceType<typeof AnalysisDecimal>>();
    for (const legs of groups.values()) {
      const cost = legs[0]?.cost;
      if (cost == null) continue;
      const existing = spend.get(cost.currency);
      const amount = new AnalysisDecimal(cost.amount);
      spend.set(cost.currency, existing ? existing.plus(amount) : amount);
    }
    const currencies = [...spend.keys()].sort();
    const everyCostKnown = buys.every((activity) => activity.cost != null);
    const duplicated = buys.length !== groups.size;
    const rateReasons: Reason[] = [];
    if (!everyCostKnown) rateReasons.push("cost_unavailable");
    if (currencies.length > 1) rateReasons.push("cost_currency_mixed");
    if (duplicated) rateReasons.push("cost_allocation_unresolved");
    rateReasons.sort();
    const eligible = rateReasons.length === 0 && bought.gt(0);
    const rate =
      eligible && currencies.length === 1
        ? {
            amount: spend.get(currencies[0])!.div(bought).toFixed(2),
            currency: currencies[0],
          }
        : null;
    return {
      month,
      bought: bought.toString(),
      sold: sold?.toString() ?? null,
      spend: currencies.map((currency) => ({
        amount: spend.get(currency)!.toString(),
        currency,
      })),
      costKnown: [...groups.values()].filter((legs) => legs[0]?.cost != null)
        .length,
      purchases: groups.size,
      rate,
      rateReasons,
    };
  });
  return rows.sort((a, b) => {
    if (a.month == null) return b.month == null ? 0 : 1;
    if (b.month == null) return -1;
    return a.month.localeCompare(b.month);
  });
}

export function cumulativeQuantity(
  doc: CryptoAnalysis,
  zone: string,
): { points: { day: string; total: string }[]; undated: number } {
  const dated: {
    day: string;
    key: number;
    quantity: InstanceType<typeof AnalysisDecimal>;
  }[] = [];
  let undated = 0;
  for (const activity of btcActivities(doc)) {
    if (activity.kind !== "BUY") continue;
    const day = dayKey(activity.occurred_at, zone);
    const time = sourceTime(activity.occurred_at);
    if (day == null) {
      undated++;
      continue;
    }
    dated.push({
      day,
      key: time.kind === "other" ? 0 : time.sortKey,
      quantity: new AnalysisDecimal(activity.quantity),
    });
  }
  dated.sort((a, b) => a.key - b.key || a.day.localeCompare(b.day));
  const totals = new Map<string, InstanceType<typeof AnalysisDecimal>>();
  let running = new AnalysisDecimal(0);
  for (const item of dated) {
    running = running.plus(item.quantity);
    totals.set(item.day, running);
  }
  return {
    points: [...totals.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([day, total]) => ({ day, total: total.toString() })),
    undated,
  };
}

export type CryptoHolding = {
  key: string;
  source: string;
  network: string | null;
  symbol: string;
  btcEquivalent: boolean;
  quantity: string | null;
  value: string | null;
  cost: string | null;
  gain: string | null;
  weight: string | null;
  asOf: string | null;
  basis: string | null;
  reasons: Reason[];
  hasGaps: boolean;
};

export function cryptoHoldings(doc: CryptoAnalysis): CryptoHolding[] {
  return doc.rows.map((row) => ({
    key: `${row.account.id}:${row.instrument.id}`,
    source: row.account.label,
    network: row.instrument.network,
    symbol: row.instrument.symbol ?? row.instrument.id,
    btcEquivalent: row.btc_equivalent,
    quantity: row.quantity,
    value: row.value_converted,
    cost: row.cost_converted,
    gain: row.unrealized_gain_converted,
    weight: share(row.value_converted, doc.value.known_subtotal),
    asOf: row.value_as_of,
    basis: row.value_basis,
    reasons: [...new Set<Reason>([...row.codes, ...row.gaps])],
    hasGaps: row.gaps.length > 0,
  }));
}

export function filterCryptoHoldings(
  rows: CryptoHolding[],
  query: string,
): CryptoHolding[] {
  const needle = query.trim().toLocaleLowerCase();
  if (!needle) return rows;
  return rows.filter((row) =>
    [row.source, row.symbol, row.network].some((text) =>
      text?.toLocaleLowerCase().includes(needle),
    ),
  );
}

export function breakdownBy(
  doc: CryptoAnalysis,
  by: "source" | "network",
): {
  groups: {
    key: string;
    label: string;
    amount: string;
    share: string | null;
  }[];
  unvalued: number;
} {
  const groups = new Map<
    string,
    { label: string; amount: InstanceType<typeof AnalysisDecimal> }
  >();
  let total = new AnalysisDecimal(0);
  let unvalued = 0;
  for (const row of doc.rows) {
    if (row.value_converted == null) {
      unvalued++;
      continue;
    }
    const id =
      by === "source" ? row.account.id : (row.instrument.network ?? "");
    const label = by === "source" ? row.account.label : id;
    const value = new AnalysisDecimal(row.value_converted);
    const existing = groups.get(id);
    groups.set(id, {
      label,
      amount: existing ? existing.amount.plus(value) : value,
    });
    total = total.plus(value);
  }
  return {
    groups: [...groups.entries()]
      .sort(
        ([, a], [, b]) =>
          b.amount.comparedTo(a.amount) || a.label.localeCompare(b.label),
      )
      .map(([key, { label, amount }]) => ({
        key,
        label,
        amount: amount.toString(),
        share: share(amount.toString(), total.toString()),
      })),
    unvalued,
  };
}

export function excludedCounts(
  doc: CryptoAnalysis,
): { code: ExcludedCode; count: number }[] {
  return excludedOrder
    .map((code) => ({ code, count: doc.crypto.excluded[code] ?? 0 }))
    .filter((item) => item.count > 0);
}
