import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import type { ColumnDef } from "@tanstack/react-table";
import { Link } from "react-router-dom";
import { LoaderCircle } from "lucide-react";
import { DataTable } from "../components/data-table";
import { Button } from "../components/ui/button";
import { useI18n, type Message } from "../lib/i18n";
import {
  AnalysisDecimal,
  formatSourceTime,
  nativeAmount,
  sourceTime,
} from "./analysis-format";
import { mutate, read, V2Error } from "./api";
import { requestId } from "./identity";
import { fill, StatusTag } from "./sources";
import type { SourceConnection } from "./sources-model";
import {
  buildDecisions,
  counts,
  entityKey,
  importFailure,
  matchPlan,
  newEntries,
  reviewResult,
  type Affected,
  type Counts,
  type Failure,
  type FailureAction,
  type FailureAt,
  type FactCollection,
  type MatchAnswer,
  type MatchPlan,
  type NewEntry,
  type PreviewPage,
  type PreviewRow,
  type RefusalCode,
  type SetResult,
  type SourceEntityRow,
  type Target,
  type TargetCandidateRow,
} from "./imports-model";

export type AcceptedReview = {
  page: PreviewPage;
  rows: PreviewRow[];
  roles: string[];
};

const ACTION_KEYS: Record<FailureAction, Message> = {
  file: "app011j.action.file",
  restart: "app011j.action.restart",
  history: "app011j.action.history",
  sources: "app011j.action.sources",
  wait: "app011j.action.wait",
  retry: "app011j.action.retry",
};

export function requestFailure(error: unknown, at: FailureAt): Failure | null {
  if (error instanceof DOMException && error.name === "AbortError") return null;
  if (error instanceof V2Error) return importFailure(error.code, at);
  return { message: "app011j.error.general", action: "retry" };
}

export function FailureNotice({
  failure,
  onAction,
}: {
  failure: Failure;
  onAction?: (action: FailureAction) => void;
}) {
  const { t } = useI18n();
  const label = t(ACTION_KEYS[failure.action]);
  return (
    <div className="error v2-imports-alert" role="alert">
      <p>{t(failure.message)}</p>
      {failure.action === "sources" ? (
        <Button variant="secondary" asChild>
          <Link to="/app/sources">{label}</Link>
        </Button>
      ) : failure.action === "history" ? (
        <Button variant="secondary" asChild>
          <a href="#import-history">{label}</a>
        </Button>
      ) : (
        <Button
          variant="secondary"
          type="button"
          onClick={() => onAction?.(failure.action)}
        >
          {label}
        </Button>
      )}
    </div>
  );
}

export function CountsSummary({ counts: value }: { counts: Counts }) {
  const { t } = useI18n();
  return (
    <ul className="v2-imports-counts">
      <li>
        {fill(t("app011j.review.records"), { count: String(value.records) })}
      </li>
      <li>
        {fill(t("app011j.review.supporting"), {
          count: String(value.supporting),
        })}
      </li>
      <li>{fill(t("app011j.review.saved"), { count: String(value.saved) })}</li>
    </ul>
  );
}

const KIND_KEYS: Record<string, Message> = {
  BUY: "app011j.kind.BUY",
  SELL: "app011j.kind.SELL",
  TRANSFER: "app011j.kind.TRANSFER",
  FEE: "app011j.kind.FEE",
  INCOME: "app011j.kind.INCOME",
  FUNDING: "app011j.kind.FUNDING",
  CORPORATE_ACTION: "app011j.kind.CORPORATE_ACTION",
  UNSUPPORTED: "app011j.kind.UNSUPPORTED",
};
const STATUS_KEYS: Record<string, Message> = {
  completed: "app011j.status.completed",
  pending: "app011j.status.pending",
  cancelled: "app011j.status.cancelled",
  unsupported: "app011j.status.unsupported",
};
const DIAGNOSTIC_KEYS: Record<string, Message> = {
  market_math: "app011j.diagnostic.market_math",
  unrealized_math: "app011j.diagnostic.unrealized_math",
  nonpositive_cost_quantity: "app011j.diagnostic.nonpositive_cost_quantity",
  wallet_balance_unverified: "app011j.diagnostic.wallet_balance_unverified",
  wallet_fees_unknown: "app011j.diagnostic.wallet_fees_unknown",
  observed_order_rows: "app011j.diagnostic.observed_order_rows",
};
const ROLE_KEYS: Record<string, Message> = {
  investment: "app011j.role.investment",
  crypto: "app011j.role.crypto",
  funding: "app011j.role.funding",
};
const AFFECTED_KEYS: Record<FactCollection, Message> = {
  records: "app011j.refuse.kind.records",
  coverage: "app011j.refuse.kind.coverage",
  snapshots: "app011j.refuse.kind.snapshots",
  membership: "app011j.refuse.kind.membership",
};
const ENTITY_KEYS: Record<SourceEntityRow["entity_kind"], Message> = {
  account: "app011j.entity.account",
  instrument: "app011j.entity.security",
  issuer: "app011j.entity.issuer",
};

function sourceEntities(rows: PreviewRow[]): SourceEntityRow[] {
  return rows.filter(
    (row) => row.type === "source_entity",
  ) as SourceEntityRow[];
}
function candidates(rows: PreviewRow[]): TargetCandidateRow[] {
  return rows.filter(
    (row) => row.type === "target_candidate",
  ) as TargetCandidateRow[];
}
function proposedEntityKeys(rows: PreviewRow[]): Set<string> {
  const keys = new Set<string>();
  for (const row of candidates(rows)) {
    const candidate = row.candidate as
      (TargetCandidateRow["candidate"] & { target?: Target }) | undefined;
    if (candidate?.target?.mode !== "proposed") continue;
    keys.add(
      entityKey({
        member_id: candidate.member_id,
        entity_kind: candidate.entity_kind,
        local_id: candidate.local_id,
      }),
    );
  }
  return keys;
}
function entityName(entity: SourceEntityRow): string {
  switch (entity.entity_kind) {
    case "account":
      return entity.source.label;
    case "instrument": {
      const source = entity.source;
      return (
        source.symbol || source.ticker || source.currency || entity.local_id
      );
    }
    case "issuer":
      return entity.source.label;
  }
}
function entityDetail(
  entity: SourceEntityRow,
  t: (key: Message) => string,
): string {
  switch (entity.entity_kind) {
    case "account":
      return entity.source.masked_identifier
        ? fill(t("app011j.masked"), {
            masked: entity.source.masked_identifier,
          })
        : "";
    case "instrument": {
      const parts = [entity.source.kind, entity.source.currency ?? ""].filter(
        Boolean,
      );
      return parts.join(" · ");
    }
    case "issuer":
      return "";
  }
}

function compareText(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

function compareDecimalStrings(left: string, right: string): number {
  try {
    return new AnalysisDecimal(left).cmp(new AnalysisDecimal(right));
  } catch {
    return compareText(left, right);
  }
}

function compareEntryDates(left: NewEntry, right: NewEntry): number {
  const a = sourceTime(left.at);
  const b = sourceTime(right.at);
  if (a.kind !== "other" && b.kind !== "other") {
    if (a.sortKey !== b.sortKey) return a.sortKey < b.sortKey ? -1 : 1;
    return compareText(a.token, b.token);
  }
  if (a.kind !== "other") return -1;
  if (b.kind !== "other") return 1;
  return compareText(a.token, b.token);
}

function compareEntryValues(left: NewEntry, right: NewEntry): number {
  if (!left.value && !right.value) return 0;
  if (!left.value) return 1;
  if (!right.value) return -1;
  if (left.value.currency !== right.value.currency)
    return compareText(left.value.currency, right.value.currency);
  return compareDecimalStrings(left.value.amount, right.value.amount);
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => {
      signal.removeEventListener("abort", abort);
      resolve();
    }, ms);
    const abort = () => {
      window.clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    };
    if (signal.aborted) abort();
    else signal.addEventListener("abort", abort, { once: true });
  });
}

function reasonText(
  reason: RefusalCode,
  missingAccounts: string[],
  t: (key: Message) => string,
): string {
  switch (reason) {
    case "missingAccount":
      return missingAccounts.length > 0
        ? fill(t("app011j.reason.missingAccount"), {
            accounts: missingAccounts.join(", "),
          })
        : t("app011j.reason.missingAccountGeneric");
    case "older":
      return t("app011j.reason.older");
    case "accountList":
      return t("app011j.reason.accountList");
    case "orders":
      return t("app011j.reason.orders");
    case "changed":
      return t("app011j.reason.changed");
    case "otherSource":
      return t("app011j.reason.otherSource");
    case "unknown":
      return t("app011j.reason.unknown");
  }
}

function AffectedList({ affected }: { affected: Affected }) {
  const { t } = useI18n();
  const entries = (
    ["records", "coverage", "snapshots", "membership"] as const
  ).filter((collection) => affected[collection] > 0);
  if (entries.length === 0) return null;
  return (
    <div className="v2-imports-affected">
      <h3>{t("app011j.refuse.affected")}</h3>
      <ul>
        {entries.map((collection) => (
          <li key={collection}>
            {fill(t(AFFECTED_KEYS[collection]), {
              count: String(affected[collection]),
            })}
          </li>
        ))}
      </ul>
    </div>
  );
}

function RefusalPanel({
  children,
  nextStep,
  onCancel,
}: {
  children: ReactNode;
  nextStep?: string;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const heading = useId();
  return (
    <section className="v2-imports-refusal" aria-labelledby={heading}>
      <h2 id={heading}>{t("app011j.refuse.title")}</h2>
      {children}
      <p>{t("app011j.refuse.nothingSaved")}</p>
      <p>{nextStep ?? t("app011j.refuse.next")}</p>
      <Button variant="secondary" type="button" onClick={onCancel}>
        {t("app011j.refuse.cancel")}
      </Button>
    </section>
  );
}

type MarkerState = "saved" | "new" | "unanswered";

function Marker({ state }: { state: MarkerState }) {
  const { t } = useI18n();
  const key =
    state === "saved"
      ? "app011j.match.saved"
      : state === "new"
        ? "app011j.match.new"
        : "app011j.match.unanswered";
  return (
    <StatusTag tone={state === "saved" ? "good" : "neutral"}>
      {t(key)}
    </StatusTag>
  );
}

function EntityList({
  heading,
  entities,
  marker,
}: {
  heading: string;
  entities: SourceEntityRow[];
  marker: (entity: SourceEntityRow) => MarkerState;
}) {
  const { t } = useI18n();
  if (entities.length === 0) return null;
  return (
    <section className="v2-imports-entities" aria-label={heading}>
      <h3>{heading}</h3>
      <ul>
        {entities.map((entity) => {
          const detail = entityDetail(entity, t);
          const role =
            entity.entity_kind === "account"
              ? t(ROLE_KEYS[entity.source.role] ?? "app011j.role.investment")
              : "";
          return (
            <li key={entityKey(entity)} className="v2-imports-entity">
              <div>
                <strong>{entityName(entity)}</strong>{" "}
                <span className="muted">
                  {[t(ENTITY_KEYS[entity.entity_kind]), role, detail]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              </div>
              <Marker state={marker(entity)} />
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export function ImportReview({
  set,
  connections,
  zone,
  onSet,
  onRefreshSet,
  onUploadAgain,
  onContinue,
  onLeave,
}: {
  set: SetResult;
  connections: SourceConnection[];
  zone: string;
  onSet: (result: SetResult) => void;
  onRefreshSet: () => Promise<SetResult | null>;
  onUploadAgain: (reason: "stale" | "expired") => void;
  onContinue: (accepted: AcceptedReview) => void;
  onLeave: () => void;
}) {
  const { locale, t } = useI18n();
  const [rows, setRows] = useState<PreviewRow[]>([]);
  const [page, setPage] = useState<PreviewPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<Failure | null>(null);
  const [reloadToken, setReloadToken] = useState(0);
  const [answers, setAnswers] = useState<Record<string, MatchAnswer>>({});
  const [decideBusy, setDecideBusy] = useState(false);
  const [decideFailure, setDecideFailure] = useState<Failure | null>(null);
  const pendingDecide = useRef<ReturnType<typeof buildDecisions> | null>(null);
  const questionsHeading = useId();
  const tableHeading = useId();

  useEffect(() => {
    const previewId = set.preview_id;
    if (!previewId) {
      setLoading(false);
      setLoadError(null);
      return;
    }
    let cancelled = false;
    const controller = new AbortController();
    setLoading(true);
    setLoadError(null);
    void (async () => {
      const allRows: PreviewRow[] = [];
      let cursor: string | null = null;
      let last: PreviewPage | null = null;
      try {
        do {
          const query: string = cursor
            ? `?limit=50&cursor=${encodeURIComponent(cursor)}`
            : "?limit=50";
          const path: string = `/import-previews/${previewId}${query}`;
          let current: PreviewPage | null = null;
          while (!current) {
            try {
              current = await read<PreviewPage>(path, controller.signal);
            } catch (error) {
              if (
                cancelled ||
                (error instanceof DOMException && error.name === "AbortError")
              )
                return;
              if (error instanceof V2Error && error.code === "import_busy") {
                await wait(30_000, controller.signal);
                continue;
              }
              throw error;
            }
          }
          if (cancelled) return;
          allRows.push(...current.rows);
          last = current;
          cursor = current.next_cursor;
        } while (cursor);
        if (cancelled || !last) return;
        setRows(allRows);
        setPage(last);
        setLoading(false);
      } catch (error) {
        if (
          cancelled ||
          (error instanceof DOMException && error.name === "AbortError")
        )
          return;
        if (error instanceof V2Error && error.code === "import_stale") {
          const latest = await onRefreshSet();
          if (cancelled) return;
          if (latest) setReloadToken((value) => value + 1);
          else setLoading(false);
          return;
        }
        if (error instanceof V2Error && error.code === "import_expired") {
          setLoading(false);
          onUploadAgain("expired");
          return;
        }
        setLoading(false);
        const failure = requestFailure(error, "review");
        if (failure) setLoadError(failure);
      }
    })();
    return () => {
      cancelled = true;
      controller.abort();
    };
    // The set's identity and a manual reload are the re-read triggers.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [set.id, set.preview_id, reloadToken]);

  const plan: MatchPlan | null = useMemo(() => {
    if (!page || set.state !== "NEEDS_MAPPING") return null;
    return matchPlan(rows);
  }, [page, rows, set.state]);

  const review = useMemo(() => {
    if (!page || (set.state !== "READY" && set.state !== "CONFLICT"))
      return null;
    return reviewResult(page, rows);
  }, [page, rows, set.state]);

  async function sendDecide(body: ReturnType<typeof buildDecisions>) {
    setDecideBusy(true);
    setDecideFailure(null);
    try {
      const result = await mutate<SetResult>(
        `/import-sets/${set.id}/decisions`,
        body,
        "PUT",
      );
      pendingDecide.current = null;
      setDecideBusy(false);
      onSet(result);
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      setDecideBusy(false);
      if (error instanceof V2Error && error.code === "import_stale") {
        pendingDecide.current = null;
        const latest = await onRefreshSet();
        if (latest) setReloadToken((value) => value + 1);
        return;
      }
      if (error instanceof V2Error && error.code === "import_expired") {
        pendingDecide.current = null;
        onUploadAgain("expired");
        return;
      }
      if (
        error instanceof V2Error &&
        error.code === "import_operation_conflict"
      ) {
        pendingDecide.current = null;
        const latest = await onRefreshSet();
        if (latest) setReloadToken((value) => value + 1);
        else
          setDecideFailure({
            message: "app011j.error.operation",
            action: "retry",
          });
        return;
      }
      if (retryableDecision(error)) {
        const latest = await onRefreshSet();
        if (
          latest &&
          latest.revision === body.decisions.expected_set_revision
        ) {
          pendingDecide.current = body;
          setDecideFailure({
            message: "app011j.error.uncertain",
            action: "retry",
          });
        } else if (!latest) {
          pendingDecide.current = null;
          setDecideFailure({
            message: "app011j.upload.readFailed",
            action: "retry",
          });
        } else {
          pendingDecide.current = null;
        }
        return;
      }
      if (error instanceof V2Error) {
        const failure = importFailure(error.code, "review");
        if (failure.action === "wait") pendingDecide.current = body;
        else pendingDecide.current = null;
        setDecideFailure(failure);
      } else {
        pendingDecide.current = null;
        setDecideFailure({
          message: "app011j.error.general",
          action: "retry",
        });
      }
    }
  }

  function retryableDecision(error: unknown): boolean {
    if (error instanceof DOMException && error.name === "AbortError")
      return false;
    const value = error as { status?: unknown };
    return typeof value?.status !== "number" || value.status >= 500;
  }

  async function submitDecide() {
    if (decideBusy || !plan || plan.kind !== "ask") return;
    const body =
      pendingDecide.current ?? buildDecisions(set, plan, answers, requestId());
    pendingDecide.current = body;
    await sendDecide(body);
  }

  function decideAction(action: FailureAction) {
    if (action === "file" || action === "restart") {
      onLeave();
      return;
    }
    if (action === "retry" || action === "wait") {
      const body = pendingDecide.current;
      if (body) void sendDecide(body);
      else
        void (async () => {
          const latest = await onRefreshSet();
          if (latest) setReloadToken((value) => value + 1);
          else setDecideFailure(null);
        })();
    }
  }

  if (loading)
    return (
      <div className="v2-state">
        <p className="v2-imports-loading">
          <LoaderCircle className="v2-spin" size={18} aria-hidden="true" />
          {t("app011j.review.reading")}
        </p>
      </div>
    );
  if (loadError)
    return (
      <FailureNotice
        failure={loadError}
        onAction={(action) => {
          if (action === "file" || action === "restart") onLeave();
          else setReloadToken((value) => value + 1);
        }}
      />
    );
  if (!page) {
    return (
      <FailureNotice
        failure={{ message: "app011j.error.general", action: "retry" }}
        onAction={() => setReloadToken((value) => value + 1)}
      />
    );
  }

  if (set.state === "NEEDS_MAPPING" && plan) {
    if (plan.kind === "tooMany") {
      return (
        <RefusalPanel
          nextStep={t("app011j.match.tooManyNext")}
          onCancel={onLeave}
        >
          <p>
            {fill(t("app011j.match.tooMany"), {
              count: String(plan.count),
            })}
          </p>
        </RefusalPanel>
      );
    }
    if (plan.kind === "ambiguous") {
      const list = plan.entities.map(entityName).join(", ");
      return (
        <RefusalPanel
          nextStep={t("app011j.match.ambiguousNext")}
          onCancel={onLeave}
        >
          <p>{t("app011j.match.ambiguous")}</p>
          {list && (
            <p>{fill(t("app011j.match.ambiguousEntities"), { list })}</p>
          )}
        </RefusalPanel>
      );
    }

    const entities = sourceEntities(rows);
    const automatic = new Map(
      plan.automatic.map((item) => [entityKey(item.entity), item.target]),
    );
    const questionKeys = new Set(
      plan.questions.map((question) => entityKey(question.entity)),
    );
    const marker = (entity: SourceEntityRow): MarkerState => {
      const key = entityKey(entity);
      if (automatic.has(key))
        return automatic.get(key)?.mode === "existing" ? "saved" : "new";
      if (questionKeys.has(key)) {
        const answer = answers[key];
        if (!answer) return "unanswered";
        return answer === "existing" ? "saved" : "new";
      }
      return "new";
    };
    const accounts = entities.filter(
      (
        entity,
      ): entity is Extract<SourceEntityRow, { entity_kind: "account" }> =>
        entity.entity_kind === "account",
    );
    const instruments = entities.filter(
      (
        entity,
      ): entity is Extract<SourceEntityRow, { entity_kind: "instrument" }> =>
        entity.entity_kind === "instrument",
    );
    const issuers = entities.filter(
      (entity): entity is Extract<SourceEntityRow, { entity_kind: "issuer" }> =>
        entity.entity_kind === "issuer",
    );
    const allAnswered =
      plan.questions.length === 0 ||
      plan.questions.every(
        (question) => answers[entityKey(question.entity)] !== undefined,
      );
    const memberConnections = new Map(
      set.members.map((item) => [item.id, item.connection_id]),
    );
    function connectionLabel(memberId: string): string {
      const connectionId = memberConnections.get(memberId);
      const connection = connections.find((item) => item.id === connectionId);
      return connection?.display_label ?? t("app011j.match.unknownConnection");
    }
    return (
      <div className="v2-imports-review">
        <h2>{t("app011j.match.title")}</h2>
        <EntityList
          heading={t("app011j.match.accounts")}
          entities={accounts}
          marker={marker}
        />
        <EntityList
          heading={t("app011j.match.securities")}
          entities={instruments}
          marker={marker}
        />
        <EntityList
          heading={t("app011j.match.issuers")}
          entities={issuers}
          marker={marker}
        />
        {plan.questions.length > 0 && (
          <section
            className="v2-imports-questions"
            aria-labelledby={questionsHeading}
          >
            <h3 id={questionsHeading}>{t("app011j.match.questions")}</h3>
            {plan.questions.map((question) => {
              const entity = question.entity;
              const key = entityKey(entity);
              const name =
                entity.entity_kind === "account"
                  ? entity.source.label
                  : entityName(entity);
              const radioName = `import-account-${key}`;
              return (
                <fieldset key={key} className="v2-imports-question">
                  <legend>
                    {fill(t("app011j.match.question"), {
                      account: name,
                      connection: connectionLabel(entity.member_id),
                    })}
                  </legend>
                  <p className="muted">{t("app011j.match.helper")}</p>
                  <label className="v2-imports-radio">
                    <input
                      type="radio"
                      name={radioName}
                      value="existing"
                      checked={answers[key] === "existing"}
                      onChange={() => {
                        setAnswers((current) => ({
                          ...current,
                          [key]: "existing",
                        }));
                        pendingDecide.current = null;
                        setDecideFailure(null);
                      }}
                    />
                    {t("app011j.match.yes")}
                  </label>
                  <label className="v2-imports-radio">
                    <input
                      type="radio"
                      name={radioName}
                      value="proposed"
                      checked={answers[key] === "proposed"}
                      onChange={() => {
                        setAnswers((current) => ({
                          ...current,
                          [key]: "proposed",
                        }));
                        pendingDecide.current = null;
                        setDecideFailure(null);
                      }}
                    />
                    {t("app011j.match.no")}
                  </label>
                </fieldset>
              );
            })}
          </section>
        )}
        {decideFailure && (
          <FailureNotice failure={decideFailure} onAction={decideAction} />
        )}
        <div className="v2-imports-actions">
          <Button
            type="button"
            disabled={!allAnswered || decideBusy}
            onClick={() => void submitDecide()}
          >
            {t("app011j.match.check")}
          </Button>
          <p className="muted">{t("app011j.match.changeNote")}</p>
        </div>
      </div>
    );
  }

  if ((set.state === "READY" || set.state === "CONFLICT") && review) {
    if (!review.supported) {
      return (
        <RefusalPanel onCancel={onLeave}>
          <ul className="v2-imports-reasons">
            {review.reasons.map((reason) => (
              <li key={reason}>
                {reasonText(reason, review.missingAccounts, t)}
              </li>
            ))}
          </ul>
          <AffectedList affected={review.affected} />
        </RefusalPanel>
      );
    }
    const entries = newEntries(rows);
    const entryCounts = counts(rows);
    const hasAppend = entryCounts.records + entryCounts.supporting > 0;
    const proposed = proposedEntityKeys(rows);
    const newEntities = sourceEntities(rows).filter((entity) =>
      proposed.has(entityKey(entity)),
    );
    const diagnostics = [
      ...new Set(
        rows
          .filter((row) => row.type === "diagnostic")
          .map((row) => {
            const diagnostic = (row as { diagnostic: { code: string } })
              .diagnostic;
            return diagnostic.code;
          }),
      ),
    ];
    const diagnosticText = (code: string) =>
      t(DIAGNOSTIC_KEYS[code] ?? "app011j.diagnostic.general");
    const whatText = (entry: NewEntry) => {
      if (entry.status === null) return entry.what;
      const kind = KIND_KEYS[entry.what]
        ? t(KIND_KEYS[entry.what])
        : entry.what;
      if (!entry.direction) return kind;
      const direction = t(
        entry.direction === "in"
          ? "app011j.direction.in"
          : "app011j.direction.out",
      );
      return `${kind}, ${direction}`;
    };
    const valueText = (entry: NewEntry) => {
      if (entry.status !== null) return t("app011j.review.notApplicable");
      return entry.value
        ? nativeAmount(entry.value, locale)
        : t("app011j.review.unknown");
    };
    const statusText = (entry: NewEntry) => {
      if (entry.status === null) return "—";
      return STATUS_KEYS[entry.status]
        ? t(STATUS_KEYS[entry.status])
        : entry.status;
    };
    const columns: ColumnDef<NewEntry>[] = [
      {
        id: "account",
        accessorFn: (row) => row.account,
        header: t("app011j.review.column.account"),
      },
      {
        id: "what",
        accessorFn: (row) => whatText(row),
        header: t("app011j.review.column.what"),
      },
      {
        id: "quantity",
        accessorFn: (row) => row.quantity,
        header: t("app011j.review.column.quantity"),
      },
      {
        id: "value",
        accessorFn: (row) => valueText(row),
        header: t("app011j.review.column.value"),
        sortingFn: (a, b) => compareEntryValues(a.original, b.original),
      },
      {
        id: "date",
        accessorFn: (row) => formatSourceTime(row.at, locale, zone),
        header: t("app011j.review.column.date"),
        sortingFn: (a, b) => compareEntryDates(a.original, b.original),
      },
      {
        id: "status",
        accessorFn: (row) => statusText(row),
        header: t("app011j.review.column.status"),
      },
    ];
    const roles = [...new Set(accountsWithRoles(rows).map((role) => role))];
    return (
      <div className="v2-imports-review">
        <h2>{t("app011j.review.title")}</h2>
        <CountsSummary counts={entryCounts} />
        {!hasAppend ? (
          <p>{t("app011j.review.nothingNew")}</p>
        ) : (
          entries.length > 0 && (
            <section
              className="v2-imports-entries"
              aria-labelledby={tableHeading}
            >
              <h3 id={tableHeading}>{t("app011j.review.tableCaption")}</h3>
              <DataTable
                labelledBy={tableHeading}
                data={entries}
                columns={columns}
              />
            </section>
          )
        )}
        {newEntities.length > 0 && (
          <section
            className="v2-imports-new"
            aria-label={t("app011j.review.addedNew")}
          >
            <h3>{t("app011j.review.addedNew")}</h3>
            <ul>
              {newEntities.map((entity) => (
                <li key={entityKey(entity)}>
                  <strong>{entityName(entity)}</strong>{" "}
                  <span className="muted">
                    {t(ENTITY_KEYS[entity.entity_kind])}
                  </span>
                </li>
              ))}
            </ul>
          </section>
        )}
        {diagnostics.length > 0 && (
          <section className="v2-imports-diagnostics">
            <h3>{t("app011j.review.diagnostics")}</h3>
            <ul>
              {diagnostics.map((code) => (
                <li key={code}>{diagnosticText(code)}</li>
              ))}
            </ul>
          </section>
        )}
        <div className="v2-imports-actions">
          <Button
            type="button"
            onClick={() => onContinue({ page, rows, roles })}
          >
            {t("app011j.review.continue")}
          </Button>
        </div>
      </div>
    );
  }

  return (
    <RefusalPanel onCancel={onLeave}>
      <ul className="v2-imports-reasons">
        <li>{t("app011j.reason.unknown")}</li>
      </ul>
    </RefusalPanel>
  );
}

function accountsWithRoles(rows: PreviewRow[]): string[] {
  return sourceEntities(rows).flatMap((entity) =>
    entity.entity_kind === "account" ? [entity.source.role] : [],
  );
}
