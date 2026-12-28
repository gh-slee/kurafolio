import { useRef, useState, type FormEvent } from "react";
import { Button } from "../components/ui/button";
import { useI18n, type Message } from "../lib/i18n";
import { type Theme, useTheme } from "../lib/theme";
import type { Locale } from "../lib/api";
import { mutate, V2Error, type Me } from "./api";
import { Alert, Field } from "./auth-pages";
import {
  changePasswordProblems,
  type CurrentPasswordProblem,
  type PasswordProblem,
} from "./identity";
import { InvitationManager } from "./invitations";
import {
  DISPLAY_CURRENCIES,
  timeZoneOptions,
  type PreferenceValues,
  type Preferences,
} from "./preferences";
import {
  useFocusReturn,
  usePreferences,
  useSavePreferences,
} from "./use-preferences";
import "./identity.css";
import "./settings.css";

type Draft = Pick<PreferenceValues, "time_zone" | "reporting_currency">;
type SaveKind = "save" | "language";
type Retry = { current: Preferences; values: PreferenceValues; kind: SaveKind };

const currentPasswordMessages: Record<CurrentPasswordProblem, Message> = {
  required: "wlP0011f.password.current.required",
  long: "wlP0011f.password.current.long",
  invalid: "wlP0011f.password.current.invalid",
};
const newPasswordMessages: Record<PasswordProblem, Message> = {
  short: "wlP0011b.password.short",
  long: "wlP0011b.password.long",
  invalid: "wlP0011b.password.invalid",
  mismatch: "wlP0011b.password.mismatch",
};

function currencyLabel(code: string, locale: Locale): string {
  try {
    if (typeof Intl.DisplayNames !== "function") return code;
    const name = new Intl.DisplayNames([locale], { type: "currency" }).of(code);
    return name && name !== code ? `${code} — ${name}` : code;
  } catch {
    return code;
  }
}

export function ProfilePage({
  me,
  onPasswordChanged,
}: {
  me: Me;
  onPasswordChanged: () => void;
}) {
  const { t, locale, setLocale } = useI18n();
  const { theme, setTheme } = useTheme();
  const preferences = usePreferences(me.user.id);
  const savePreferences = useSavePreferences(me.user.id);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [alertKey, setAlertKey] = useState<Message | null>(null);
  const [statusKey, setStatusKey] = useState<Message | null>(null);
  const [retry, setRetry] = useState<Retry | null>(null);
  const preferencesHeading = useRef<HTMLHeadingElement>(null);
  const preferencesForm = useRef<HTMLFormElement>(null);
  const languageSelect = useRef<HTMLSelectElement>(null);
  const saveButton = useRef<HTMLButtonElement>(null);
  const readRetry = useRef<HTMLButtonElement>(null);
  const saveRetry = useRef<HTMLButtonElement>(null);
  const rememberSaveFocus = useFocusReturn(savePreferences.isPending);
  const rememberReadFocus = useFocusReturn(preferences.isFetching);

  // The control the user is actually on when a save starts, so a pending save
  // that disables it returns focus there instead of to the trigger.
  function activePreferencesControl(fallback: HTMLElement | null) {
    const active = document.activeElement;
    if (
      active instanceof HTMLElement &&
      active !== preferencesForm.current &&
      preferencesForm.current?.contains(active)
    ) {
      return active;
    }
    return fallback;
  }

  const saved = preferences.data;
  const loading = !saved && preferences.isPending;
  const readError = !saved && preferences.isError;
  const readStatus =
    preferences.error instanceof V2Error ? preferences.error.status : 0;
  const values: Draft | null = saved
    ? (draft ?? {
        time_zone: saved.time_zone,
        reporting_currency: saved.reporting_currency,
      })
    : null;

  async function submitPreferences(
    current: Preferences,
    valuesToSend: PreferenceValues,
    kind: SaveKind,
  ) {
    setAlertKey(null);
    setStatusKey(null);
    setRetry(null);
    try {
      const result = await savePreferences.mutateAsync({
        current,
        values: valuesToSend,
      });
      if (result.kind === "conflict") {
        setDraft({
          time_zone: result.latest.time_zone,
          reporting_currency: result.latest.reporting_currency,
        });
        setLocale(result.latest.locale);
        setAlertKey("wlP0011f.preferences.conflict");
        return;
      }
      if (kind === "save") {
        setDraft({
          time_zone: result.value.time_zone,
          reporting_currency: result.value.reporting_currency,
        });
        setStatusKey("wlP0011f.preferences.saved");
      } else {
        setStatusKey("wlP0011f.preferences.languageSaved");
      }
    } catch (error) {
      if (
        error instanceof V2Error &&
        error.status === 422 &&
        error.code === "invalid_input"
      ) {
        setAlertKey("wlP0011f.preferences.invalid");
      } else {
        setAlertKey("wlP0011f.preferences.saveFailed");
        setRetry({ current, values: valuesToSend, kind });
      }
    }
  }

  function changeLanguage(value: Locale) {
    setLocale(value);
    setAlertKey(null);
    setStatusKey(null);
    setRetry(null);
    const current = preferences.data;
    if (!current) return;
    rememberSaveFocus(
      activePreferencesControl(languageSelect.current),
      preferencesHeading.current,
    );
    void submitPreferences(
      current,
      {
        locale: value,
        time_zone: current.time_zone,
        reporting_currency: current.reporting_currency,
      },
      "language",
    );
  }

  function saveForm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!preferences.data || !values) return;
    rememberSaveFocus(
      activePreferencesControl(saveButton.current),
      preferencesHeading.current,
    );
    void submitPreferences(
      preferences.data,
      {
        locale,
        time_zone: values.time_zone,
        reporting_currency: values.reporting_currency,
      },
      "save",
    );
  }

  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [repeatPassword, setRepeatPassword] = useState("");
  const [passwordProblems, setPasswordProblems] = useState<{
    current?: Message;
    next?: Message;
    repeat?: Message;
  }>({});
  const [passwordFailure, setPasswordFailure] = useState<Message | null>(null);
  const [passwordBusy, setPasswordBusy] = useState(false);
  const currentRef = useRef<HTMLInputElement>(null);
  const nextRef = useRef<HTMLInputElement>(null);
  const repeatRef = useRef<HTMLInputElement>(null);
  const passwordButton = useRef<HTMLButtonElement>(null);
  const passwordHeading = useRef<HTMLHeadingElement>(null);
  const passwordFocusTarget = useRef<HTMLElement | null>(null);
  const rememberPasswordFocus = useFocusReturn(
    passwordBusy,
    passwordFocusTarget,
  );

  async function submitPassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const issues = changePasswordProblems(
      currentPassword,
      newPassword,
      repeatPassword,
    );
    const problems = {
      current: issues.current
        ? currentPasswordMessages[issues.current]
        : undefined,
      next: issues.next ? newPasswordMessages[issues.next] : undefined,
      repeat: issues.repeat ? newPasswordMessages.mismatch : undefined,
    };
    setPasswordProblems(problems);
    setPasswordFailure(null);
    const first = (["current", "next", "repeat"] as const).find(
      (field) => problems[field],
    );
    if (first) {
      const refs = {
        current: currentRef,
        next: nextRef,
        repeat: repeatRef,
      };
      refs[first].current?.focus();
      return;
    }
    passwordFocusTarget.current = null;
    rememberPasswordFocus(passwordButton.current, passwordHeading.current);
    setPasswordBusy(true);
    try {
      await mutate("/auth/password", {
        current_password: currentPassword,
        new_password: newPassword,
      });
      setCurrentPassword("");
      setNewPassword("");
      setRepeatPassword("");
      setPasswordProblems({});
      onPasswordChanged();
    } catch (error) {
      if (
        error instanceof V2Error &&
        error.status === 401 &&
        error.code === "invalid_credentials"
      ) {
        passwordFocusTarget.current = currentRef.current;
        setPasswordProblems({ current: "wlP0011f.password.current.wrong" });
      } else if (
        error instanceof V2Error &&
        error.status === 429 &&
        error.code === "rate_limited"
      ) {
        setPasswordFailure("wlP0011b.rateLimited");
      } else {
        setPasswordFailure("wlP0011b.failed");
      }
      setPasswordBusy(false);
    }
  }

  return (
    <div className="v2-settings-page">
      <h1 tabIndex={-1}>{t("wlP0011a.profile")}</h1>

      <section
        className="v2-settings-section"
        aria-labelledby="profile-account-heading"
      >
        <h2 id="profile-account-heading">{t("wlP0011f.account.title")}</h2>
        <dl className="v2-settings-dl">
          <div>
            <dt>{t("wlP0011f.account.username")}</dt>
            <dd>{me.user.username}</dd>
          </div>
        </dl>
      </section>

      <section
        className="v2-settings-section"
        aria-labelledby="profile-preferences-heading"
      >
        <h2
          id="profile-preferences-heading"
          ref={preferencesHeading}
          tabIndex={-1}
        >
          {t("wlP0011f.preferences.title")}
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
                rememberReadFocus(
                  readRetry.current,
                  preferencesHeading.current,
                );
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
            <form
              ref={preferencesForm}
              className="v2-settings-form"
              onSubmit={saveForm}
              noValidate
            >
              <div className="v2-settings-grid">
                <label htmlFor="profile-language">
                  {t("language")}
                  <select
                    ref={languageSelect}
                    id="profile-language"
                    value={loading ? "" : locale}
                    disabled={loading || savePreferences.isPending}
                    onChange={(event) =>
                      changeLanguage(event.target.value as Locale)
                    }
                  >
                    {!loading && (
                      <>
                        <option value="en-CA">English</option>
                        <option value="zh-TW">繁體中文</option>
                        <option value="zh-CN">简体中文</option>
                      </>
                    )}
                  </select>
                </label>
                <label htmlFor="profile-time-zone">
                  {t("wlP0011f.preferences.timeZone")}
                  <select
                    id="profile-time-zone"
                    value={loading ? "" : (values?.time_zone ?? "")}
                    disabled={loading || savePreferences.isPending}
                    onChange={(event) => {
                      setDraft({
                        time_zone: event.target.value,
                        reporting_currency: values?.reporting_currency ?? "",
                      });
                      setRetry(null);
                    }}
                  >
                    {!loading &&
                      timeZoneOptions(saved?.time_zone).map((zone) => (
                        <option key={zone} value={zone}>
                          {zone}
                        </option>
                      ))}
                  </select>
                </label>
                <label htmlFor="profile-currency">
                  {t("wlP0011f.preferences.currency")}
                  <select
                    id="profile-currency"
                    value={loading ? "" : (values?.reporting_currency ?? "")}
                    disabled={loading || savePreferences.isPending}
                    onChange={(event) => {
                      setDraft({
                        time_zone: values?.time_zone ?? "",
                        reporting_currency: event.target.value,
                      });
                      setRetry(null);
                    }}
                  >
                    {!loading &&
                      DISPLAY_CURRENCIES.map((code) => (
                        <option key={code} value={code}>
                          {currencyLabel(code, locale)}
                        </option>
                      ))}
                  </select>
                </label>
              </div>
              <Button
                ref={saveButton}
                type="submit"
                disabled={loading || savePreferences.isPending}
              >
                {t("wlP0011f.preferences.save")}
              </Button>
            </form>
            {saved?.revision === 0 && (
              <p className="muted">{t("wlP0011f.preferences.defaults")}</p>
            )}
            {alertKey && (
              <div className="v2-settings-feedback">
                <Alert message={t(alertKey)} />
                {retry && (
                  <Button
                    ref={saveRetry}
                    variant="secondary"
                    type="button"
                    onClick={() => {
                      rememberSaveFocus(
                        saveRetry.current,
                        preferencesHeading.current,
                      );
                      void submitPreferences(
                        retry.current,
                        retry.values,
                        retry.kind,
                      );
                    }}
                  >
                    {t("retry")}
                  </Button>
                )}
              </div>
            )}
            {statusKey && (
              <p role="status" className="v2-settings-status">
                {t(statusKey)}
              </p>
            )}
          </>
        )}
      </section>

      <section
        className="v2-settings-section"
        aria-labelledby="profile-appearance-heading"
      >
        <h2 id="profile-appearance-heading">{t("appearance")}</h2>
        <label htmlFor="profile-theme">
          {t("appearance")}
          <select
            id="profile-theme"
            value={theme}
            onChange={(event) => setTheme(event.target.value as Theme)}
          >
            <option value="system">{t("themeSystem")}</option>
            <option value="light">{t("themeLight")}</option>
            <option value="dark">{t("themeDark")}</option>
          </select>
        </label>
        <p className="muted v2-settings-hint">
          {t("wlP0011f.appearance.hint")}
        </p>
      </section>

      <section
        className="v2-settings-section"
        aria-labelledby="profile-password-heading"
      >
        <h2 id="profile-password-heading" ref={passwordHeading} tabIndex={-1}>
          {t("wlP0011f.password.title")}
        </h2>
        {passwordFailure && <Alert message={t(passwordFailure)} />}
        <form className="v2-settings-form" onSubmit={submitPassword} noValidate>
          <Field
            ref={currentRef}
            id="profile-current-password"
            label={t("wlP0011f.password.current")}
            error={passwordProblems.current && t(passwordProblems.current)}
            name="current_password"
            type="password"
            autoComplete="current-password"
            required
            disabled={passwordBusy}
            value={currentPassword}
            onChange={(event) => setCurrentPassword(event.target.value)}
          />
          <Field
            ref={nextRef}
            id="profile-new-password"
            label={t("wlP0011f.password.new")}
            hint={t("wlP0011f.password.rule")}
            error={passwordProblems.next && t(passwordProblems.next)}
            name="new_password"
            type="password"
            autoComplete="new-password"
            required
            disabled={passwordBusy}
            value={newPassword}
            onChange={(event) => setNewPassword(event.target.value)}
          />
          <Field
            ref={repeatRef}
            id="profile-repeat-password"
            label={t("wlP0011f.password.repeat")}
            error={passwordProblems.repeat && t(passwordProblems.repeat)}
            name="repeat_password"
            type="password"
            autoComplete="new-password"
            required
            disabled={passwordBusy}
            value={repeatPassword}
            onChange={(event) => setRepeatPassword(event.target.value)}
          />
          <Button ref={passwordButton} type="submit" disabled={passwordBusy}>
            {passwordBusy ? t("loading") : t("wlP0011f.password.submit")}
          </Button>
        </form>
        <p className="muted v2-auth-note">{t("wlP0011b.login.forgot")}</p>
      </section>

      {me.user.role === "instance_admin" && (
        <InvitationManager userId={me.user.id} />
      )}
    </div>
  );
}
