import { expect, test } from "vitest";
import en from "../src/locales/en-CA.json";
import tw from "../src/locales/zh-TW.json";
import cn from "../src/locales/zh-CN.json";
import { AnalysisDecimal } from "../src/v2/analysis-format";
import {
  classLines,
  filterTotalHoldings,
  homeSummary,
  sourceCoverage,
  totalAllocation,
  totalHeadline,
  totalHoldings,
  totalPageState,
} from "../src/v2/total-model";
import {
  cryptoB,
  totalB,
  totalE,
  totalO,
  totalP,
  totalS,
} from "./browser/total-fixtures";

const equal = (actual: string | null, expected: string) =>
  expect(actual !== null && new AnalysisDecimal(actual).eq(expected)).toBe(
    true,
  );

test("MKT-009C synthetic fixtures reject currencies without an oracle row", () => {
  expect(() => totalB("EUR")).toThrow(/Unsupported synthetic currency/);
});

test("AC-ANL-012D-01 distinguishes empty, snapshot-only and content", () => {
  expect([totalE(), totalO(), totalB()].map(totalPageState)).toEqual([
    "empty",
    "noHoldings",
    "content",
  ]);
  expect(
    [totalE(), totalO(), totalB()].map((doc) => homeSummary(doc, null).action),
  ).toEqual(["enableSource", "importFile", "refresh"]);
});
test("AC-ANL-012D-02 separates tracked securities and cash from untracked crypto", () => {
  const [equity, cash, btc] = classLines(totalS());
  expect([equity.tracked, cash.tracked, btc.tracked]).toEqual([
    true,
    true,
    false,
  ]);
  equal(equity.figure.amount, "3200.00");
  equal(equity.share, "91.43");
  equal(cash.figure.amount, "300.00");
  equal(cash.share, "8.57");
});
test("AC-ANL-012D-03 uses the server's lines in each equivalent", () => {
  const cases = [
    ["CAD", ["3200.00", "300.00", "1250.00"], "4750.00"],
    ["USD", ["2560.00", "240.00", "1000.00"], "3800.00"],
    ["TWD", ["81920.00", "7680.00", "32000.00"], "121600.00"],
  ] as const;
  for (const [currency, expected, value] of cases) {
    const doc = totalB(currency);
    const lines = classLines(doc);
    lines.forEach((line, i) => equal(line.figure.amount, expected[i]));
    equal(
      lines
        .reduce(
          (sum, line) => sum.plus(line.figure.amount!),
          new AnalysisDecimal(0),
        )
        .toString(),
      doc.value.complete_total!,
    );
    equal(totalHeadline(doc).value.amount, value);
  }
});
test("AC-ANL-012D-03 groups once by account, class and native asset", () => {
  const doc = totalB();
  const expected = {
    account: [
      ["A1", "3500.00", "73.68"],
      ["X1", "1250.00", "26.32"],
    ],
    class: [
      ["securities", "3200.00", "67.37"],
      ["crypto", "1250.00", "26.32"],
      ["cash", "300.00", "6.32"],
    ],
    currency: [
      ["CAD", "3500.00", "73.68"],
      ["crypto:BTC", "1250.00", "26.32"],
    ],
  } as const;
  for (const by of ["account", "class", "currency"] as const) {
    const { groups, unvalued } = totalAllocation(doc, by);
    expect(unvalued).toBe(0);
    expect(groups.map((group) => group.key)).toEqual(
      expected[by].map(([key]) => key),
    );
    groups.forEach((group, i) => {
      equal(group.amount, expected[by][i][1]);
      equal(group.share, expected[by][i][2]);
      expect(group.crypto).toBe(group.key === "crypto:BTC");
    });
  }
  for (const [symbol, btcEquivalent, label] of [
    ["LBTC", true, "BTC"],
    ["ETH", false, "ETH"],
    ["CAD", false, "CAD"],
  ] as const) {
    const [equity, cash, crypto] = doc.rows;
    const altered = {
      ...doc,
      rows: [
        equity,
        cash,
        {
          ...crypto,
          btc_equivalent: btcEquivalent,
          instrument: { ...crypto.instrument, symbol },
        },
      ],
    };
    expect(
      totalAllocation(altered, "currency").groups.map(({ key, crypto }) => ({
        key,
        crypto,
      })),
    ).toEqual([
      { key: "CAD", crypto: false },
      { key: `crypto:${label}`, crypto: true },
    ]);
  }
  expect(totalAllocation(totalP(), "account").unvalued).toBe(1);
});
test("AC-ANL-012D-03 holdings exclude cash and use portfolio-wide weights", () => {
  const rows = totalHoldings(totalB());
  expect(rows.map((row) => row.holding)).toEqual(["XEQT", "BTC"]);
  equal(rows[0].weight, "67.37");
  equal(rows[1].weight, "26.32");
  expect(
    filterTotalHoldings(rows, {
      query: "eXCH",
      accountId: "X1",
      assetClass: "crypto",
    }),
  ).toEqual([rows[1]]);
});
test("AC-ANL-012D-03 source time reads transactions and snapshots, not quote time", () => {
  expect(homeSummary(totalB(), cryptoB().crypto.activities).sourceTime).toBe(
    "2026-11-30",
  );
  expect(homeSummary(totalB(), null).sourceTime).toBe("2026-11-30");
  expect(
    homeSummary(totalS(), [
      { account_id: "X1", occurred_at: "2026-12-02T10:00:00Z" },
    ]).sourceTime,
  ).toBe("2026-12-02T10:00:00Z");
});
test("AC-ANL-012D-05 known values stay distinct from totals and estimates", () => {
  expect(homeSummary(totalP(), null).status).toEqual({
    kind: "partial",
    reasons: ["value_unavailable", "acquisitions_assumed_held"],
  });
  expect(homeSummary(totalB(), null).status).toEqual({
    kind: "estimate",
    reasons: ["acquisitions_assumed_held"],
  });
  expect(homeSummary(totalS(), null).status).toBeNull();
  expect(
    [totalB(), totalP(), totalE()].map((doc) => totalHeadline(doc).label),
  ).toEqual(["total", "known", "none"]);
  equal(totalHeadline(totalP()).value.amount, "4750.00");
  expect(totalHeadline(totalP()).gainPercent).toBeNull();
});
test("AC-ANL-012D-06 coverage separates snapshot-only accounts and transaction times", () => {
  const doc = totalB();
  expect(sourceCoverage(doc, cryptoB().crypto.activities)).toEqual({
    accounts: [
      {
        accountId: "X1",
        label: "Example Exchange",
        classes: ["crypto"],
        snapshot: { observedAt: "2026-11-30", status: "complete" },
        latestTransaction: "2026-09-15",
        valued: 1,
        holdings: 1,
      },
      {
        accountId: "A1",
        label: "Example TFSA",
        classes: ["securities", "cash"],
        snapshot: { observedAt: "2026-11-28", status: "complete" },
        latestTransaction: null,
        valued: 2,
        holdings: 2,
      },
    ],
    snapshotOnly: 0,
  });
  expect(sourceCoverage(totalO(), null)).toEqual({
    accounts: [],
    snapshotOnly: 1,
  });
  doc.observations.push({
    account_id: "A1",
    observed_at: "2026-12-01",
    coverage_status: "partial",
    position_count: 2,
  });
  expect(sourceCoverage(doc, null).accounts[1].snapshot).toEqual({
    observedAt: "2026-12-01",
    status: "partial",
  });
});
test("AC-ANL-012D-04 all catalogs have matching keys and no banned wording", () => {
  const keys = (catalog: typeof en) =>
    Object.keys(catalog)
      .filter((key) => key.startsWith("anl012d."))
      .sort();
  expect(keys(en)).not.toHaveLength(0);
  for (const catalog of [en, tw, cn]) {
    expect(keys(catalog)).toEqual(keys(en));
    const banned = [
      "evidenceStatusTitle",
      "incomplete",
      "status.carried_forward",
      "status.provided",
      "evidenceNextActions",
      "evidenceDetails",
      "edition",
    ] as const;
    for (const key of keys(catalog) as (keyof typeof en)[]) {
      for (const word of banned)
        expect(catalog[key].toLowerCase()).not.toContain(
          catalog[word].toLowerCase(),
        );
      expect(catalog[key]).not.toMatch(/portfolio|edition/i);
    }
  }
});
