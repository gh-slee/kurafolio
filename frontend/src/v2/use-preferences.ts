import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  preferencesKey,
  readPreferences,
  writePreferences,
  type PreferenceValues,
  type Preferences,
} from "./preferences";

// Shares one cache entry with the analysis toolbar so every page sees the same
// revision and values.
export function usePreferences(userId: string) {
  return useQuery({
    queryKey: preferencesKey(userId),
    queryFn: ({ signal }) => readPreferences(signal),
    retry: false,
  });
}

export function useSavePreferences(userId: string) {
  const client = useQueryClient();
  const key = preferencesKey(userId);
  return useMutation({
    mutationFn: ({
      current,
      values,
    }: {
      current: Preferences;
      values: PreferenceValues;
    }) => writePreferences(current, values),
    onSuccess: (result) => {
      client.setQueryData(
        key,
        result.kind === "saved" ? result.value : result.latest,
      );
    },
  });
}

/**
 * Restore keyboard focus after a pending operation settles when focus dropped
 * to the body. The source control is preferred; a disconnected source falls
 * back to a stable target such as the section heading.
 */
export function useFocusReturn(busy: boolean) {
  const intent = useRef<{
    source: HTMLElement | null;
    fallback: HTMLElement | null;
  } | null>(null);
  const wasBusy = useRef(false);

  useEffect(() => {
    if (busy) {
      wasBusy.current = true;
      return;
    }
    if (!wasBusy.current) return;
    wasBusy.current = false;
    const pending = intent.current;
    intent.current = null;
    if (!pending) return;
    const active = document.activeElement;
    if (active !== document.body && active !== null) return;
    const source = pending.source;
    if (
      source &&
      source.isConnected &&
      !("disabled" in source && (source as HTMLButtonElement).disabled)
    ) {
      source.focus();
    } else if (pending.fallback?.isConnected) {
      pending.fallback.focus();
    }
  }, [busy]);

  return (source: HTMLElement | null, fallback: HTMLElement | null) => {
    intent.current = { source, fallback };
  };
}
