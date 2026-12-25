import { useRef } from "react";
import { ExternalLink } from "lucide-react";
import { Link } from "react-router-dom";
import { Button } from "../components/ui/button";
import { useI18n, type Message } from "../lib/i18n";
import { V2Error, type Me } from "./api";
import { useFocusReturn, usePreferences } from "./use-preferences";
import "./settings.css";

const DOCS_BASE = "https://github.com/gh-slee/kurafolio/blob/main/docs/";
export const OPERATOR_DOCS = {
  install: `${DOCS_BASE}web-v2-identity.md#operator-setup`,
  backup: `${DOCS_BASE}web-v2-identity.md#backups-restore-and-rollback`,
  dataService: `${DOCS_BASE}web-v2-imports.md#explicit-0004-installation`,
} as const;

const operatorLinks: { href: string; label: Message }[] = [
  { href: OPERATOR_DOCS.install, label: "wlP0011f.settings.operator.install" },
  { href: OPERATOR_DOCS.backup, label: "wlP0011f.settings.operator.backup" },
  {
    href: OPERATOR_DOCS.dataService,
    label: "wlP0011f.settings.operator.dataService",
  },
];

export function AppSettingsPage({ me }: { me: Me }) {
  const { t } = useI18n();
  const preferences = usePreferences(me.user.id);
  const reportingHeading = useRef<HTMLHeadingElement>(null);
  const readRetry = useRef<HTMLButtonElement>(null);
  const rememberReadFocus = useFocusReturn(preferences.isFetching);
  const saved = preferences.data;
  const loading = !saved && preferences.isPending;
  const readError = !saved && preferences.isError;
  const readStatus =
    preferences.error instanceof V2Error ? preferences.error.status : 0;

  return (
    <div className="v2-settings-page">
      <h1 tabIndex={-1}>{t("wlP0011a.settings")}</h1>

      <section
        className="v2-settings-section"
        aria-labelledby="settings-reporting-heading"
      >
        <h2
          id="settings-reporting-heading"
          ref={reportingHeading}
          tabIndex={-1}
        >
          {t("wlP0011f.settings.reporting.title")}
        </h2>
        {readError ? (
          <div className="v2-settings-error">
            <p role="alert" className="error">
              {t(
                readStatus === 404
                  ? "wlP0011f.preferences.unavailable"
                  : "wlP0011f.preferences.loadFailed",
              )}
            </p>
            <Button
              ref={readRetry}
              variant="secondary"
              type="button"
              onClick={() => {
                rememberReadFocus(readRetry.current, reportingHeading.current);
                void preferences.refetch();
              }}
            >
              {t("retry")}
            </Button>
          </div>
        ) : (
          <>
            {loading && (
              <p role="status" className="v2-settings-status">
                {t("wlP0011f.preferences.loading")}
              </p>
            )}
            <dl className="v2-settings-dl">
              <div>
                <dt>{t("wlP0011f.preferences.currency")}</dt>
                <dd>
                  {loading
                    ? t("wlP0011f.preferences.loading")
                    : saved?.reporting_currency}
                </dd>
              </div>
              <div>
                <dt>{t("wlP0011f.preferences.timeZone")}</dt>
                <dd>
                  {loading
                    ? t("wlP0011f.preferences.loading")
                    : saved?.time_zone}
                </dd>
              </div>
            </dl>
            {!loading && saved?.revision === 0 && (
              <p className="muted">{t("wlP0011f.preferences.defaults")}</p>
            )}
          </>
        )}
        <Link to="/app/profile">{t("wlP0011f.settings.editInProfile")}</Link>
      </section>

      <section
        className="v2-settings-section"
        aria-labelledby="settings-data-heading"
      >
        <h2 id="settings-data-heading">{t("wlP0011f.settings.data.title")}</h2>
        <ul className="v2-settings-links">
          <li>
            <Link to="/app/sources">{t("wlP0011a.sources")}</Link>
            <p className="muted">{t("wlP0011f.settings.sourcesHint")}</p>
          </li>
          <li>
            <Link to="/app/import">{t("wlP0011a.import")}</Link>
            <p className="muted">{t("wlP0011f.settings.importsHint")}</p>
          </li>
        </ul>
      </section>

      {me.user.role === "instance_admin" && (
        <section
          className="v2-settings-section v2-settings-operator"
          aria-labelledby="settings-operator-heading"
        >
          <h2 id="settings-operator-heading">
            {t("wlP0011f.settings.operator.title")}
          </h2>
          <p>{t("wlP0011f.settings.operator.intro")}</p>
          <ul className="v2-settings-links">
            {operatorLinks.map(({ href, label }) => (
              <li key={href}>
                <a href={href} target="_blank" rel="noreferrer">
                  {t(label)}
                  <ExternalLink size={14} aria-hidden="true" />
                  <span className="sr-only">{t("wlP0011c.newTab")}</span>
                </a>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
