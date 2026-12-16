import { useId, useMemo, useState } from "react";
import type { ColumnDef } from "@tanstack/react-table";
import { Link } from "react-router-dom";
import { Chart } from "../components/chart";
import { DataTable } from "../components/data-table";
import { Button } from "../components/ui/button";
import { amount } from "../lib/format";
import { useI18n, type Message } from "../lib/i18n";
import {
  btcQuantity,
  formatSourceTime,
  nativeAmount,
  plainAmount,
} from "./analysis-format";
import { useAnalysisDocument } from "./analysis-page";
import type { Me } from "./api";
import {
  breakdownBy,
  cryptoFigures,
  cryptoHoldings,
  cryptoPageState,
  cumulativeQuantity,
  type CryptoAnalysis,
  type CryptoHolding,
  excludedCounts,
  type ExcludedCode,
  filterCryptoHoldings,
  type MonthRow,
  monthlyAcquisitions,
} from "./crypto-model";
import { FigureStatus, MoneyFigure, ValueHistory } from "./investments";
import type { Reason } from "./investments-model";
import { PageEmpty, PageError } from "./page-state";
import "./analysis.css";

type SourceDate = (token: string | null) => string;

const sectionLabels = [
  "anl012b.history",
  "anl012b.keyFigures",
  "anl012c.breakdown",
  "anl012c.cumulative",
  "anl012c.monthly",
] as const satisfies readonly Message[];

const networkLabels: Record<string, Message> = {
  bitcoin: "anl012c.networkBitcoin",
  liquid: "anl012c.networkLiquid",
};

const excludedMessage = (code: ExcludedCode, count: number): Message =>
  `anl012c.excluded.${code}${count === 1 ? ".one" : ""}` as Message;

const percent = (value: string | null) => (value == null ? "—" : `${value}%`);

export function CryptoPage({ me }: { me: Me }) {
  const { t } = useI18n();
  const { doc, toolbar, date, errorCode, failed, refresh, timeZone } =
    useAnalysisDocument(me, "crypto", (data) =>
      data.rows
        .map((row) => row.value_as_of)
        .filter((token): token is string => token != null),
    );
  const page = doc && cryptoPageState(doc);
  return (
    <div className="investments-page">
      <h1 tabIndex={-1}>{t("wlP0011a.crypto")}</h1>
      <p className="analysis-scope">{t("anl012c.scope")}</p>
      {doc ? (
        page === "content" ? (
          <>
            {toolbar}
            <CryptoFigures doc={doc} date={date} timeZone={timeZone} />
          </>
        ) : (
          <PageEmpty
            message={t(
              page === "empty" ? "anl012c.noData" : "anl012c.snapshotsOnly",
            )}
            action={
              <Button asChild>
                <Link to={page === "empty" ? "/app/sources" : "/app/import"}>
                  {t(
                    page === "empty"
                      ? "wlP0011a.enableSource"
                      : "anl012b.importFile",
                  )}
                </Link>
              </Button>
            }
          />
        )
      ) : failed ? (
        <PageError
          message={t(
            errorCode === "instance_not_ready"
              ? "anl012b.instanceNotReady"
              : errorCode === "analysis_unavailable"
                ? "anl012b.analysisUnavailable"
                : "anl012c.analysisFailed",
          )}
          onRetry={refresh}
        />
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

function CryptoFigures({
  doc,
  date,
  timeZone,
}: {
  doc: CryptoAnalysis;
  date: SourceDate;
  timeZone: string;
}) {
  const { locale, t } = useI18n();
  const figures = cryptoFigures(doc);
  const currency = doc.report_currency;
  const excluded = excludedCounts(doc);
  const price = figures.quote.price;
  const priceText =
    price == null
      ? "—"
      : price.currency === "USD"
        ? amount(price.amount, "USD", locale)
        : nativeAmount(price, locale);
  return (
    <>
      <div className="analysis-headline">
        <p>{t("anl012c.estimatedValue")}</p>
        <div className="analysis-headline-value">
          <MoneyFigure figure={figures.value} currency={currency} />
        </div>
        <div className="analysis-headline-gain">
          <span>{t("anl012b.gain")}</span>
          <MoneyFigure figure={figures.gain} currency={currency} />
          {figures.gainPercent != null && (
            <span className="analysis-number">
              ({percent(figures.gainPercent)})
            </span>
          )}
        </div>
      </div>
      <ValueHistory points={[]} currency={currency} />
      <section className="analysis-section">
        <h2>{t("anl012b.keyFigures")}</h2>
        <dl className="analysis-key-figures">
          <div>
            <dt>{t("anl012c.purchased")}</dt>
            <dd>
              <span className="analysis-number">
                {figures.purchased == null
                  ? "—"
                  : `${btcQuantity(figures.purchased)} BTC`}
              </span>
              {figures.purchased == null && (
                <small>{t("anl012c.noBtcPurchases")}</small>
              )}
              {figures.net != null && (
                <small>
                  {t("anl012c.afterSales").replace(
                    "{quantity}",
                    btcQuantity(figures.net),
                  )}
                </small>
              )}
              {doc.crypto.sales_counted && figures.net == null && (
                <small>
                  {t("anl012c.afterSales").replace("{quantity}", "—")}{" "}
                  <FigureStatus
                    label="anl012b.unavailable"
                    reasons={figures.value.reasons}
                  />
                </small>
              )}
            </dd>
          </div>
          <div>
            <dt>{t("anl012c.spending")}</dt>
            <dd>
              <MoneyFigure figure={figures.spending} currency={currency} />
              <small>
                {t("anl012c.costCoverage")
                  .replace("{counted}", String(figures.spending.counted))
                  .replace("{total}", String(figures.spending.total))}
              </small>
            </dd>
          </div>
          <div>
            <dt>{t("anl012c.rate")}</dt>
            <dd>
              {figures.rate ? (
                <span className="analysis-number">
                  {t("anl012c.perBtc").replace(
                    "{amount}",
                    nativeAmount(figures.rate, locale),
                  )}
                </span>
              ) : (
                <>
                  <span className="analysis-number">—</span>
                  <FigureStatus
                    label="anl012b.unavailable"
                    reasons={figures.rateReasons}
                  />
                </>
              )}
            </dd>
          </div>
          <div>
            <dt>{t("anl012c.quote")}</dt>
            <dd>
              <span className="analysis-number">{priceText}</span>
              {figures.quote.asOf ? (
                <small>
                  {t("anl012c.quoteTime").replace(
                    "{time}",
                    date(figures.quote.asOf),
                  )}
                </small>
              ) : (
                <small>{t("anl012b.unavailable")}</small>
              )}
            </dd>
          </div>
          <div>
            <dt>{t("anl012c.lastPurchase")}</dt>
            <dd>{date(figures.lastPurchase)}</dd>
          </div>
        </dl>
        {doc.crypto.sales_counted && (
          <p className="analysis-note">{t("anl012c.salesCounted")}</p>
        )}
        {excluded.length > 0 && (
          <details className="analysis-status">
            <summary>{t("anl012c.notCounted")}</summary>
            <ul>
              {excluded.map(({ code, count }) => (
                <li key={code}>
                  {t(excludedMessage(code, count)).replace(
                    "{n}",
                    String(count),
                  )}
                </li>
              ))}
            </ul>
          </details>
        )}
      </section>
      <Breakdown doc={doc} date={date} />
      <Cumulative doc={doc} timeZone={timeZone} />
      <Monthly doc={doc} timeZone={timeZone} />
    </>
  );
}

function ValueGroup({
  by,
  doc,
}: {
  by: "source" | "network";
  doc: CryptoAnalysis;
}) {
  const { locale, t } = useI18n();
  const titleId = useId();
  const data = breakdownBy(doc, by);
  const rows = data.groups.map((group) => ({
    ...group,
    label:
      by === "network"
        ? group.key === ""
          ? "—"
          : networkLabels[group.key]
            ? t(networkLabels[group.key])
            : group.key
        : group.label,
  }));
  const title = t(
    by === "source" ? "anl012c.bySource" : "anl012c.byNetwork",
  ).replace("{code}", doc.report_currency);
  const columns: ColumnDef<(typeof rows)[number]>[] = [
    { accessorKey: "label", header: t("anl012b.group") },
    {
      accessorKey: "amount",
      header: `${t("anl012b.value")} (${doc.report_currency})`,
      cell: ({ row }) => plainAmount(row.original.amount, locale),
    },
    {
      accessorKey: "share",
      header: t("anl012b.share"),
      cell: ({ row }) => percent(row.original.share),
    },
  ];
  return (
    <div className="analysis-allocation-group">
      <h3 id={titleId}>{title}</h3>
      <div className="analysis-chart-table">
        {rows.length > 0 && (
          <Chart
            title={title}
            labels={rows.map((row) => row.label)}
            values={rows.map((row) => row.amount)}
            currency={doc.report_currency}
          />
        )}
        <DataTable labelledBy={titleId} data={rows} columns={columns} />
      </div>
    </div>
  );
}

function Breakdown({ doc, date }: { doc: CryptoAnalysis; date: SourceDate }) {
  const { locale, t } = useI18n();
  const titleId = useId();
  const [query, setQuery] = useState("");
  const rows = useMemo(() => cryptoHoldings(doc), [doc]);
  const data = breakdownBy(doc, "source");
  const columns: ColumnDef<CryptoHolding>[] = [
    { accessorKey: "source", header: t("anl012c.source") },
    {
      accessorKey: "network",
      header: t("anl012c.network"),
      cell: ({ row }) => {
        const network = row.original.network;
        return network == null || network === ""
          ? "—"
          : networkLabels[network]
            ? t(networkLabels[network])
            : network;
      },
    },
    {
      accessorKey: "symbol",
      header: t("anl012c.asset"),
      cell: ({ row }) => (
        <>
          {row.original.symbol}
          {row.original.btcEquivalent && row.original.symbol !== "BTC" && (
            <> · {t("anl012c.btcEquivalent")}</>
          )}
        </>
      ),
    },
    {
      accessorKey: "quantity",
      header: t("anl012b.quantity"),
      cell: ({ row }) =>
        row.original.quantity == null
          ? "—"
          : `${btcQuantity(row.original.quantity)} ${row.original.symbol}`,
    },
    ...(["value", "cost", "gain"] as const).map((key) => ({
      accessorKey: key,
      header: `${t(`anl012b.${key}`)} (${doc.report_currency})`,
      cell: ({ row }: { row: { original: CryptoHolding } }) =>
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
              : original.basis === "quote"
                ? "anl012b.fromQuote"
                : original.basis === "source_reported"
                  ? "anl012b.fromSource"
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
      <h2>{t("anl012c.breakdown")}</h2>
      {data.unvalued > 0 && (
        <p className="analysis-note">
          {t(
            data.unvalued === 1 ? "anl012b.oneUnvalued" : "anl012b.unvalued",
          ).replace("{n}", String(data.unvalued))}
        </p>
      )}
      <ValueGroup by="source" doc={doc} />
      <ValueGroup by="network" doc={doc} />
      <div className="analysis-holding">
        <h3 id={titleId}>{t("anl012c.holdings")}</h3>
        <div className="analysis-controls analysis-holding-filters">
          <label>
            {t("anl012c.search")}
            <input
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </label>
        </div>
        <DataTable
          labelledBy={titleId}
          data={filterCryptoHoldings(rows, query)}
          columns={columns}
        />
      </div>
    </section>
  );
}

function Cumulative({
  doc,
  timeZone,
}: {
  doc: CryptoAnalysis;
  timeZone: string;
}) {
  const { locale, t } = useI18n();
  const titleId = useId();
  const { points, undated } = useMemo(
    () => cumulativeQuantity(doc, timeZone),
    [doc, timeZone],
  );
  const labels = points.map((point) =>
    formatSourceTime(point.day, locale, "UTC"),
  );
  const title = t("anl012c.cumulativeTitle");
  const columns: ColumnDef<{ date: string; total: string }>[] = [
    { accessorKey: "date", header: t("anl012c.date"), enableSorting: false },
    {
      accessorKey: "total",
      header: t("anl012c.quantityBtc"),
      enableSorting: false,
      cell: ({ row }) => btcQuantity(row.original.total),
    },
  ];
  return (
    <section className="analysis-section">
      <h2 id={titleId}>{t("anl012c.cumulative")}</h2>
      {points.length === 0 ? (
        <p className="analysis-history-empty">
          {t("anl012c.noPurchasesDated")}
        </p>
      ) : (
        <>
          <Chart
            title={title}
            labels={labels}
            values={points.map((point) => point.total)}
            line
            categoryAxis
            formatValue={(value) => `${btcQuantity(value)} BTC`}
          />
          <DataTable
            labelledBy={titleId}
            data={points.map((point, index) => ({
              date: labels[index],
              total: point.total,
            }))}
            columns={columns}
          />
        </>
      )}
      {doc.crypto.sales_counted && (
        <p className="analysis-note">{t("anl012c.cumulativeNoSales")}</p>
      )}
      {undated > 0 && (
        <p className="analysis-note">
          {t(undated === 1 ? "anl012c.undated.one" : "anl012c.undated").replace(
            "{n}",
            String(undated),
          )}
        </p>
      )}
    </section>
  );
}

function monthLabel(month: string | null, locale: string, fallback: string) {
  if (month == null) return fallback;
  return new Intl.DateTimeFormat(locale, {
    year: "numeric",
    month: "short",
    timeZone: "UTC",
  }).format(new Date(`${month}-01T00:00:00Z`));
}

function Monthly({ doc, timeZone }: { doc: CryptoAnalysis; timeZone: string }) {
  const { locale, t } = useI18n();
  const titleId = useId();
  const rows = useMemo(
    () => monthlyAcquisitions(doc, timeZone),
    [doc, timeZone],
  );
  const monthly = rows.map((row) => ({
    ...row,
    month: monthLabel(row.month, locale, t("anl012c.undatedMonth")),
    spendText:
      row.spend.length > 0
        ? row.spend.map((entry) => nativeAmount(entry, locale)).join(" + ")
        : "—",
  }));
  const columns: ColumnDef<(typeof monthly)[number]>[] = [
    { accessorKey: "month", header: t("anl012c.month") },
    {
      accessorKey: "bought",
      header: t("anl012c.bought"),
      cell: ({ row }) => btcQuantity(row.original.bought),
    },
    ...(doc.crypto.sales_counted
      ? [
          {
            accessorKey: "sold",
            header: t("anl012c.sold"),
            cell: ({ row }: { row: { original: MonthRow } }) =>
              btcQuantity(row.original.sold),
          } satisfies ColumnDef<(typeof monthly)[number]>,
        ]
      : []),
    {
      accessorKey: "spendText",
      header: t("anl012c.spend"),
      enableSorting: false,
    },
    {
      id: "purchases",
      header: t("anl012c.purchasesWithCost"),
      cell: ({ row }) =>
        t("anl012c.costKnownOf")
          .replace("{counted}", String(row.original.costKnown))
          .replace("{total}", String(row.original.purchases)),
    },
    {
      id: "rate",
      header: t("anl012c.rateColumn"),
      cell: ({ row }) =>
        row.original.rate ? (
          t("anl012c.perBtc").replace(
            "{amount}",
            nativeAmount(row.original.rate, locale),
          )
        ) : (
          <>
            <span className="analysis-number">—</span>
            <FigureStatus
              label="anl012b.unavailable"
              reasons={row.original.rateReasons as Reason[]}
            />
          </>
        ),
    },
  ];
  return (
    <section className="analysis-section">
      <h2 id={titleId}>{t("anl012c.monthly")}</h2>
      <DataTable labelledBy={titleId} data={monthly} columns={columns} />
    </section>
  );
}
