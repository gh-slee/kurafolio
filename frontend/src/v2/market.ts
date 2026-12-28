import { mutate, read } from "./api";
import type { components } from "./market-schema";

export type MarketStatus = components["schemas"]["MarketStatus"];
export type MarketRefresh = components["schemas"]["MarketRefresh"];

export const marketStatusKey = (userId: string) =>
  ["v2", userId, "market", "status"] as const;

export function readMarketStatus(signal?: AbortSignal): Promise<MarketStatus> {
  return read<MarketStatus>("/market/status", signal);
}

export function requestMarketRefresh(): Promise<MarketRefresh> {
  return mutate<MarketRefresh>("/market/refresh", {});
}

function newestTimestamp(values: (string | null)[]): string | null {
  let newest: string | null = null;
  let newestTime = -Infinity;
  for (const value of values) {
    if (value == null) continue;
    const time = Date.parse(value);
    if (Number.isFinite(time) && time > newestTime) {
      newest = value;
      newestTime = time;
    }
  }
  return newest;
}

export function marketToolbarTimes(
  status: Pick<MarketStatus, "listings"> | undefined,
): { asOf: string | null; checkedAt: string | null } {
  const securities = (status?.listings ?? []).filter(
    (item) => item.kind === "security",
  );
  return {
    asOf: newestTimestamp(securities.map((item) => item.as_of)),
    checkedAt: newestTimestamp(securities.map((item) => item.checked_at)),
  };
}
