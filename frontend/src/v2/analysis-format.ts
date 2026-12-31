import Decimal from "decimal.js";
import type { Locale } from "../lib/api";

export type AnalysisCurrency =
  | "CAD"
  | "USD"
  | "TWD"
  | "EUR"
  | "GBP"
  | "JPY"
  | "AUD"
  | "CHF"
  | "HKD"
  | "SGD"
  | "CNY"
  | "KRW";
export const ANALYSIS_CURRENCIES: readonly AnalysisCurrency[] = [
  "CAD",
  "USD",
  "TWD",
];
// Match the analysis calculator's working precision for sums and ratios.
export const AnalysisDecimal = Decimal.clone({ precision: 120 });

export function plainAmount(
  value: string | null | undefined,
  locale: Locale,
): string {
  if (value == null) return "—";
  try {
    const fixed = new AnalysisDecimal(value).toFixed(2);
    const negative = fixed.startsWith("-");
    const [whole, fraction] = fixed.replace(/^-/, "").split(".");
    return `${negative ? "−" : ""}${BigInt(whole).toLocaleString(locale)}.${fraction}`;
  } catch {
    return "—";
  }
}

export function nativeAmount(
  money: { amount: string; currency: string } | null,
  locale: Locale,
): string {
  const digits = plainAmount(money?.amount, locale);
  return money && digits !== "—" ? `${digits} ${money.currency}` : digits;
}

export function share(
  part: string | null,
  whole: string | null,
): string | null {
  if (part == null || whole == null) return null;
  const denominator = new AnalysisDecimal(whole);
  return denominator.isZero()
    ? null
    : new AnalysisDecimal(part).times(100).div(denominator).toFixed(2);
}

export type SourceTime =
  | { kind: "date"; token: string; sortKey: number }
  | { kind: "instant"; token: string; sortKey: number }
  | { kind: "other"; token: string };

const civilDate = /^\d{4}-\d{2}-\d{2}$/;
const instant =
  /^(\d{4}-\d{2}-\d{2})[T ]((?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,6})?)(?:Z|([+-](?:[01]\d|2[0-3]):[0-5]\d)(?::([0-5]\d)(?:\.(\d{1,6}))?)?)$/;

export function sourceTime(token: string): SourceTime {
  const match = instant.exec(token);
  const date = match?.[1] ?? token;
  if (civilDate.test(date)) {
    const day = new Date(`${date}T00:00:00Z`);
    if (
      Number.isFinite(day.valueOf()) &&
      day.toISOString().slice(0, 10) === date
    ) {
      if (!match) return { kind: "date", token, sortKey: day.valueOf() };
      const [, , time, signedOffset, seconds, fraction] = match;
      const offset = signedOffset ?? "Z";
      const parsed = Date.parse(`${date}T${time}${offset}`);
      if (Number.isFinite(parsed)) {
        const offsetTail = seconds
          ? Number(`${seconds}.${fraction ?? "0"}`) * 1000
          : 0;
        const submillisecond =
          (Number(`0.${time.split(".")[1] ?? "0"}`) * 1000) % 1;
        const sortKey =
          parsed +
          submillisecond -
          (offset.startsWith("-") ? -offsetTail : offsetTail);
        return { kind: "instant", token, sortKey };
      }
    }
  }
  return { kind: "other", token };
}

export function formatSourceTime(
  token: string,
  locale: Locale,
  zone: string,
): string {
  const time = sourceTime(token);
  if (time.kind === "other") return token;
  if (time.kind === "date") {
    return new Intl.DateTimeFormat(locale, {
      dateStyle: "medium",
      timeZone: "UTC",
    }).format(time.sortKey);
  }
  // Intl does not allow timeZoneName to be combined with dateStyle or timeStyle.
  const format = (timeZone: string) =>
    new Intl.DateTimeFormat(locale, {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
      timeZone,
      timeZoneName: "short",
    }).format(time.sortKey);
  try {
    return format(zone);
  } catch (error) {
    // Server and browser timezone databases may have different IANA aliases.
    if (!(error instanceof RangeError)) throw error;
    return format("UTC");
  }
}

export function newestSourceTime(tokens: string[]): string | null {
  let newest: Exclude<SourceTime, { kind: "other" }> | null = null;
  for (const token of tokens) {
    const time = sourceTime(token);
    if (
      time.kind !== "other" &&
      (newest == null || time.sortKey > newest.sortKey)
    )
      newest = time;
  }
  return newest?.token ?? null;
}

/**
 * Exactly eight decimal places, no trimming, U+2212 for a negative; null or
 * invalid gives "—". "0.030" gives "0.03000000".
 */
export function btcQuantity(value: string | null | undefined): string {
  if (value == null) return "—";
  try {
    const fixed = new AnalysisDecimal(value).toFixed(8);
    return fixed.startsWith("-") ? `−${fixed.slice(1)}` : fixed;
  } catch {
    return "—";
  }
}
