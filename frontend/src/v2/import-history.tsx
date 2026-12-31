import { useId, useRef, useState } from "react";
import {
  useInfiniteQuery,
  useQueryClient,
  type InfiniteData,
} from "@tanstack/react-query";
import * as Dialog from "@radix-ui/react-dialog";
import { Button } from "../components/ui/button";
import { useI18n, type Message } from "../lib/i18n";
import { formatSourceTime } from "./analysis-format";
import { mutate, read, V2Error, type Me } from "./api";
import { requestId } from "./identity";
import {
  importFailure,
  isExpired,
  isFinal,
  type Failure,
  type FailureAction,
  type SetList,
  type SetResult,
  type SetState,
} from "./imports-model";
import { FailureNotice, requestFailure } from "./import-review";
import { retryable } from "./sources-model";
import type { CatalogItem, SourceConnection } from "./sources-model";

const STATE_KEYS: Record<SetState, Message> = {
  RECEIVING: "app011j.state.RECEIVING",
  NORMALIZING: "app011j.state.NORMALIZING",
  RECONCILING: "app011j.state.RECONCILING",
  NEEDS_MAPPING: "app011j.state.NEEDS_MAPPING",
  CONFLICT: "app011j.state.CONFLICT",
  READY: "app011j.state.READY",
  COMMITTED: "app011j.state.COMMITTED",
  REJECTED: "app011j.state.REJECTED",
  CANCELLED: "app011j.state.CANCELLED",
  EXPIRED: "app011j.state.EXPIRED",
};

export function ImportHistory({
  me,
  catalog,
  connections,
  zone,
  onOpen,
  onSetUpdated,
}: {
  me: Me;
  catalog: CatalogItem[];
  connections: SourceConnection[];
  zone: string;
  onOpen: (setId: string) => void;
  onSetUpdated?: (result: SetResult) => void;
}) {
  const { locale, t } = useI18n();
  const client = useQueryClient();
  const headingId = useId();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const openerRef = useRef<HTMLElement | null>(null);
  const cancelAttempt = useRef<{
    row: SetResult;
    body: { operation_id: string; expected_set_revision: string };
  } | null>(null);
  const [confirmRow, setConfirmRow] = useState<SetResult | null>(null);
  const [cancelBusy, setCancelBusy] = useState(false);
  const [cancelError, setCancelError] = useState<Failure | null>(null);
  const [notice, setNotice] = useState<Message | null>(null);
  const queryKey = ["v2", me.user.id, me.portfolio.id, "imports"];

  const history = useInfiniteQuery({
    queryKey,
    queryFn: ({ pageParam, signal }) => {
      const base = "/import-sets?limit=20";
      return read<SetList>(
        pageParam ? `${base}&cursor=${encodeURIComponent(pageParam)}` : base,
        signal,
      );
    },
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    retry: false,
  });

  function updateRow(result: SetResult) {
    client.setQueryData<InfiniteData<SetList, string | null>>(
      ["v2", me.user.id, me.portfolio.id, "imports"],
      (old) =>
        old
          ? {
              ...old,
              pages: old.pages.map((page) => ({
                ...page,
                items: page.items.map((item) =>
                  item.id === result.id ? result : item,
                ),
              })),
            }
          : old,
    );
    onSetUpdated?.(result);
  }

  function sourceText(row: SetResult): string {
    const labels = new Set<string>();
    for (const member of row.members) {
      const connection = connections.find(
        (item) => item.id === member.connection_id,
      );
      const source = connection
        ? catalog.find((item) => item.plugin_id === connection.plugin_id)
        : undefined;
      if (!connection || !source) {
        labels.add(t("app011j.history.unknownSource"));
      } else {
        labels.add(`${source.display_name} · ${connection.display_label}`);
      }
    }
    return [...labels].join(", ") || t("app011j.history.unknownSource");
  }

  function outcome(row: SetResult, now: number): Message {
    if (isExpired(row, now)) return "app011j.state.EXPIRED";
    return STATE_KEYS[row.state] ?? "app011j.error.general";
  }

  function openCancel(row: SetResult) {
    if (cancelBusy) return;
    openerRef.current = document.activeElement as HTMLElement | null;
    resetNotice();
    setConfirmRow(row);
  }
  function resetNotice() {
    setNotice(null);
    setCancelError(null);
  }

  async function cancelRow(row: SetResult) {
    if (cancelBusy) return;
    const body =
      cancelAttempt.current?.row.id === row.id
        ? cancelAttempt.current.body
        : {
            operation_id: requestId(),
            expected_set_revision: row.revision,
          };
    cancelAttempt.current = { row, body };
    setCancelBusy(true);
    setNotice(null);
    setCancelError(null);
    try {
      const result = await mutate<SetResult>(
        `/import-sets/${row.id}/cancel`,
        body,
        "POST",
      );
      cancelAttempt.current = null;
      setCancelBusy(false);
      setConfirmRow(null);
      updateRow(result);
      setNotice(
        result.state === "COMMITTED"
          ? "app011j.history.alreadySaved"
          : "app011j.history.cancelled",
      );
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      setCancelBusy(false);
      setConfirmRow(null);
      if (error instanceof V2Error && error.code === "import_stale") {
        cancelAttempt.current = null;
        try {
          const latest = await read<SetResult>(`/import-sets/${row.id}`);
          updateRow(latest);
          setNotice(
            latest.state === "COMMITTED"
              ? "app011j.history.alreadySaved"
              : "app011j.history.stale",
          );
        } catch (readError) {
          const failure = requestFailure(readError, "confirm");
          if (failure) setCancelError(failure);
        }
        return;
      }
      if (
        error instanceof V2Error &&
        error.code === "import_operation_conflict"
      ) {
        cancelAttempt.current = null;
        try {
          const latest = await read<SetResult>(`/import-sets/${row.id}`);
          updateRow(latest);
          setNotice(
            latest.state === "COMMITTED"
              ? "app011j.history.alreadySaved"
              : "app011j.history.stale",
          );
        } catch (readError) {
          const failure = requestFailure(readError, "confirm");
          if (failure) setCancelError(failure);
        }
        return;
      }
      if (retryable(error)) {
        setCancelError({
          message: "app011j.history.uncertain",
          action: "retry",
        });
        return;
      }
      if (error instanceof V2Error) {
        const failure = importFailure(error.code, "confirm");
        if (failure.action !== "retry" && failure.action !== "wait")
          cancelAttempt.current = null;
        setCancelError(failure);
      } else {
        setCancelError({
          message: "app011j.history.uncertain",
          action: "retry",
        });
      }
    }
  }

  function cancelAction(action: FailureAction) {
    if (action === "retry" || action === "wait") {
      const attempt = cancelAttempt.current;
      if (attempt) void cancelRow(attempt.row);
    } else if (action === "file" || action === "restart") {
      cancelAttempt.current = null;
      setCancelError(null);
    }
  }

  const items = history.data?.pages.flatMap((page) => page.items) ?? [];
  const now = Date.now();

  return (
    <section
      className="v2-imports-history"
      id="import-history"
      aria-labelledby={headingId}
    >
      <h2 id={headingId} ref={headingRef} tabIndex={-1}>
        {t("app011j.history.title")}
      </h2>
      <p role="status" className="v2-imports-done">
        {notice ? t(notice) : ""}
      </p>
      {cancelError && (
        <FailureNotice failure={cancelError} onAction={cancelAction} />
      )}
      {history.isPending ? (
        <p className="muted">{t("loading")}</p>
      ) : history.isError && !history.data ? (
        history.error instanceof V2Error && history.error.status === 404 ? (
          <p className="v2-imports-history-empty">
            {t("app011j.history.unavailable")}
          </p>
        ) : (
          <FailureNotice
            failure={{
              message: "app011j.history.loadFailed",
              action: "retry",
            }}
            onAction={() => void history.refetch()}
          />
        )
      ) : items.length === 0 ? (
        <p className="v2-imports-history-empty">{t("app011j.history.empty")}</p>
      ) : (
        <>
          <div className="table-scroll">
            <table aria-labelledby={headingId}>
              <thead>
                <tr>
                  <th scope="col">{t("app011j.history.source")}</th>
                  <th scope="col">{t("app011j.history.when")}</th>
                  <th scope="col">{t("app011j.history.outcome")}</th>
                  <th scope="col">{t("app011j.history.actions")}</th>
                </tr>
              </thead>
              <tbody>
                {items.map((row) => {
                  const unfinished =
                    !isFinal(row.state) && !isExpired(row, now);
                  return (
                    <tr key={row.id}>
                      <td>{sourceText(row)}</td>
                      <td>
                        {formatSourceTime(row.created_at.token, locale, zone)}
                      </td>
                      <td>{t(outcome(row, now))}</td>
                      <td>
                        {unfinished ? (
                          <div className="v2-imports-row-actions">
                            <Button
                              variant="secondary"
                              type="button"
                              onClick={() => onOpen(row.id)}
                            >
                              {t("app011j.history.continue")}
                            </Button>
                            <Button
                              variant="secondary"
                              type="button"
                              onClick={() => openCancel(row)}
                            >
                              {t("app011j.history.cancel")}
                            </Button>
                          </div>
                        ) : (
                          "—"
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {history.hasNextPage && (
            <div className="v2-imports-history-more">
              <Button
                variant="secondary"
                type="button"
                disabled={history.isFetchingNextPage}
                onClick={() => void history.fetchNextPage()}
              >
                {t("app011j.history.showMore")}
              </Button>
            </div>
          )}
        </>
      )}
      <Dialog.Root
        open={confirmRow !== null}
        onOpenChange={(open) => {
          if (!open && !cancelBusy) setConfirmRow(null);
        }}
      >
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content
            className="dialog"
            onCloseAutoFocus={(event) => {
              event.preventDefault();
              const origin = openerRef.current;
              openerRef.current = null;
              if (origin?.isConnected) origin.focus();
              else headingRef.current?.focus();
            }}
          >
            <Dialog.Title>{t("app011j.history.cancelTitle")}</Dialog.Title>
            <Dialog.Description>
              {t("app011j.history.cancelBody")}
            </Dialog.Description>
            <div className="v2-auth-actions">
              <Dialog.Close asChild>
                <Button variant="secondary" disabled={cancelBusy}>
                  {t("app011j.history.cancelKeep")}
                </Button>
              </Dialog.Close>
              <Button
                variant="destructive"
                disabled={cancelBusy}
                onClick={() => confirmRow && void cancelRow(confirmRow)}
              >
                {cancelBusy ? t("loading") : t("app011j.history.cancelConfirm")}
              </Button>
            </div>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </section>
  );
}
