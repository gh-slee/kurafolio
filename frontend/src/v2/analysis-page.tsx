import { useRef, useState } from "react";
import {
  keepPreviousData,
  useMutation,
  useQuery,
  useQueryClient,
  type UseQueryResult,
} from "@tanstack/react-query";
import { type AnalysisCurrency, formatSourceTime } from "./analysis-format";
import { AnalysisToolbar } from "./analysis-toolbar";
import { toolbarState } from "./analysis-toolbar-model";
import { type Me, read, V2Error } from "./api";
import { Button } from "../components/ui/button";
import type { CryptoAnalysis } from "./crypto-model";
import type { TotalAnalysis } from "./investments-model";
import { hasCryptoRows } from "./total-model";
import { useI18n } from "../lib/i18n";
import {
  analysisCurrency,
  preferencesKey,
  readPreferences,
  saveReportingCurrency,
} from "./preferences";

type SourceDate = (token: string | null) => string;
type AnalysisDocuments = { crypto: CryptoAnalysis; total: TotalAnalysis };
const analysisReadOptions = {
  staleTime: 60_000,
  refetchOnWindowFocus: false,
  retry: false,
} as const;

export function useAnalysisDocument<S extends keyof AnalysisDocuments>(
  me: Me,
  scope: S,
  sourceTimes: (doc: AnalysisDocuments[S]) => string[],
  options?: { alsoRefetch?: () => void },
) {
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
  const analysis: UseQueryResult<AnalysisDocuments[S]> = useQuery({
    queryKey: ["v2", me.user.id, me.portfolio.id, "analysis", scope, currency],
    queryFn: ({ signal }) =>
      read<AnalysisDocuments[S]>(
        `/analysis/${scope}?currency=${currency}`,
        signal,
      ),
    enabled: preferences.isSuccess || preferences.isError,
    placeholderData: keepPreviousData,
    ...analysisReadOptions,
  });

  // placeholderData only covers a pending request, so a failed switch to a new
  // currency would otherwise drop the values the user was reading. Keep the last
  // good document for this user and portfolio and show it with the stale alert.
  const key = `${me.user.id}:${me.portfolio.id}`;
  const lastGood = useRef<{ scope: string; doc: AnalysisDocuments[S] } | null>(
    null,
  );
  if (analysis.data) lastGood.current = { scope: key, doc: analysis.data };
  const doc =
    analysis.data ??
    (lastGood.current?.scope === key ? lastGood.current.doc : undefined);
  const timeZone = preferences.data?.time_zone ?? "UTC";
  const date: SourceDate = (token) =>
    token == null ? "—" : formatSourceTime(token, locale, timeZone);
  const display = doc && sourceTimes(doc);
  const state = toolbarState({
    hasData: !!doc,
    fetching: analysis.isFetching,
    failed: analysis.isError,
    valuationTime: doc?.valuation_time ?? null,
    sourceTimes: display ?? [],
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
    void analysis.refetch();
    options?.alsoRefetch?.();
  };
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
  const errorCode =
    analysis.error instanceof V2Error ? analysis.error.code : null;
  return {
    currency,
    doc,
    analysis,
    toolbar,
    date,
    errorCode,
    failed: analysis.isError,
    refresh,
    timeZone,
  };
}

export function useTotalAnalysis(me: Me) {
  const client = useQueryClient();
  const analysis = useAnalysisDocument(
    me,
    "total",
    (doc) => doc.observations.map((item) => item.observed_at),
    {
      alsoRefetch: () =>
        void client.refetchQueries({ queryKey: cryptoKey, type: "active" }),
    },
  );
  const { currency, doc } = analysis;
  const cryptoKey = [
    "v2",
    me.user.id,
    me.portfolio.id,
    "analysis",
    "crypto",
    currency,
  ];
  const enabled = doc != null && hasCryptoRows(doc);
  const crypto = useQuery({
    queryKey: cryptoKey,
    queryFn: ({ signal }) =>
      read<CryptoAnalysis>(`/analysis/crypto?currency=${currency}`, signal),
    enabled,
    ...analysisReadOptions,
  });
  const activities =
    !enabled || crypto.isError
      ? null
      : (crypto.data?.crypto.activities ?? null);
  return { ...analysis, activities };
}
