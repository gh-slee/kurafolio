import type { Locale } from "../lib/api";
import type { Message } from "../lib/i18n";
import {
  AnalysisDecimal,
  formatSourceTime,
  newestSourceTime,
  share,
} from "./analysis-format";
import type { components } from "./analysis-schema";

type Schema = components["schemas"];
export type SecuritiesAnalysis = Schema["SecuritiesAnalysis"];
export type TotalAnalysis = Schema["TotalAnalysis"];
export type PositionsDocument = SecuritiesAnalysis | TotalAnalysis;
type AnalysisRow = Schema["AnalysisRow"];
type Figure = Schema["Figure"];
export type Reason =
  | Figure["reasons"][number]
  | AnalysisRow["gaps"][number]
  | AnalysisRow["codes"][number];

const isPageRow = (row: AnalysisRow) =>
  row.asset_class === "securities" ||
  row.asset_class === "cash" ||
  row.asset_class === "unsupported";

export function pageState(doc: SecuritiesAnalysis) {
  if (doc.rows.some(isPageRow)) return "content";
  return doc.observations.length ? "noHoldings" : "empty";
}

export function figureValue(figure: Figure) {
  return {
    amount:
      figure.status === "available"
        ? figure.complete_total
        : figure.status === "partial"
          ? figure.known_subtotal
          : null,
    partial: figure.status === "partial",
    reasons: figure.status === "available" ? [] : figure.reasons,
  };
}

export function headline(doc: PositionsDocument) {
  return {
    value: figureValue(doc.value),
    gain: figureValue(doc.unrealized_gain),
    gainPercent:
      doc.unrealized_gain.status === "available" &&
      doc.cost.status === "available"
        ? share(doc.unrealized_gain.complete_total, doc.cost.complete_total)
        : null,
  };
}

export function keyFigures(doc: PositionsDocument) {
  const withCounts = (figure: Figure) => ({
    ...figureValue(figure),
    counts:
      figure.status === "partial"
        ? { counted: figure.counted_count, positions: figure.position_count }
        : null,
  });
  return {
    cost: withCounts(doc.cost),
    gain: withCounts(doc.unrealized_gain),
    accounts: new Set([
      ...doc.rows.filter(isPageRow).map((row) => row.account.id),
      ...doc.observations.map((row) => row.account_id),
    ]).size,
    lastSourceDate: newestSourceTime(
      doc.observations.map((row) => row.observed_at),
    ),
  };
}

export function holdingRows(doc: SecuritiesAnalysis) {
  return doc.rows
    .filter(
      (row) =>
        row.asset_class === "securities" || row.asset_class === "unsupported",
    )
    .map((row) => ({
      holding:
        row.instrument.ticker ?? row.instrument.symbol ?? row.instrument.id,
      ticker: row.instrument.ticker,
      symbol: row.instrument.symbol,
      accountId: row.account.id,
      account: row.account.label,
      quantity: row.quantity,
      native: row.value,
      currency: row.value?.currency ?? row.instrument.currency,
      value: row.value_converted,
      cost: row.cost_converted,
      gain: row.unrealized_gain_converted,
      weight: share(row.value_converted, doc.value.known_subtotal),
      basis: row.value_basis,
      asOf: row.value_as_of,
      reasons: [...new Set<Reason>([...row.codes, ...row.gaps])],
      hasGaps: row.gaps.length > 0,
    }));
}

export type Holding = ReturnType<typeof holdingRows>[number];

export function cashRows(doc: PositionsDocument) {
  return doc.rows
    .filter((row) => row.asset_class === "cash")
    .map((row) => ({
      account: row.account.label,
      native: row.value,
      value: row.value_converted,
      asOf: row.value_as_of,
    }));
}

export type AllocationBy = "account" | "class" | "currency";
export function allocation(doc: SecuritiesAnalysis, by: AllocationBy) {
  const groups = new Map<
    string,
    { label: string; amount: InstanceType<typeof AnalysisDecimal> }
  >();
  let total = new AnalysisDecimal(0);
  let unvalued = 0;
  for (const row of doc.rows) {
    if (row.asset_class !== "securities" && row.asset_class !== "cash")
      continue;
    if (row.value_converted == null) {
      unvalued++;
      continue;
    }
    const native = row.value?.currency;
    const id =
      by === "account"
        ? row.account.id
        : by === "class"
          ? row.asset_class
          : native;
    if (id == null) continue;
    const label = by === "account" ? row.account.label : id;
    const value = new AnalysisDecimal(row.value_converted);
    const existing = groups.get(id);
    groups.set(id, {
      label,
      amount: existing ? existing.amount.plus(value) : value,
    });
    total = total.plus(value);
  }
  return {
    groups: [...groups.values()]
      .sort(
        (a, b) =>
          b.amount.comparedTo(a.amount) || a.label.localeCompare(b.label),
      )
      .map(({ label, amount }) => ({
        label,
        amount: amount.toString(),
        share: share(amount.toString(), total.toString()),
      })),
    unvalued,
  };
}

export function filterHoldings(
  rows: Holding[],
  {
    query,
    accountId,
    currency,
  }: {
    query: string;
    accountId: string;
    currency: string;
  },
) {
  const needle = query.trim().toLocaleLowerCase();
  return rows.filter(
    (row) =>
      (!accountId || row.accountId === accountId) &&
      (!currency || row.currency === currency) &&
      [row.holding, row.ticker, row.symbol, row.account].some((text) =>
        text?.toLocaleLowerCase().includes(needle),
      ),
  );
}

export function reasonMessage(code: Reason): Message {
  switch (code) {
    case "acquisitions_assumed_held":
      return "anl012b.reasonAcquisitionsHeld";
    case "crypto_fees_not_deducted":
      return "anl012b.reasonFeesNotDeducted";
    case "missing_from_newer_snapshot_is_sold":
      return "anl012b.reasonMissingSold";
    case "sales_counted":
      return "anl012b.reasonSalesCounted";
    case "source_reported_value":
      return "anl012b.reasonSourceReported";
    case "valued_as_btc_equivalent":
      return "anl012b.reasonEquivalentValue";
    case "corporate_action_unresolved":
      return "anl012b.reasonCorporateAction";
    case "cost_allocation_unresolved":
      return "anl012b.reasonCostAllocation";
    case "cost_currency_mixed":
      return "anl012b.reasonMixedCost";
    case "cost_unavailable":
      return "anl012b.reasonCostUnavailable";
    case "fx_unavailable":
      return "anl012b.reasonFxUnavailable";
    case "no_eligible_acquisitions":
      return "anl012b.reasonNoAcquisitions";
    case "no_positions":
      return "anl012b.reasonNoPositions";
    case "quote_currency_mismatch":
      return "anl012b.reasonQuoteMismatch";
    case "quote_unavailable":
      return "anl012b.reasonQuoteUnavailable";
    case "sale_shape_unsupported":
      return "anl012b.reasonSaleUnsupported";
    case "sales_exceed_purchases":
      return "anl012b.reasonSalesExceedPurchases";
    case "unsupported_position":
      return "anl012b.reasonUnsupported";
    case "valuation_not_implemented":
      return "anl012b.reasonValuationUnsupported";
    case "value_cost_currency_differs":
      return "anl012b.reasonValueCostCurrency";
    case "value_unavailable":
      return "anl012b.reasonValueUnavailable";
    default: {
      const unexpected: never = code;
      throw new Error(`Unrecognized analysis reason: ${unexpected}`);
    }
  }
}

export function historyAxis(
  points: { date: string }[],
  locale: Locale,
): string[] {
  return [...new Set(points.map((point) => point.date))]
    .sort((a, b) => a.localeCompare(b))
    .map((date) => formatSourceTime(date, locale, "UTC"));
}
