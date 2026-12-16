import {
  AnalysisDecimal,
  newestSourceTime,
  share,
  sourceTime,
} from "./analysis-format";
import {
  figureValue,
  headline,
  type Reason,
  type TotalAnalysis,
} from "./investments-model";

type AssetClass = TotalAnalysis["rows"][number]["asset_class"];
type Activity = { account_id: string; occurred_at: string };
const classes: AssetClass[] = ["securities", "cash", "crypto", "unsupported"];

export function totalPageState(doc: TotalAnalysis) {
  return doc.rows.length
    ? "content"
    : doc.observations.length
      ? "noHoldings"
      : "empty";
}

export function classLines(doc: TotalAnalysis) {
  return doc.lines.map((line) => {
    const figure = figureValue(line.value);
    return {
      assetClass: line.asset_class,
      tracked: doc.rows.some((row) => row.asset_class === line.asset_class),
      figure,
      counted: line.value.counted_count,
      positions: line.value.position_count,
      share: share(figure.amount, doc.value.known_subtotal),
    };
  });
}

export function totalHeadline(doc: TotalAnalysis) {
  const label =
    doc.value.status === "available"
      ? "total"
      : doc.value.status === "partial"
        ? "known"
        : "none";
  return { label, ...headline(doc) };
}

export function homeSummary(doc: TotalAnalysis, activities: Activity[] | null) {
  const page = totalPageState(doc);
  const status: { kind: "partial" | "estimate"; reasons: Reason[] } | null =
    page === "content" && doc.value.status !== "available"
      ? {
          kind: "partial",
          reasons: [...new Set([...doc.value.reasons, ...doc.assumptions])],
        }
      : doc.assumptions.length
        ? { kind: "estimate", reasons: doc.assumptions }
        : null;
  return {
    value: figureValue(doc.value),
    split: classLines(doc),
    sourceTime: newestSourceTime([
      ...doc.observations.map((o) => o.observed_at),
      ...(activities ?? []).map((a) => a.occurred_at),
    ]),
    checked: doc.valuation_time,
    status,
    action:
      page === "empty"
        ? ("enableSource" as const)
        : page === "noHoldings"
          ? ("importFile" as const)
          : ("refresh" as const),
  };
}

export type TotalAllocationBy = "account" | "class" | "currency";

export function totalAllocation(doc: TotalAnalysis, by: TotalAllocationBy) {
  const groups = new Map<
    string,
    {
      key: string;
      label: string;
      crypto: boolean;
      amount: InstanceType<typeof AnalysisDecimal>;
    }
  >();
  let subtotal = new AnalysisDecimal(0);
  let unvalued = 0;
  for (const row of doc.rows) {
    if (row.asset_class === "unsupported" || row.value_converted == null) {
      unvalued++;
      continue;
    }
    const crypto = by === "currency" && row.asset_class === "crypto";
    const label =
      by === "account"
        ? row.account.label
        : by === "class"
          ? row.asset_class
          : crypto
            ? row.btc_equivalent
              ? "BTC"
              : (row.instrument.symbol ?? row.instrument.id)
            : row.value?.currency;
    if (label == null) continue;
    const key =
      by === "account" ? row.account.id : crypto ? `crypto:${label}` : label;
    const value = new AnalysisDecimal(row.value_converted);
    groups.set(key, {
      key,
      label,
      crypto,
      amount: groups.get(key)?.amount.plus(value) ?? value,
    });
    subtotal = subtotal.plus(value);
  }
  return {
    groups: [...groups.values()]
      .sort(
        (a, b) =>
          b.amount.comparedTo(a.amount) || a.label.localeCompare(b.label),
      )
      .map(({ amount, ...group }) => ({
        ...group,
        amount: amount.toString(),
        share: share(amount.toString(), subtotal.toString()),
      })),
    unvalued,
  };
}

export type TotalHolding = {
  key: string;
  assetClass: AssetClass;
  holding: string;
  ticker: string | null;
  symbol: string | null;
  accountId: string;
  account: string;
  quantity: string | null;
  btcEquivalent: boolean;
  native: { amount: string; currency: string } | null;
  value: string | null;
  cost: string | null;
  gain: string | null;
  weight: string | null;
  basis: string | null;
  asOf: string | null;
  reasons: Reason[];
  hasGaps: boolean;
};

export function totalHoldings(doc: TotalAnalysis): TotalHolding[] {
  return doc.rows
    .filter((row) => row.asset_class !== "cash")
    .map((row) => ({
      key: `${row.account.id}:${row.instrument.id}`,
      assetClass: row.asset_class,
      holding:
        row.instrument.ticker ?? row.instrument.symbol ?? row.instrument.id,
      ticker: row.instrument.ticker,
      symbol: row.instrument.symbol,
      accountId: row.account.id,
      account: row.account.label,
      quantity: row.quantity,
      btcEquivalent: row.btc_equivalent,
      native: row.value,
      value: row.value_converted,
      cost: row.cost_converted,
      gain: row.unrealized_gain_converted,
      weight: share(row.value_converted, doc.value.known_subtotal),
      basis: row.value_basis,
      asOf: row.value_as_of,
      reasons: [...new Set([...row.codes, ...row.gaps])],
      hasGaps: row.gaps.length > 0,
    }));
}

export function filterTotalHoldings(
  rows: TotalHolding[],
  {
    query,
    accountId,
    assetClass,
  }: {
    query: string;
    accountId: string;
    assetClass: string;
  },
) {
  const needle = query.trim().toLocaleLowerCase();
  return rows.filter(
    (row) =>
      (!accountId || row.accountId === accountId) &&
      (!assetClass || row.assetClass === assetClass) &&
      [row.holding, row.ticker, row.symbol, row.account].some((text) =>
        text?.toLocaleLowerCase().includes(needle),
      ),
  );
}

export function sourceCoverage(
  doc: TotalAnalysis,
  activities: Activity[] | null,
) {
  const holdings = new Map<string, TotalAnalysis["rows"]>();
  for (const row of doc.rows) {
    const rows = holdings.get(row.account.id);
    if (rows) rows.push(row);
    else holdings.set(row.account.id, [row]);
  }
  const snapshots = new Map<string, TotalAnalysis["observations"][number]>();
  for (const observation of doc.observations) {
    const previous = snapshots.get(observation.account_id);
    const candidate = sourceTime(observation.observed_at);
    const prior = previous ? sourceTime(previous.observed_at) : null;
    if (
      !prior ||
      (candidate.kind !== "other" &&
        (prior.kind === "other" || candidate.sortKey > prior.sortKey))
    ) {
      snapshots.set(observation.account_id, observation);
    }
  }
  const transactions = new Map<string, string[]>();
  for (const activity of activities ?? []) {
    const tokens = transactions.get(activity.account_id);
    if (tokens) tokens.push(activity.occurred_at);
    else transactions.set(activity.account_id, [activity.occurred_at]);
  }
  return {
    accounts: [...holdings]
      .map(([accountId, rows]) => {
        const snapshot = snapshots.get(accountId);
        return {
          accountId,
          label: rows[0].account.label,
          classes: classes.filter((assetClass) =>
            rows.some((row) => row.asset_class === assetClass),
          ),
          snapshot: snapshot
            ? {
                observedAt: snapshot.observed_at,
                status: snapshot.coverage_status,
              }
            : null,
          latestTransaction: newestSourceTime(
            transactions.get(accountId) ?? [],
          ),
          valued: rows.filter((row) => row.value_converted != null).length,
          holdings: rows.length,
        };
      })
      .sort((a, b) => a.label.localeCompare(b.label)),
    snapshotOnly: [...snapshots.keys()].filter((id) => !holdings.has(id))
      .length,
  };
}

export function hasCryptoRows(doc: TotalAnalysis): boolean {
  return doc.rows.some((row) => row.asset_class === "crypto");
}
