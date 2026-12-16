import { amount } from "../lib/format";
import { useI18n } from "../lib/i18n";
import { Button } from "../components/ui/button";
import { useTotalAnalysis } from "./analysis-page";
import type { Me } from "./api";
import { reasonMessage } from "./investments-model";
import { homeSummary, totalPageState } from "./total-model";
import { classLabels, TotalEmpty, TotalError } from "./total";
import "./analysis.css";

export function HomePage({ me }: { me: Me }) {
  const { t, locale } = useI18n();
  const { doc, activities, date, failed, errorCode, analysis, refresh } =
    useTotalAnalysis(me);
  const state = doc && totalPageState(doc);
  const summary = doc && homeSummary(doc, activities);
  return (
    <div className="investments-page analysis-home">
      <h1 tabIndex={-1}>{t("wlP0011a.home")}</h1>
      {doc && summary && state === "content" ? (
        <>
          <div className="analysis-section analysis-home-value">
            <p>{t("anl012d.trackedValue")}</p>
            <div className="analysis-headline-value">
              <span className="analysis-number">
                {amount(summary.value.amount, doc.report_currency, locale)}
              </span>
            </div>
          </div>
          <dl className="analysis-home-split">
            {summary.split.map(({ assetClass, figure, tracked }) => (
              <div key={assetClass}>
                <dt>{t(classLabels[assetClass])}</dt>
                <dd>
                  {tracked
                    ? amount(figure.amount, doc.report_currency, locale)
                    : t("anl012d.notTracked")}
                </dd>
              </div>
            ))}
          </dl>
          <div className="analysis-freshness">
            <span>
              {t("anl012d.sourceUpdated").replace(
                "{time}",
                date(summary.sourceTime),
              )}
            </span>
            <span>
              {t("anl012b.lastChecked").replace(
                "{time}",
                date(summary.checked),
              )}
            </span>
          </div>
          {failed ? (
            <p role="alert" className="analysis-feedback">
              {t("anl012b.refreshFailed")}
            </p>
          ) : (
            summary.status && (
              <details className="analysis-status">
                <summary>
                  {t(
                    summary.status.kind === "partial"
                      ? "anl012b.partial"
                      : "anl012d.estimate",
                  )}
                </summary>
                <ul>
                  {summary.status.reasons.map((reason) => (
                    <li key={reason}>{t(reasonMessage(reason))}</li>
                  ))}
                </ul>
              </details>
            )
          )}
          <div className="analysis-home-action">
            <Button
              type="button"
              disabled={analysis.isFetching}
              onClick={refresh}
            >
              {t(failed ? "anl012b.retryRefresh" : "anl012b.refresh")}
            </Button>
          </div>
        </>
      ) : state === "empty" || state === "noHoldings" ? (
        <TotalEmpty state={state} />
      ) : failed ? (
        <TotalError errorCode={errorCode} refresh={refresh} />
      ) : (
        <>
          <div
            aria-busy="true"
            aria-label={t("loading")}
            className="analysis-placeholder analysis-placeholder-value"
          />
          <div
            aria-busy="true"
            aria-label={t("loading")}
            className="analysis-placeholder"
          />
        </>
      )}
    </div>
  );
}
