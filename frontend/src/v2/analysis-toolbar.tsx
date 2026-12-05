import type { ReactNode } from "react";
import { Button } from "../components/ui/button";
import { useI18n } from "../lib/i18n";
import { ANALYSIS_CURRENCIES, type AnalysisCurrency } from "./analysis-format";
import type { ToolbarState } from "./analysis-toolbar-model";

export function AnalysisToolbar({
  currency,
  onCurrency,
  currencyDisabled,
  currencyNote,
  saveError,
  state,
  onRefresh,
  download,
}: {
  currency: AnalysisCurrency;
  onCurrency: (c: AnalysisCurrency) => void;
  currencyDisabled: boolean;
  currencyNote: ReactNode | null;
  saveError: ReactNode | null;
  state: ToolbarState;
  onRefresh: () => void;
  download?: ReactNode;
}) {
  const { t } = useI18n();
  return (
    <div className="analysis-toolbar">
      <div className="analysis-controls">
        <label>
          {t("anl012b.reportingCurrency")}
          <select
            value={currency}
            disabled={currencyDisabled}
            onChange={(event) => {
              const selected = ANALYSIS_CURRENCIES.find(
                (code) => code === event.target.value,
              );
              if (selected) onCurrency(selected);
            }}
          >
            {ANALYSIS_CURRENCIES.map((code) => (
              <option key={code}>{code}</option>
            ))}
          </select>
        </label>
        <Button
          variant="secondary"
          type="button"
          onClick={onRefresh}
          disabled={state.kind === "loading" || state.kind === "updating"}
        >
          {t("anl012b.refresh")}
        </Button>
        {download}
      </div>
      {state.kind !== "loading" && (
        <div
          className="analysis-freshness"
          role={state.kind === "updating" ? "status" : undefined}
        >
          {state.asOf && (
            <span>{t("anl012b.asOf").replace("{time}", state.asOf)}</span>
          )}
          <span>
            {t("anl012b.lastChecked").replace("{time}", state.lastChecked)}
          </span>
          {state.kind === "updating" && (
            <strong>{t("anl012b.updating")}</strong>
          )}
        </div>
      )}
      {currencyNote && <p className="analysis-freshness">{currencyNote}</p>}
      {saveError}
      {state.kind === "stale" && (
        <div className="analysis-feedback">
          <p role="alert">{t("anl012b.refreshFailed")}</p>
          <Button variant="secondary" type="button" onClick={onRefresh}>
            {t("anl012b.retryRefresh")}
          </Button>
        </div>
      )}
    </div>
  );
}
