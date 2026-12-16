import { useId, useState } from "react";
import type { ColumnDef } from "@tanstack/react-table";
import { Link } from "react-router-dom";
import { Chart } from "../components/chart";
import { DataTable } from "../components/data-table";
import { Button } from "../components/ui/button";
import { quantity } from "../lib/format";
import { useI18n, type Message } from "../lib/i18n";
import { btcQuantity, nativeAmount, plainAmount } from "./analysis-format";
import { useTotalAnalysis } from "./analysis-page";
import type { Me } from "./api";
import { FigureStatus, MoneyFigure, ValueHistory } from "./investments";
import { cashRows, keyFigures, type TotalAnalysis } from "./investments-model";
import { PageEmpty, PageError } from "./page-state";
import {
  classLines,
  filterTotalHoldings,
  homeSummary,
  sourceCoverage,
  totalAllocation,
  totalHeadline,
  totalHoldings,
  totalPageState,
  type TotalAllocationBy,
  type TotalHolding,
} from "./total-model";
import "./analysis.css";

type SourceDate = (token: string | null) => string;
type Activities = Parameters<typeof sourceCoverage>[1];
type Currency = TotalAnalysis["report_currency"];
const percent = (value: string | null) => (value == null ? "—" : `${value}%`);

export const classLabels = {
  securities: "anl012b.securities",
  cash: "anl012b.cashClass",
  crypto: "anl012d.crypto",
  unsupported: "anl012d.unsupported",
} as const satisfies Record<TotalHolding["assetClass"], Message>;

const sectionLabels = [
  "anl012b.history",
  "anl012b.keyFigures",
  "anl012b.allocation",
  "anl012b.holdings",
  "anl012b.cash",
  "anl012d.coverage",
] as const;

export function TotalEmpty({ state }: { state: "empty" | "noHoldings" }) {
  const { t } = useI18n();
  const empty = state === "empty";
  return (
    <PageEmpty
      message={t(empty ? "anl012d.noData" : "anl012d.noHoldings")}
      action={
        <Button asChild>
          <Link to={empty ? "/app/sources" : "/app/import"}>
            {t(empty ? "wlP0011a.enableSource" : "anl012b.importFile")}
          </Link>
        </Button>
      }
    />
  );
}

export function TotalError({
  errorCode,
  refresh,
}: {
  errorCode: string | null;
  refresh: () => void;
}) {
  const { t } = useI18n();
  return (
    <PageError
      message={t(
        errorCode === "instance_not_ready"
          ? "anl012b.instanceNotReady"
          : errorCode === "analysis_unavailable"
            ? "anl012b.analysisUnavailable"
            : "anl012d.analysisFailed",
      )}
      onRetry={refresh}
    />
  );
}

export function TotalPage({ me }: { me: Me }) {
  const { t } = useI18n();
  const { doc, toolbar, date, activities, failed, errorCode, refresh } =
    useTotalAnalysis(me);
  const state = doc && totalPageState(doc);
  return (
    <div className="investments-page">
      <h1 tabIndex={-1}>{t("wlP0011a.total")}</h1>
      {doc && state === "content" ? (
        <>
          {toolbar}
          <TotalFigures doc={doc} date={date} activities={activities} />
        </>
      ) : state === "empty" || state === "noHoldings" ? (
        <TotalEmpty state={state} />
      ) : failed ? (
        <TotalError errorCode={errorCode} refresh={refresh} />
      ) : (
        <>
          {toolbar}
          <div
            aria-busy="true"
            aria-label={t("loading")}
            className="analysis-placeholder analysis-placeholder-value"
          />
          {sectionLabels.map((key) => (
            <section key={key} className="analysis-section">
              <h2>{t(key)}</h2>
              <div
                aria-busy="true"
                aria-label={t("loading")}
                className="analysis-placeholder"
              />
            </section>
          ))}
        </>
      )}
    </div>
  );
}

function TotalFigures({
  doc,
  date,
  activities,
}: {
  doc: TotalAnalysis;
  date: SourceDate;
  activities: Activities;
}) {
  const { t } = useI18n();
  const { label, value, gain, gainPercent } = totalHeadline(doc);
  const lines = classLines(doc);
  const cash = lines.find((line) => line.assetClass === "cash");
  const figures = keyFigures(doc);
  const currency = doc.report_currency;
  const sourceUpdate = t("anl012d.sourceUpdated");
  return (
    <>
      <div className="analysis-headline">
        <p>
          {t(label === "total" ? "anl012d.totalValue" : "anl012d.knownValue")}
        </p>
        <div className="analysis-headline-value">
          <MoneyFigure figure={value} currency={currency} />
          {label === "none" && value.reasons.length === 0 && (
            <span>{t("anl012b.unavailable")}</span>
          )}
        </div>
        <div className="analysis-headline-gain">
          <span>{t("anl012b.gain")}</span>
          <MoneyFigure figure={gain} currency={currency} />
          {gainPercent != null && <span>{percent(gainPercent)}</span>}
        </div>
      </div>
      <ValueHistory points={[]} currency={currency} />
      <section className="analysis-section">
        <h2>{t("anl012b.keyFigures")}</h2>
        <dl className="analysis-key-figures">
          {(["cost", "gain"] as const).map((key) => {
            const { counts, ...figure } = figures[key];
            return (
              <div key={key}>
                <dt>{t(`anl012b.${key}`)}</dt>
                <dd>
                  <MoneyFigure figure={figure} currency={currency} />
                  {counts && (
                    <small>
                      {t("anl012b.counts")
                        .replace("{counted}", String(counts.counted))
                        .replace("{positions}", String(counts.positions))}
                    </small>
                  )}
                </dd>
              </div>
            );
          })}
          <div>
            <dt>{t("anl012d.cash")}</dt>
            <dd>
              {cash?.tracked ? (
                <MoneyFigure figure={cash.figure} currency={currency} />
              ) : (
                t("anl012d.notTracked")
              )}
            </dd>
          </div>
          <div>
            <dt>{sourceUpdate.replace("{time}", "").trim()}</dt>
            <dd>{date(homeSummary(doc, activities).sourceTime)}</dd>
          </div>
        </dl>
      </section>
      <Allocations doc={doc} lines={lines} />
      <Holdings doc={doc} date={date} />
      <Cash doc={doc} date={date} line={cash} />
      <Coverage doc={doc} date={date} activities={activities} lines={lines} />
    </>
  );
}

type Line = ReturnType<typeof classLines>[number];
type AllocationRow = {
  key: string;
  label: string;
  amount: string | null;
  share: string | null;
  line?: Line;
};
const allocationLabels = {
  account: "anl012b.allocationAccount",
  class: "anl012b.allocationClass",
  currency: "anl012b.allocationCurrency",
} as const satisfies Record<TotalAllocationBy, Message>;

function Allocations({ doc, lines }: { doc: TotalAnalysis; lines: Line[] }) {
  const { t } = useI18n();
  const account = totalAllocation(doc, "account");
  const currency = totalAllocation(doc, "currency");
  return (
    <section className="analysis-section">
      <h2>{t("anl012b.allocation")}</h2>
      {account.unvalued > 0 && (
        <p className="analysis-note">
          {t(
            account.unvalued === 1 ? "anl012b.oneUnvalued" : "anl012b.unvalued",
          ).replace("{n}", String(account.unvalued))}
        </p>
      )}
      <AllocationGroup
        by="account"
        rows={account.groups}
        currency={doc.report_currency}
      />
      <AllocationGroup
        by="class"
        rows={lines.map((line) => ({
          key: line.assetClass,
          label: t(classLabels[line.assetClass]),
          amount: line.tracked ? line.figure.amount : null,
          share: line.share,
          line,
        }))}
        currency={doc.report_currency}
      />
      <AllocationGroup
        by="currency"
        rows={currency.groups.map((group) => ({
          ...group,
          label: group.crypto
            ? t("anl012d.cryptoAsset").replace("{symbol}", group.label)
            : group.label,
        }))}
        currency={doc.report_currency}
      />
    </section>
  );
}

function AllocationGroup({
  by,
  rows,
  currency,
}: {
  by: TotalAllocationBy;
  rows: AllocationRow[];
  currency: Currency;
}) {
  const { t, locale } = useI18n();
  const id = useId();
  const title = t(allocationLabels[by]).replace("{code}", currency);
  const chartRows = rows.filter((row) => row.amount != null);
  const columns: ColumnDef<AllocationRow>[] = [
    { accessorKey: "label", header: t("anl012b.group") },
    {
      accessorKey: "amount",
      header: `${t("anl012b.value")} (${currency})`,
      cell: ({ row: { original } }) =>
        original.line?.tracked === false
          ? t("anl012d.notTracked")
          : plainAmount(original.amount, locale),
    },
    {
      accessorKey: "share",
      header: t("anl012b.share"),
      cell: ({ row }) => percent(row.original.share),
    },
  ];
  if (by === "class")
    columns.push({
      id: "status",
      header: t("anl012b.status"),
      enableSorting: false,
      cell: ({ row }) => {
        const line = row.original.line;
        if (
          !line?.tracked ||
          (!line.figure.partial && line.figure.amount != null)
        )
          return "—";
        const label = line.figure.partial
          ? "anl012b.partial"
          : "anl012b.unavailable";
        return line.figure.reasons.length ? (
          <FigureStatus label={label} reasons={line.figure.reasons} />
        ) : (
          t(label)
        );
      },
    });
  return (
    <div className="analysis-allocation-group">
      <h3 id={id}>{title}</h3>
      <div className="analysis-chart-table">
        {chartRows.length > 0 && (
          <Chart
            title={title}
            labels={chartRows.map((row) => row.label)}
            values={chartRows.map((row) => row.amount)}
            currency={currency}
          />
        )}
        <DataTable labelledBy={id} data={rows} columns={columns} />
      </div>
    </div>
  );
}

function Holdings({ doc, date }: { doc: TotalAnalysis; date: SourceDate }) {
  const { t, locale } = useI18n();
  const id = useId();
  const [query, setQuery] = useState("");
  const [accountId, setAccountId] = useState("");
  const [assetClass, setAssetClass] = useState("");
  const rows = totalHoldings(doc);
  const accounts = [
    ...new Map(rows.map((row) => [row.accountId, row.account])),
  ];
  const classes = (
    Object.keys(classLabels) as TotalHolding["assetClass"][]
  ).filter((key) => rows.some((row) => row.assetClass === key));
  const columns: ColumnDef<TotalHolding>[] = [
    { accessorKey: "holding", header: t("anl012b.holding") },
    {
      accessorFn: (row) => t(classLabels[row.assetClass]),
      id: "assetClass",
      header: t("anl012d.assetClass"),
    },
    { accessorKey: "account", header: t("anl012b.account") },
    {
      accessorKey: "quantity",
      header: t("anl012b.quantity"),
      cell: ({ row: { original } }) =>
        original.assetClass !== "crypto" ? (
          quantity(original.quantity)
        ) : original.quantity == null ? (
          "—"
        ) : (
          <>
            {btcQuantity(original.quantity)}{" "}
            {original.symbol ?? original.holding}
            {original.btcEquivalent && original.symbol !== "BTC" && (
              <small className="analysis-note">
                {" "}
                {t("anl012c.btcEquivalent")}
              </small>
            )}
          </>
        ),
    },
    {
      id: "native",
      header: t("anl012b.nativeValue"),
      enableSorting: false,
      cell: ({ row }) => nativeAmount(row.original.native, locale),
    },
    ...(["value", "cost", "gain"] as const).map((key) => ({
      accessorKey: key,
      header: `${t(`anl012b.${key}`)} (${doc.report_currency})`,
      cell: ({ row }: { row: { original: TotalHolding } }) =>
        plainAmount(row.original[key], locale),
    })),
    {
      accessorKey: "weight",
      header: t("anl012b.weight"),
      cell: ({ row }) => percent(row.original.weight),
    },
    {
      id: "status",
      header: t("anl012b.status"),
      enableSorting: false,
      cell: ({ row: { original } }) => {
        const label =
          original.value == null
            ? "anl012b.unavailable"
            : original.hasGaps
              ? "anl012b.partial"
              : original.basis === "source_reported"
                ? "anl012b.fromSource"
                : original.basis === "quote"
                  ? "anl012b.fromQuote"
                  : original.basis === "par"
                    ? "anl012b.atPar"
                    : "anl012b.details";
        if (!original.reasons.length && original.asOf == null)
          return original.value == null ? t(label) : "—";
        return (
          <FigureStatus
            label={label}
            reasons={original.reasons}
            timestamp={original.asOf == null ? undefined : date(original.asOf)}
          />
        );
      },
    },
  ];
  return (
    <section className="analysis-section">
      <h2 id={id}>{t("anl012b.holdings")}</h2>
      <div className="analysis-controls analysis-holding-filters">
        <label>
          {t("anl012b.search")}
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </label>
        <label>
          {t("anl012b.account")}
          <select
            value={accountId}
            onChange={(event) => setAccountId(event.target.value)}
          >
            <option value="">{t("anl012b.allAccounts")}</option>
            {accounts.map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label>
          {t("anl012d.assetClass")}
          <select
            value={assetClass}
            onChange={(event) => setAssetClass(event.target.value)}
          >
            <option value="">{t("anl012d.allClasses")}</option>
            {classes.map((key) => (
              <option key={key} value={key}>
                {t(classLabels[key])}
              </option>
            ))}
          </select>
        </label>
      </div>
      <DataTable
        labelledBy={id}
        data={filterTotalHoldings(rows, { query, accountId, assetClass })}
        columns={columns}
      />
    </section>
  );
}

function Cash({
  doc,
  date,
  line,
}: {
  doc: TotalAnalysis;
  date: SourceDate;
  line?: Line;
}) {
  const { t, locale } = useI18n();
  const id = useId();
  const columns: ColumnDef<ReturnType<typeof cashRows>[number]>[] = [
    { accessorKey: "account", header: t("anl012b.account") },
    {
      id: "native",
      header: t("anl012b.amount"),
      enableSorting: false,
      cell: ({ row }) => nativeAmount(row.original.native, locale),
    },
    {
      accessorKey: "value",
      header: `${t("anl012b.value")} (${doc.report_currency})`,
      cell: ({ row }) => plainAmount(row.original.value, locale),
    },
    {
      accessorKey: "asOf",
      header: t("anl012b.sourceDate"),
      cell: ({ row }) => date(row.original.asOf),
    },
  ];
  return (
    <section className="analysis-section">
      <h2 id={id}>{t("anl012b.cash")}</h2>
      {line?.tracked ? (
        <>
          <div className="analysis-headline-gain">
            <span>{t("anl012b.cashSubtotal")}</span>
            <MoneyFigure figure={line.figure} currency={doc.report_currency} />
          </div>
          <DataTable labelledBy={id} data={cashRows(doc)} columns={columns} />
        </>
      ) : (
        <p>{t("anl012d.notTracked")}</p>
      )}
    </section>
  );
}

function Coverage({
  doc,
  date,
  activities,
  lines,
}: {
  doc: TotalAnalysis;
  date: SourceDate;
  activities: Activities;
  lines: Line[];
}) {
  const { t } = useI18n();
  const id = useId();
  const { accounts, snapshotOnly } = sourceCoverage(doc, activities);
  const statuses = {
    complete: "anl012d.coverageComplete",
    partial: "anl012d.coveragePartial",
    unknown: "anl012d.coverageUnknown",
  } as const;
  const columns: ColumnDef<(typeof accounts)[number]>[] = [
    { accessorKey: "label", header: t("anl012b.account") },
    {
      id: "holds",
      header: t("anl012d.holds"),
      accessorFn: (row) =>
        row.classes.map((key) => t(classLabels[key])).join(", "),
    },
    {
      id: "snapshot",
      header: t("anl012d.snapshot"),
      enableSorting: false,
      cell: ({
        row: {
          original: { snapshot },
        },
      }) =>
        snapshot
          ? `${date(snapshot.observedAt)} · ${t(statuses[snapshot.status])}`
          : "—",
    },
    {
      accessorKey: "latestTransaction",
      header: t("anl012d.latestTransaction"),
      cell: ({ row }) => date(row.original.latestTransaction),
    },
    {
      id: "valued",
      header: t("anl012d.valued"),
      enableSorting: false,
      cell: ({ row: { original } }) =>
        t("anl012c.costKnownOf")
          .replace("{counted}", String(original.valued))
          .replace("{total}", String(original.holdings)),
    },
  ];
  return (
    <section className="analysis-section">
      <h2 id={id}>{t("anl012d.coverage")}</h2>
      <ul className="analysis-coverage-lines">
        {lines
          .filter((line) => line.tracked)
          .map((line) => (
            <li key={line.assetClass}>
              {t("anl012d.classValued")
                .replace("{class}", t(classLabels[line.assetClass]))
                .replace("{counted}", String(line.counted))
                .replace("{positions}", String(line.positions))}
            </li>
          ))}
      </ul>
      <DataTable labelledBy={id} data={accounts} columns={columns} />
      {snapshotOnly > 0 && (
        <p className="analysis-note">
          {t(
            snapshotOnly === 1
              ? "anl012d.snapshotOnlyOne"
              : "anl012d.snapshotOnly",
          ).replace("{n}", String(snapshotOnly))}
        </p>
      )}
    </section>
  );
}
