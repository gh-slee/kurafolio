import type { Locale } from "../lib/api";
import { ANALYSIS_CURRENCIES, type AnalysisCurrency } from "./analysis-format";
import { mutate, read, V2Error } from "./api";

export type Preferences = {
  locale: Locale;
  time_zone: string;
  reporting_currency: string;
  revision: number;
};
export const preferencesKey = (userId: string) =>
  ["v2", userId, "preferences"] as const;

export function readPreferences(signal?: AbortSignal): Promise<Preferences> {
  return read("/me/preferences", signal);
}

export function analysisCurrency(
  p: Preferences | undefined,
  failed: boolean,
): {
  currency: AnalysisCurrency;
  note: "unsupported" | "unavailable" | null;
} {
  if (failed) return { currency: "CAD", note: "unavailable" };
  if (!p) return { currency: "CAD", note: null };
  const supported = ANALYSIS_CURRENCIES.find(
    (code) => code === p.reporting_currency,
  );
  return supported
    ? { currency: supported, note: null }
    : { currency: "CAD", note: "unsupported" };
}

export async function saveReportingCurrency(
  current: Preferences,
  currency: AnalysisCurrency,
  io: {
    read: typeof readPreferences;
    put: (body: unknown) => Promise<Preferences>;
  } = {
    read: readPreferences,
    put: (body) => mutate("/me/preferences", body, "PUT"),
  },
): Promise<Preferences> {
  const put = (p: Preferences) =>
    io.put({
      locale: p.locale,
      time_zone: p.time_zone,
      reporting_currency: currency,
      expected_revision: p.revision,
    });
  try {
    return await put(current);
  } catch (error) {
    if (
      !(error instanceof V2Error) ||
      error.status !== 409 ||
      error.code !== "revision_conflict"
    )
      throw error;
    const latest = await io.read();
    return latest.reporting_currency === currency ? latest : put(latest);
  }
}

// Mirrors DISPLAY_CURRENCIES in src/kurafolio/market/currencies.py in the same
// order. The server stays authoritative; a 422 is shown as a form message.
export const DISPLAY_CURRENCIES = [
  "CAD",
  "USD",
  "TWD",
  "EUR",
  "GBP",
  "JPY",
  "AUD",
  "CHF",
  "HKD",
  "SGD",
  "CNY",
  "KRW",
] as const;

export type PreferenceValues = Pick<
  Preferences,
  "locale" | "time_zone" | "reporting_currency"
>;

/**
 * Save the three preferences once. A stale revision is reported back with the
 * latest server values; it is never resent here.
 */
export async function writePreferences(
  current: Preferences,
  values: PreferenceValues,
  io: {
    read: typeof readPreferences;
    put: (body: unknown) => Promise<Preferences>;
  } = {
    read: readPreferences,
    put: (body) => mutate("/me/preferences", body, "PUT"),
  },
): Promise<
  | { kind: "saved"; value: Preferences }
  | { kind: "conflict"; latest: Preferences }
> {
  try {
    const value = await io.put({
      ...values,
      expected_revision: current.revision,
    });
    return { kind: "saved", value };
  } catch (error) {
    if (
      !(error instanceof V2Error) ||
      error.status !== 409 ||
      error.code !== "revision_conflict"
    )
      throw error;
    return { kind: "conflict", latest: await io.read() };
  }
}

/** Time zones offered by the browser, always including UTC and the saved value. */
export function timeZoneOptions(saved?: string): string[] {
  const intl = Intl as typeof Intl & {
    supportedValuesOf?: (key: string) => string[];
  };
  let zones: string[] = [];
  if (typeof intl.supportedValuesOf === "function") {
    try {
      zones = intl.supportedValuesOf("timeZone");
    } catch {
      zones = [];
    }
  }
  const rest = [...new Set([...zones, ...(saved ? [saved] : [])])]
    .filter((zone) => zone !== "UTC")
    .sort();
  return ["UTC", ...rest];
}
