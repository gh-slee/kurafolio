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
