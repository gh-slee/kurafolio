import { newestSourceTime } from "./analysis-format";

export type ToolbarInput = {
  hasData: boolean;
  fetching: boolean;
  failed: boolean;
  valuationTime: string | null;
  sourceTimes: string[];
  marketAsOf?: string | null;
  marketChecked?: string | null;
};
type Freshness = { asOf: string | null; lastChecked: string };
export type ToolbarState =
  | { kind: "loading" }
  | ({ kind: "ready" } & Freshness)
  | ({ kind: "updating" } & Freshness)
  | ({ kind: "stale" } & Freshness);

export function toolbarState(input: ToolbarInput): ToolbarState {
  if (!input.hasData || input.valuationTime == null) return { kind: "loading" };
  return {
    kind: input.fetching ? "updating" : input.failed ? "stale" : "ready",
    asOf: input.marketAsOf ?? newestSourceTime(input.sourceTimes),
    lastChecked: input.marketChecked ?? input.valuationTime,
  };
}
