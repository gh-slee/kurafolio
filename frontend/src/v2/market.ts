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
