import { useEffect, useId, useMemo, useRef, useState } from "react";
import {
  keepPreviousData,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import { Link } from "react-router-dom";
import { Chart } from "../components/chart";
import { DataTable } from "../components/data-table";
import { Button } from "../components/ui/button";
import { amount, quantity } from "../lib/format";
import { useI18n, type Message } from "../lib/i18n";
import {
  type AnalysisCurrency,
  formatSourceTime,
  nativeAmount,
  plainAmount,
} from "./analysis-format";
import { AnalysisToolbar } from "./analysis-toolbar";
import { toolbarState } from "./analysis-toolbar-model";
import { type Me, read, V2Error } from "./api";
import {
  marketStatusKey,
  marketToolbarTimes,
  readMarketStatus,
  requestMarketRefresh,
} from "./market";
import {
  allocation,
  type AllocationBy,
  cashRows,
  figureValue,
  filterHoldings,
  headline,
  historyAxis,
  type Holding,
  holdingRows,
  keyFigures,
  pageState,
  reasonMessage,
  type Reason,
  type SecuritiesAnalysis,
} from "./investments-model";
import { PageEmpty, PageError } from "./page-state";
import {
  analysisCurrency,
  preferencesKey,
  readPreferences,
  saveReportingCurrency,
} from "./preferences";
import "./analysis.css";

const sectionLabels = [
  "anl012b.history",
  "anl012b.keyFigures",
  "anl012b.allocation",
  "anl012b.holdings",
  "anl012b.cash",
] as const satisfies readonly Message[];

type SourceDate = (token: string | null) => string;
const percent = (value: string | null) => (value == null ? "—" : `${value}%`);

export function InvestmentsPage({ me }: { me: Me }) {
  const { locale, t } = useI18n();
  const client = useQueryClient();
  const prefKey = preferencesKey(me.user.id);
  const preferences = useQuery({
    queryKey: prefKey,
    queryFn: ({ signal }) => readPreferences(signal),
    retry: false,
  });
  const preference = analysisCurrency(preferences.data, preferences.isError);
  const [selection, setSelection] = useState<AnalysisCurrency | null>(null);
  const currency = selection ?? preference.currency;
  const save = useMutation({
    mutationFn: async (chosen: AnalysisCurrency) => {
      const current = preferences.data ?? (await readPreferences());
      return saveReportingCurrency(current, chosen);
    },
    onSuccess: (saved) => {
      client.setQueryData(prefKey, saved);
      setSelection(null);
    },
  });
  const analysis = useQuery({
    queryKey: [
      "v2",
      me.user.id,
      me.portfolio.id,
      "analysis",
      "securities",
      currency,
    ],
    queryFn: ({ signal }) =>
      read<SecuritiesAnalysis>(
        `/analysis/securities?currency=${currency}`,
        signal,
      ),
    enabled: preferences.isSuccess || preferences.isError,
    placeholderData: keepPreviousData,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    retry: false,
  });
  const market = useQuery({
    queryKey: marketStatusKey(me.user.id),
    queryFn: ({ signal }) => readMarketStatus(signal),
    staleTime: 60_000,
    retry: false,
  });
  const [marketRefresh, setMarketRefresh] = useState<
    "idle" | "updating" | "stale"
  >("idle");
  const pollTimer = useRef<number | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      if (pollTimer.current != null) window.clearTimeout(pollTimer.current);
    };
  }, []);

  // placeholderData only covers a pending request, so a failed switch to a new
  // currency would otherwise drop the values the user was reading. Keep the last
  // good document for this user and portfolio and show it with the stale alert.
  const scope = `${me.user.id}:${me.portfolio.id}`;
  const lastGood = useRef<{ scope: string; doc: SecuritiesAnalysis } | null>(
    null,
  );
  if (analysis.data) lastGood.current = { scope, doc: analysis.data };
  const doc =
    analysis.data ??
    (lastGood.current?.scope === scope ? lastGood.current.doc : undefined);
  const date: SourceDate = (token) =>
    token == null
      ? "—"
      : formatSourceTime(token, locale, preferences.data?.time_zone ?? "UTC");
  const marketTimes = marketToolbarTimes(market.data);
  const state = toolbarState({
    hasData: !!doc,
    fetching: analysis.isFetching || marketRefresh === "updating",
    failed: analysis.isError || marketRefresh === "stale",
    valuationTime: doc?.valuation_time ?? null,
    sourceTimes: doc?.observations.map((row) => row.observed_at) ?? [],
    marketAsOf: marketTimes.asOf,
    marketChecked: marketTimes.checkedAt,
  });
  const displayState =
    state.kind === "loading"
      ? state
      : {
          ...state,
          asOf: state.asOf == null ? null : date(state.asOf),
          lastChecked: date(state.lastChecked),
        };
  const refresh = () => {
    if (pollTimer.current != null) {
      window.clearTimeout(pollTimer.current);
      pollTimer.current = null;
    }
    if (market.isError || !market.data?.refresh_available) {
      setMarketRefresh("idle");
      void analysis.refetch();
      return;
    }
    setMarketRefresh("updating");
    void (async () => {
      try {
        const result = await requestMarketRefresh();
        if (result.outcome === "recent" || result.outcome === "unavailable") {
          await Promise.all([analysis.refetch(), market.refetch()]);
          if (alive.current) setMarketRefresh("idle");
          return;
        }
        if (result.round == null) throw new Error("missing round");
        const target = BigInt(result.round);
        const deadline = Date.now() + 60_000;
        await new Promise<void>((resolve, reject) => {
          const poll = async () => {
            if (!alive.current) return;
            if (Date.now() >= deadline) {
              reject(new Error("refresh timeout"));
              return;
            }
            try {
              const status = await readMarketStatus();
              if (!alive.current) return;
              client.setQueryData(marketStatusKey(me.user.id), status);
              if (BigInt(status.completed_round) >= target) {
                resolve();
                return;
              }
            } catch (error) {
              reject(error);
              return;
            }
            if (Date.now() >= deadline) {
              reject(new Error("refresh timeout"));
              return;
            }
            pollTimer.current = window.setTimeout(
              () => void poll(),
              Math.min(2000, Math.max(0, deadline - Date.now())),
            );
          };
          void poll();
        });
        await Promise.all([analysis.refetch(), market.refetch()]);
        if (alive.current) setMarketRefresh("idle");
      } catch {
        if (alive.current) setMarketRefresh("stale");
      }
    })();
  };
  const page = doc && pageState(doc);
  const error = analysis.error instanceof V2Error ? analysis.error.code : null;
  const toolbar = (
    <AnalysisToolbar
      currency={currency}
      currencyDisabled={state.kind === "loading" || save.isPending}
      onCurrency={(chosen) => {
        setSelection(chosen);
        save.mutate(chosen);
      }}
      currencyNote={
        selection != null
          ? null
          : preference.note === "unsupported"
            ? t("anl012b.unsupportedCurrency").replace(
                "{code}",
                preferences.data?.reporting_currency ?? "CAD",
              )
            : preference.note === "unavailable"
              ? t("anl012b.preferencesUnavailable")
              : null
      }
      saveError={
        save.isError && (
          <div className="analysis-feedback">
            <p role="alert">
              {t("anl012b.currencySaveFailed").replace("{code}", currency)}
            </p>
            <Button
              variant="secondary"
              type="button"
              onClick={() => save.mutate(currency)}
            >
              {t("anl012b.tryAgain")}
            </Button>
          </div>
        )
      }
      state={displayState}
      onRefresh={refresh}
    />
  );

  return (
    <div className="investments-page">
      <h1 tabIndex={-1}>{t("wlP0011a.investments")}</h1>
      {doc ? (
        page === "content" ? (
          <>
            {toolbar}
            <InvestmentFigures doc={doc} date={date} />
          </>
        ) : (
          <PageEmpty
            message={t(
              page === "empty" ? "anl012b.noData" : "anl012b.noHoldings",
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
      ) : analysis.isError ? (
        <PageError
          message={t(
            error === "instance_not_ready"
              ? "anl012b.instanceNotReady"
              : error === "analysis_unavailable"
                ? "anl012b.analysisUnavailable"
                : "anl012b.analysisFailed",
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

export function FigureStatus({
  label,
  reasons,
  timestamp,
}: {
  label: Message;
  reasons: Reason[];
  timestamp?: string;
}) {
  const { t } = useI18n();
  if (!reasons.length && timestamp == null) return null;
  return (
    <details className="analysis-status">
      <summary>{t(label)}</summary>
      {timestamp != null && (
        <p>{t("anl012b.asOf").replace("{time}", timestamp)}</p>
      )}
      {reasons.length > 0 && (
        <ul>
          {reasons.map((code) => (
            <li key={code}>{t(reasonMessage(code))}</li>
          ))}
        </ul>
      )}
    </details>
  );
}

export function MoneyFigure({
  figure,
  currency,
}: {
  figure: ReturnType<typeof figureValue>;
  currency: AnalysisCurrency;
}) {
  const { locale } = useI18n();
  return (
    <>
      <span className="analysis-number">
        {amount(figure.amount, currency, locale)}
      </span>
      <FigureStatus
        label={figure.partial ? "anl012b.partial" : "anl012b.unavailable"}
        reasons={figure.reasons}
      />
    </>
  );
}

function InvestmentFigures({
  doc,
  date,
}: {
  doc: SecuritiesAnalysis;
  date: SourceDate;
}) {
  const { t } = useI18n();
  const summary = headline(doc);
  const figures = keyFigures(doc);
  const currency = doc.report_currency;
  return (
    <>
      <div className="analysis-headline">
        <p>{t("anl012b.securitiesValue")}</p>
        <div className="analysis-headline-value">
          <MoneyFigure figure={summary.value} currency={currency} />
        </div>
        <div className="analysis-headline-gain">
          <span>{t("anl012b.gain")}</span>
          <MoneyFigure figure={summary.gain} currency={currency} />
          {summary.gainPercent != null && (
            <span className="analysis-number">
              ({percent(summary.gainPercent)})
            </span>
          )}
        </div>
      </div>
      <ValueHistory points={[]} currency={currency} />
      <section className="analysis-section">
        <h2>{t("anl012b.keyFigures")}</h2>
        <dl className="analysis-key-figures">
          {(["cost", "gain"] as const).map((key) => (
            <div key={key}>
              <dt>{t(key === "cost" ? "anl012b.cost" : "anl012b.gain")}</dt>
              <dd>
                <MoneyFigure figure={figures[key]} currency={currency} />
                {figures[key].counts != null && (
                  <small>
                    {t("anl012b.counts")
                      .replace("{counted}", String(figures[key].counts.counted))
                      .replace(
                        "{positions}",
                        String(figures[key].counts.positions),
                      )}
                  </small>
                )}
              </dd>
            </div>
          ))}
          <div>
            <dt>{t("anl012b.accounts")}</dt>
            <dd className="analysis-number">{figures.accounts}</dd>
          </div>
          <div>
            <dt>{t("anl012b.lastSourceDate")}</dt>
            <dd>{date(figures.lastSourceDate)}</dd>
          </div>
        </dl>
      </section>
      <Allocations doc={doc} />
      <Holdings doc={doc} date={date} />
      <Cash doc={doc} date={date} />
    </>
  );
}

function Holdings({
  doc,
  date,
}: {
  doc: SecuritiesAnalysis;
  date: SourceDate;
}) {
  const { locale, t } = useI18n();
  const titleId = useId();
  const [query, setQuery] = useState("");
  const [accountId, setAccountId] = useState("");
  const [currency, setCurrency] = useState("");
  const rows = useMemo(() => holdingRows(doc), [doc]);
  const accounts = [
    ...new Map(rows.map((row) => [row.accountId, row.account])),
  ];
  const currencies = [
    ...new Set(
      rows.flatMap((row) => (row.currency == null ? [] : [row.currency])),
    ),
  ].sort();
  const columns: ColumnDef<Holding>[] = [
    { accessorKey: "holding", header: t("anl012b.holding") },
    { accessorKey: "account", header: t("anl012b.account") },
    {
      accessorKey: "quantity",
      header: t("anl012b.quantity"),
      cell: ({ row }) => quantity(row.original.quantity),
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
      cell: ({ row }: { row: { original: Holding } }) =>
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
      <h2 id={titleId}>{t("anl012b.holdings")}</h2>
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
            {accounts.map(([id, label]) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label>
          {t("anl012b.nativeCurrency")}
          <select
            value={currency}
            onChange={(event) => setCurrency(event.target.value)}
          >
            <option value="">{t("anl012b.allCurrencies")}</option>
            {currencies.map((code) => (
              <option key={code}>{code}</option>
            ))}
          </select>
        </label>
      </div>
      <DataTable
        labelledBy={titleId}
        data={filterHoldings(rows, { query, accountId, currency })}
        columns={columns}
      />
    </section>
  );
}

function Cash({ doc, date }: { doc: SecuritiesAnalysis; date: SourceDate }) {
  const { t, locale } = useI18n();
  const id = useId();
  type CashRow = ReturnType<typeof cashRows>[number];
  const columns: ColumnDef<CashRow>[] = [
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
  const line = doc.lines.find((item) => item.asset_class === "cash");
  return (
    <section className="analysis-section">
      <h2 id={id}>{t("anl012b.cash")}</h2>
      {line && (
        <div className="analysis-headline-gain">
          <span>{t("anl012b.cashSubtotal")}</span>
          <MoneyFigure
            figure={figureValue(line.value)}
            currency={doc.report_currency}
          />
        </div>
      )}
      <DataTable labelledBy={id} data={cashRows(doc)} columns={columns} />
    </section>
  );
}

const allocationLabels = {
  account: "anl012b.allocationAccount",
  class: "anl012b.allocationClass",
  currency: "anl012b.allocationCurrency",
} as const satisfies Record<AllocationBy, Message>;

function Allocations({ doc }: { doc: SecuritiesAnalysis }) {
  const { t } = useI18n();
  const parts = useMemo(
    () => ({
      account: allocation(doc, "account"),
      class: allocation(doc, "class"),
      currency: allocation(doc, "currency"),
    }),
    [doc],
  );
  const unvalued = parts.account.unvalued;
  return (
    <section className="analysis-section">
      <h2>{t("anl012b.allocation")}</h2>
      {unvalued > 0 && (
        <p className="analysis-note">
          {t(
            unvalued === 1 ? "anl012b.oneUnvalued" : "anl012b.unvalued",
          ).replace("{n}", String(unvalued))}
        </p>
      )}
      {(["account", "class", "currency"] as const).map((by) => (
        <AllocationGroup
          key={by}
          by={by}
          data={parts[by].groups}
          currency={doc.report_currency}
        />
      ))}
    </section>
  );
}

function AllocationGroup({
  by,
  data,
  currency,
}: {
  by: AllocationBy;
  data: ReturnType<typeof allocation>["groups"];
  currency: AnalysisCurrency;
}) {
  const { locale, t } = useI18n();
  const id = useId();
  const title = t(allocationLabels[by]).replace("{code}", currency);
  const rows = data.map((group) => ({
    ...group,
    label:
      by !== "class"
        ? group.label
        : group.label === "securities"
          ? t("anl012b.securities")
          : t("anl012b.cashClass"),
  }));
  const columns: ColumnDef<(typeof rows)[number]>[] = [
    { accessorKey: "label", header: t("anl012b.group") },
    {
      accessorKey: "amount",
      header: `${t("anl012b.value")} (${currency})`,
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
      <h3 id={id}>{title}</h3>
      <div className="analysis-chart-table">
        {rows.length > 0 && (
          <Chart
            title={title}
            labels={rows.map((row) => row.label)}
            values={rows.map((row) => row.amount)}
            currency={currency}
          />
        )}
        <DataTable labelledBy={id} data={rows} columns={columns} />
      </div>
    </div>
  );
}

export function ValueHistory({
  points,
  currency,
}: {
  points: { date: string; value: string | null }[];
  currency: AnalysisCurrency;
}) {
  const { t, locale } = useI18n();
  const titleId = useId();
  const title = t("anl012b.history");
  const datedValues = new Map(points.map((point) => [point.date, point.value]));
  const values = [...datedValues]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([, value]) => value);
  const labels = historyAxis(points, locale);
  const columns: ColumnDef<{ date: string; value: string | null }>[] = [
    {
      accessorKey: "date",
      header: t("anl012b.sourceDate"),
      enableSorting: false,
    },
    {
      accessorKey: "value",
      header: `${t("anl012b.value")} (${currency})`,
      cell: ({ row }) => plainAmount(row.original.value, locale),
    },
  ];
  return (
    <section className="analysis-section">
      <h2 id={titleId}>{title}</h2>
      {points.length === 0 ? (
        <p className="analysis-history-empty">{t("anl012b.noHistory")}</p>
      ) : (
        <>
          <Chart
            title={title}
            labels={labels}
            values={values}
            line
            categoryAxis
            currency={currency}
          />
          <DataTable
            labelledBy={titleId}
            data={labels.map((date, index) => ({ date, value: values[index] }))}
            columns={columns}
          />
        </>
      )}
    </section>
  );
}
