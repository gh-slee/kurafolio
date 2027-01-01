import {
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ExternalLink, LoaderCircle } from "lucide-react";
import { Button } from "../components/ui/button";
import { useI18n, type Message } from "../lib/i18n";
import { mutate, read, upload, V2Error, type Me } from "./api";
import { requestId } from "./identity";
import { PageEmpty, PageError, PageLoading } from "./page-state";
import { fill, readAll, safeLink } from "./sources";
import {
  importableSources,
  retryable,
  type SourceCatalogPage,
  type SourceConnectionPage,
} from "./sources-model";
import { usePreferences } from "./use-preferences";
import {
  CountsSummary,
  FailureNotice,
  ImportReview,
  requestFailure,
  type AcceptedReview,
} from "./import-review";
import { ImportHistory } from "./import-history";
import {
  counts,
  destination,
  fileProblem,
  importFailure,
  importStep,
  isExpired,
  isFinal,
  pollDelay,
  type Failure,
  type FailureAction,
  type SetResult,
  type SetState,
} from "./imports-model";
import "./imports.css";

type PendingCreate = {
  operation_id: string;
  members: {
    connection_id: string;
    installation_id: string;
    format_version: string;
    declared_bytes: number;
  }[];
};
type ConfirmBody = { operation_id: string; preview_digest: string };
type UploadReason = "stale" | "expired" | "rejected" | "missingFile";
type Selection = {
  sourceId: string | null;
  connectionId: string;
  formatVersion: string;
};
type Receipt = { id: string; no_change: boolean };
type ConfirmRequest = {
  previewId: string;
  digest: string;
  body: ConfirmBody;
};
type ConfirmEntry = {
  request: ConfirmRequest;
  pending: boolean;
  unsettled: boolean;
  failure: Failure | null;
};
type FlowGuard = { flow: number; setId: string };

const WAITING_STATES: ReadonlySet<SetState> = new Set([
  "RECEIVING",
  "NORMALIZING",
  "RECONCILING",
]);
const KEEP_FILE_MEMBER_STATES: ReadonlySet<string> = new Set([
  "waiting",
  "receiving",
  "reupload_required",
]);
const STEP_KEYS = [
  "app011j.step.choose",
  "app011j.step.review",
  "app011j.step.confirm",
] as const satisfies readonly Message[];

function StepList({ step }: { step: 1 | 2 | 3 }) {
  const { t } = useI18n();
  return (
    <ol className="v2-imports-steps" aria-label={t("app011j.steps.label")}>
      {STEP_KEYS.map((key, index) => {
        const number = (index + 1) as 1 | 2 | 3;
        return (
          <li
            key={key}
            aria-current={step === number ? "step" : undefined}
            className={
              step === number
                ? "v2-imports-step-item v2-imports-step-current"
                : "v2-imports-step-item"
            }
          >
            <span className="v2-imports-step-number" aria-hidden="true">
              {number}
            </span>
            {t(key)}
          </li>
        );
      })}
    </ol>
  );
}

function UploadAgainPanel({
  reason,
  errorCode,
  onUploadAgain,
}: {
  reason: UploadReason;
  errorCode: string | null;
  onUploadAgain: () => void;
}) {
  const { t } = useI18n();
  const message: Message =
    reason === "stale"
      ? "app011j.uploadAgain.stale"
      : reason === "expired"
        ? "app011j.uploadAgain.expired"
        : reason === "rejected"
          ? "app011j.uploadAgain.rejected"
          : "app011j.uploadAgain.missingFile";
  return (
    <section className="v2-imports-refusal">
      <h2>{t("app011j.uploadAgain.title")}</h2>
      {reason === "rejected" && errorCode && (
        <p>{t(importFailure(errorCode, "member").message)}</p>
      )}
      <p>{t(message)}</p>
      <Button variant="secondary" type="button" onClick={onUploadAgain}>
        {t("app011j.uploadAgain.button")}
      </Button>
    </section>
  );
}

function fileProblemMessage(problem: "empty" | "large" | "type"): Message {
  if (problem === "type") return "app011j.file.type";
  if (problem === "empty") return "app011j.file.empty";
  return "app011j.file.large";
}

export function ImportPage({ me }: { me: Me }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const client = useQueryClient();
  const preferences = usePreferences(me.user.id);
  const zone = preferences.data?.time_zone ?? "UTC";
  const [searchParams, setSearchParams] = useSearchParams();
  const setParam = searchParams.get("set");

  const catalogQuery = useQuery({
    queryKey: ["v2", me.user.id, "sources", "catalog"],
    queryFn: ({ signal }) => readAll<SourceCatalogPage>("/sources", signal),
    retry: false,
  });
  const connectionsQuery = useQuery({
    queryKey: ["v2", me.user.id, "sources", "connections"],
    queryFn: ({ signal }) =>
      readAll<SourceConnectionPage>("/source-connections", signal),
    retry: false,
  });

  const [set, setSetState] = useState<SetResult | null>(null);
  const setRef = useRef<SetResult | null>(null);
  function applySet(result: SetResult | null) {
    setRef.current = result;
    setSetState(result);
  }
  const [setLoading, setSetLoading] = useState(Boolean(setParam));
  const [setReloadToken, setSetReloadToken] = useState(0);
  const [setProblem, setSetProblem] = useState<Failure | null>(null);
  const [notice, setNotice] = useState<Message | null>(null);
  const [selection, setSelection] = useState<Selection>({
    sourceId: null,
    connectionId: "",
    formatVersion: "",
  });
  const [file, setFile] = useState<File | null>(null);
  const [fileInputKey, setFileInputKey] = useState(0);
  const [fileError, setFileError] = useState<Message | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [creating, setCreating] = useState(false);
  const [createFailure, setCreateFailure] = useState<Failure | null>(null);
  const pendingCreate = useRef<PendingCreate | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadProblem, setUploadProblem] = useState<Message | null>(null);
  const [uploadProblemKind, setUploadProblemKind] = useState<
    "resend" | "read" | null
  >(null);
  const lastUploadProblem = useRef<Message | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [accepted, setAccepted] = useState<AcceptedReview | null>(null);
  const [uploadAgainReason, setUploadAgainReason] =
    useState<UploadReason | null>(null);
  const [confirmBusy, setConfirmBusy] = useState(false);
  const [confirmUncertain, setConfirmUncertain] = useState(false);
  const [confirmFailure, setConfirmFailure] = useState<Failure | null>(null);
  const [noChangePath, setNoChangePath] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState<Message | null>(null);
  const [slow, setSlow] = useState(false);
  const flowRef = useRef(0);
  const mountedRef = useRef(true);
  const skipReadRef = useRef<string | null>(null);
  const confirmBySetRef = useRef<Map<string, ConfirmEntry>>(new Map());
  const attemptRef = useRef(0);
  const attemptSetRef = useRef<string | null>(null);
  const waitingStartRef = useRef<number | null>(null);
  const prevWaitingRef = useRef(false);
  const previousParamRef = useRef<string | null>(setParam);
  const fileInputId = useId();

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  function isCurrentFlow(flow: number, setId?: string) {
    return (
      flow === flowRef.current ||
      (setId !== undefined && setRef.current?.id === setId)
    );
  }

  function isCurrentImport(flow: number, setId: string) {
    return mountedRef.current && isCurrentFlow(flow, setId);
  }

  function updateSetParam(id: string | null) {
    setSearchParams(
      (current) => {
        const next = new URLSearchParams(current);
        if (id) next.set("set", id);
        else next.delete("set");
        return next;
      },
      { replace: true },
    );
  }

  function resetTransient() {
    pendingCreate.current = null;
    setCreating(false);
    setCreateFailure(null);
    setFileError(null);
    setFile(null);
    setFileInputKey((value) => value + 1);
    setUploading(false);
    setUploadProblem(null);
    setUploadProblemKind(null);
    lastUploadProblem.current = null;
    setConfirming(false);
    setAccepted(null);
    setUploadAgainReason(null);
    setConfirmBusy(false);
    setConfirmUncertain(false);
    setConfirmFailure(null);
    setNoChangePath(null);
    setAnnouncement(null);
    setSlow(false);
    setSetProblem(null);
    setSetLoading(false);
    attemptRef.current = 0;
    attemptSetRef.current = null;
    waitingStartRef.current = null;
    prevWaitingRef.current = false;
  }

  function invalidateHistoryQueries() {
    return client.invalidateQueries({
      queryKey: ["v2", me.user.id, me.portfolio.id, "imports"],
    });
  }

  function invalidateConfirmQueries() {
    return Promise.all([
      client.invalidateQueries({
        queryKey: ["v2", me.user.id, me.portfolio.id, "analysis"],
      }),
      invalidateHistoryQueries(),
    ]);
  }

  function cancelAndReturn() {
    const current = setRef.current;
    flowRef.current++;
    resetTransient();
    applySet(null);
    updateSetParam(null);
    void (async () => {
      if (current && !isFinal(current.state)) {
        try {
          await mutate(
            `/import-sets/${current.id}/cancel`,
            {
              operation_id: requestId(),
              expected_set_revision: current.revision,
            },
            "POST",
          );
        } catch {
          // A failed cancel is ignored; history still refreshes.
        }
      }
      await invalidateHistoryQueries();
    })();
  }

  function handleNotFound() {
    flowRef.current++;
    resetTransient();
    applySet(null);
    setNotice("app011j.notFound");
    updateSetParam(null);
  }

  function showFinalOutcome(result: SetResult) {
    setConfirming(false);
    setAccepted(null);
    setConfirmBusy(false);
    setConfirmUncertain(false);
    setConfirmFailure(null);
    setNoChangePath(null);
    setUploadAgainReason(null);
    setNotice(
      result.state === "CANCELLED" ? "app011j.history.cancelled" : null,
    );
    if (result.state === "REJECTED") setUploadAgainReason("rejected");
    else if (result.state === "EXPIRED" || isExpired(result, Date.now()))
      setUploadAgainReason("expired");
  }

  async function readSetNow(guard?: FlowGuard): Promise<SetResult | null> {
    if (guard && !isCurrentImport(guard.flow, guard.setId)) return null;
    const id = guard?.setId ?? setParam ?? setRef.current?.id;
    if (!id) return null;
    setSetProblem(null);
    if (!setRef.current) setSetLoading(true);
    try {
      const result = await read<SetResult>(`/import-sets/${id}`);
      if (guard && !isCurrentImport(guard.flow, guard.setId)) {
        if (result.state === "COMMITTED") void invalidateConfirmQueries();
        return result;
      }
      applySet(result);
      setSetLoading(false);
      if (result.state === "COMMITTED") void invalidateConfirmQueries();
      return result;
    } catch (error) {
      if (guard && !isCurrentImport(guard.flow, guard.setId)) return null;
      setSetLoading(false);
      if (
        error instanceof V2Error &&
        error.status === 404 &&
        error.code === "not_found"
      ) {
        handleNotFound();
        return null;
      }
      const failure = requestFailure(error, "review");
      if (failure) setSetProblem(failure);
      return null;
    }
  }

  useEffect(() => {
    if (previousParamRef.current === setParam) return;
    previousParamRef.current = setParam;
    flowRef.current++;
    if (setParam === null) {
      applySet(null);
      setSetLoading(false);
    }
    setConfirming(false);
    setAccepted(null);
    setUploadAgainReason(null);
    setConfirmBusy(false);
    setConfirmUncertain(false);
    setConfirmFailure(null);
    setNoChangePath(null);
    setAnnouncement(null);
    setSlow(false);
    setSetProblem(null);
    attemptRef.current = 0;
    attemptSetRef.current = null;
    waitingStartRef.current = null;
    prevWaitingRef.current = false;
  }, [setParam]);

  useEffect(() => {
    if (!set) return;
    void invalidateHistoryQueries();
    // History refreshes only when the current set changes, never by polling.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [set?.id, set?.state, set?.revision]);

  useEffect(() => {
    if (!setParam) {
      setSetLoading(false);
      setSetProblem(null);
      return;
    }
    if (skipReadRef.current === setParam) {
      skipReadRef.current = null;
      setSetLoading(false);
      return;
    }
    let cancelled = false;
    const controller = new AbortController();
    setSetLoading(true);
    setSetProblem(null);
    read<SetResult>(`/import-sets/${setParam}`, controller.signal).then(
      (result) => {
        if (cancelled) return;
        applySet(result);
        setSetLoading(false);
      },
      (error) => {
        if (
          cancelled ||
          (error instanceof DOMException && error.name === "AbortError")
        )
          return;
        setSetLoading(false);
        if (
          error instanceof V2Error &&
          error.status === 404 &&
          error.code === "not_found"
        ) {
          handleNotFound();
          return;
        }
        const failure = requestFailure(error, "review");
        if (failure) setSetProblem(failure);
      },
    );
    return () => {
      cancelled = true;
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [setParam, setReloadToken]);

  useEffect(() => {
    if (!set || !WAITING_STATES.has(set.state)) return;
    const id = set.id;
    let cancelled = false;
    let timer: number | null = null;
    let controller: AbortController | null = null;
    let inFlight = false;
    if (attemptSetRef.current !== id) {
      attemptSetRef.current = id;
      attemptRef.current = 0;
    }
    if (waitingStartRef.current == null) waitingStartRef.current = Date.now();
    const clearTimer = () => {
      if (timer != null) {
        window.clearTimeout(timer);
        timer = null;
      }
    };
    const schedule = (delay: number) => {
      clearTimer();
      if (cancelled) return;
      timer = window.setTimeout(() => {
        timer = null;
        void tick();
      }, delay);
    };
    async function tick() {
      if (cancelled || inFlight) return;
      if (document.hidden) return;
      inFlight = true;
      controller = new AbortController();
      try {
        const result = await read<SetResult>(
          `/import-sets/${id}`,
          controller.signal,
        );
        inFlight = false;
        if (cancelled) return;
        applySet(result);
        setSetProblem(null);
        attemptRef.current += 1;
        if (WAITING_STATES.has(result.state) && !isExpired(result, Date.now()))
          schedule(pollDelay(attemptRef.current));
      } catch (error) {
        inFlight = false;
        if (
          cancelled ||
          (error instanceof DOMException && error.name === "AbortError")
        )
          return;
        if (error instanceof V2Error && error.code === "import_busy") {
          schedule(30_000);
          return;
        }
        if (
          error instanceof V2Error &&
          error.status === 404 &&
          error.code === "not_found"
        ) {
          handleNotFound();
          return;
        }
        const failure = requestFailure(error, "review");
        if (failure) setSetProblem(failure);
        schedule(pollDelay(attemptRef.current));
      }
    }
    const onVisibility = () => {
      if (!document.hidden && timer == null && !inFlight) void tick();
    };
    document.addEventListener("visibilitychange", onVisibility);
    if (!document.hidden) schedule(pollDelay(attemptRef.current));
    return () => {
      cancelled = true;
      clearTimer();
      controller?.abort();
      document.removeEventListener("visibilitychange", onVisibility);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [set?.id, set?.state]);

  useEffect(() => {
    if (!set || !WAITING_STATES.has(set.state)) {
      setSlow(false);
      waitingStartRef.current = null;
      attemptRef.current = 0;
      attemptSetRef.current = null;
      return;
    }
    if (waitingStartRef.current == null) waitingStartRef.current = Date.now();
    const remaining = 120_000 - (Date.now() - waitingStartRef.current);
    if (remaining <= 0) {
      setSlow(true);
      return;
    }
    const timer = window.setTimeout(() => setSlow(true), remaining);
    return () => window.clearTimeout(timer);
  }, [set?.id, set?.state]);

  useEffect(() => {
    if (!set || !WAITING_STATES.has(set.state)) {
      if (prevWaitingRef.current) {
        prevWaitingRef.current = false;
        if (set?.state === "NEEDS_MAPPING")
          setAnnouncement("app011j.waiting.announce.needsMapping");
        else if (set?.state === "CONFLICT" || set?.state === "READY")
          setAnnouncement("app011j.waiting.announce.review");
      }
      return;
    }
    prevWaitingRef.current = true;
  }, [set?.id, set?.state]);

  useEffect(() => {
    if (!set || !file) return;
    const member = set.members[0];
    if (!member || !KEEP_FILE_MEMBER_STATES.has(member.state)) setFile(null);
  }, [set, file]);

  useEffect(() => {
    if (!set || !file || uploading) return;
    if (set.state !== "RECEIVING") return;
    const first = set.members[0];
    if (
      !first ||
      (first.state !== "waiting" && first.state !== "reupload_required")
    )
      return;
    if (uploadProblemKind === "read") return;
    const message: Message =
      lastUploadProblem.current ?? "app011j.upload.uncertain";
    if (uploadProblem !== message || uploadProblemKind !== "resend") {
      setUploadProblem(message);
      setUploadProblemKind("resend");
    }
  }, [set, file, uploading, uploadProblem, uploadProblemKind]);

  async function performUpload(
    targetSet: SetResult,
    uploadFile: File,
    flow: number,
  ) {
    const member = targetSet.members[0];
    if (!member) {
      setUploadProblem("app011j.error.general");
      setUploadProblemKind("read");
      return;
    }
    setUploading(true);
    setUploadProblem(null);
    setUploadProblemKind(null);
    try {
      const result = await upload<SetResult>(
        `/import-sets/${targetSet.id}/members/${member.id}/raw`,
        uploadFile,
      );
      if (!isCurrentFlow(flow, targetSet.id)) return;
      setUploading(false);
      applySet(result);
      setSetProblem(null);
      lastUploadProblem.current = null;
      setUploadProblem(null);
      setUploadProblemKind(null);
    } catch (error) {
      if (!isCurrentFlow(flow, targetSet.id)) return;
      if (error instanceof DOMException && error.name === "AbortError") {
        setUploading(false);
        return;
      }
      const message =
        error instanceof V2Error
          ? importFailure(error.code, "upload").message
          : "app011j.upload.uncertain";
      lastUploadProblem.current = message;
      try {
        const latest = await read<SetResult>(`/import-sets/${targetSet.id}`);
        if (!isCurrentFlow(flow, targetSet.id)) return;
        setUploading(false);
        applySet(latest);
        setSetProblem(null);
        const latestMember =
          latest.members.find((item) => item.id === member.id) ??
          latest.members[0];
        if (
          latest.state === "RECEIVING" &&
          latestMember &&
          (latestMember.state === "waiting" ||
            latestMember.state === "reupload_required")
        ) {
          setUploadProblem(message);
          setUploadProblemKind("resend");
        } else {
          setUploadProblem(null);
          setUploadProblemKind(null);
        }
      } catch (readError) {
        if (!isCurrentFlow(flow, targetSet.id)) return;
        setUploading(false);
        if (
          readError instanceof V2Error &&
          readError.status === 404 &&
          readError.code === "not_found"
        ) {
          handleNotFound();
          return;
        }
        setUploadProblem(
          readError instanceof V2Error
            ? importFailure(readError.code, "upload").message
            : "app011j.upload.readFailed",
        );
        setUploadProblemKind("read");
      }
    }
  }

  async function runCreate(body: PendingCreate, uploadFile: File) {
    const flow = ++flowRef.current;
    setCreating(true);
    setCreateFailure(null);
    setFileError(null);
    setNotice(null);
    try {
      const result = await mutate<SetResult>("/import-sets", body, "POST");
      if (flow !== flowRef.current) return;
      pendingCreate.current = null;
      setCreating(false);
      setSetProblem(null);
      applySet(result);
      setUploadProblem(null);
      setUploadProblemKind(null);
      lastUploadProblem.current = null;
      skipReadRef.current = result.id;
      updateSetParam(result.id);
      void invalidateHistoryQueries();
      await performUpload(result, uploadFile, flow);
    } catch (error) {
      if (flow !== flowRef.current) return;
      setCreating(false);
      if (error instanceof DOMException && error.name === "AbortError") return;
      if (error instanceof V2Error)
        setCreateFailure(importFailure(error.code, "create"));
      else
        setCreateFailure({
          message: "app011j.error.uncertain",
          action: "retry",
        });
    }
  }

  async function submitUpload() {
    if (!file || creating) return;
    const problem = fileProblem(file);
    if (problem) {
      setFileError(fileProblemMessage(problem));
      return;
    }
    setFileError(null);
    setCreateFailure(null);
    setNotice(null);
    const body: PendingCreate = pendingCreate.current ?? {
      operation_id: requestId(),
      members: [
        {
          connection_id: effectiveConnection!.id,
          installation_id: effectiveConnection!.installation_id,
          format_version: effectiveFormat,
          declared_bytes: file.size,
        },
      ],
    };
    pendingCreate.current = body;
    await runCreate(body, file);
  }

  async function retryUploadRead() {
    const current = setRef.current;
    if (!current) return;
    setUploading(true);
    setUploadProblem(null);
    setUploadProblemKind(null);
    try {
      const latest = await read<SetResult>(`/import-sets/${current.id}`);
      applySet(latest);
      setUploading(false);
      setSetProblem(null);
      const member = latest.members[0];
      if (
        latest.state === "RECEIVING" &&
        member &&
        (member.state === "waiting" || member.state === "reupload_required")
      ) {
        lastUploadProblem.current = "app011j.upload.uncertain";
        setUploadProblem("app011j.upload.uncertain");
        setUploadProblemKind("resend");
      }
    } catch (error) {
      setUploading(false);
      if (
        error instanceof V2Error &&
        error.status === 404 &&
        error.code === "not_found"
      ) {
        handleNotFound();
        return;
      }
      setUploadProblem(
        error instanceof V2Error
          ? importFailure(error.code, "upload").message
          : "app011j.upload.readFailed",
      );
      setUploadProblemKind("read");
    }
  }

  async function resendFile() {
    const current = setRef.current;
    if (!current || !file) return;
    await performUpload(current, file, flowRef.current);
  }

  async function sendConfirm() {
    const currentSet = setRef.current;
    if (!accepted || confirmBusy || !currentSet) return;
    const setId = currentSet.id;
    let entry = confirmBySetRef.current.get(setId);
    if (entry?.pending) return;
    const digest = accepted.page.preview_digest;
    if (!digest) return;
    const flow = flowRef.current;
    const wasUncertain = confirmUncertain || entry?.unsettled === true;
    if (!entry) {
      entry = {
        request: {
          previewId: accepted.page.id,
          digest,
          body: { operation_id: requestId(), preview_digest: digest },
        },
        pending: false,
        unsettled: false,
        failure: null,
      };
      confirmBySetRef.current.set(setId, entry);
    }
    const active = entry;
    active.pending = true;
    active.failure = null;
    setConfirmBusy(true);
    setConfirmFailure(null);
    try {
      const receipt = await mutate<Receipt>(
        `/import-previews/${active.request.previewId}/confirm`,
        active.request.body,
        "POST",
      );
      active.pending = false;
      active.unsettled = false;
      confirmBySetRef.current.delete(setId);
      void invalidateConfirmQueries();
      if (!isCurrentImport(flow, setId)) return;
      setConfirmBusy(false);
      setConfirmUncertain(false);
      setConfirmFailure(null);
      setUploadAgainReason(null);
      setNoChangePath(null);
      if (receipt.no_change) {
        setNoChangePath(destination(accepted.roles));
      } else {
        navigate(destination(accepted.roles));
      }
    } catch (error) {
      active.pending = false;
      const current = isCurrentImport(flow, setId);
      if (error instanceof DOMException && error.name === "AbortError") {
        active.unsettled = true;
        if (current) setConfirmBusy(false);
        return;
      }
      if (!current) {
        if (
          retryable(error) ||
          (error instanceof V2Error && error.code === "import_commit_uncertain")
        ) {
          active.unsettled = true;
          active.failure = null;
        } else {
          confirmBySetRef.current.delete(setId);
        }
        return;
      }
      setConfirmBusy(false);
      if (
        error instanceof V2Error &&
        (error.code === "import_stale" ||
          error.code === "import_expired" ||
          error.code === "import_operation_conflict")
      ) {
        const latest = await readSetNow({ flow, setId });
        if (!isCurrentImport(flow, setId)) return;
        if (!latest) {
          if (setRef.current) {
            active.unsettled = wasUncertain;
            active.failure = wasUncertain
              ? active.failure
              : importFailure(error.code, "confirm");
            if (wasUncertain) setConfirmUncertain(true);
            else setConfirmFailure(importFailure(error.code, "confirm"));
          }
          return;
        }
        if (latest.state === "COMMITTED") {
          confirmBySetRef.current.delete(setId);
          setConfirmUncertain(false);
          setConfirmFailure(null);
          setUploadAgainReason(null);
          return;
        }
        if (isFinal(latest.state)) {
          confirmBySetRef.current.delete(setId);
          showFinalOutcome(latest);
          return;
        }
        confirmBySetRef.current.delete(setId);
        setConfirmUncertain(false);
        if (error.code === "import_stale") {
          setConfirmFailure(null);
          setUploadAgainReason("stale");
        } else if (error.code === "import_expired") {
          setConfirmFailure(null);
          setUploadAgainReason("expired");
        } else {
          setUploadAgainReason(null);
          setConfirmFailure(importFailure(error.code, "confirm"));
        }
        return;
      }
      if (
        retryable(error) ||
        (error instanceof V2Error && error.code === "import_commit_uncertain")
      ) {
        active.unsettled = true;
        active.failure = null;
        setConfirmUncertain(true);
        return;
      }
      if (wasUncertain) {
        const latest = await readSetNow({ flow, setId });
        if (!isCurrentImport(flow, setId)) return;
        if (latest?.state === "COMMITTED") {
          confirmBySetRef.current.delete(setId);
          setConfirmUncertain(false);
          setConfirmFailure(null);
          setUploadAgainReason(null);
          return;
        }
        if (latest && isFinal(latest.state)) {
          confirmBySetRef.current.delete(setId);
          showFinalOutcome(latest);
          return;
        }
        const failure: Failure =
          error instanceof V2Error
            ? importFailure(error.code, "confirm")
            : { message: "app011j.error.uncertain", action: "retry" };
        active.unsettled = true;
        active.failure = failure;
        setConfirmUncertain(true);
        setConfirmFailure(failure);
        return;
      }
      const failure: Failure =
        error instanceof V2Error
          ? importFailure(error.code, "confirm")
          : { message: "app011j.error.uncertain", action: "retry" };
      active.unsettled = false;
      active.failure = failure;
      setConfirmFailure(failure);
    }
  }

  function createAction(action: FailureAction) {
    if (action === "file" || action === "restart") {
      pendingCreate.current = null;
      setFile(null);
      setFileInputKey((value) => value + 1);
      setCreateFailure(null);
      requestAnimationFrame(() => fileInputRef.current?.focus());
      return;
    }
    if (action === "retry" || action === "wait") {
      const body = pendingCreate.current;
      if (body && file) void runCreate(body, file);
      else setCreateFailure(null);
    }
  }

  function confirmAction(action: FailureAction) {
    if (action === "file" || action === "restart") {
      cancelAndReturn();
      return;
    }
    if (action === "retry" || action === "wait") void sendConfirm();
  }

  function openSetFromHistory(id: string) {
    flowRef.current++;
    resetTransient();
    skipReadRef.current = null;
    applySet(null);
    setSetLoading(true);
    if (id === setParam) {
      setSetReloadToken((value) => value + 1);
    } else {
      updateSetParam(id);
    }
  }

  const catalogItems = catalogQuery.data?.items ?? [];
  const connectionItems = connectionsQuery.data?.items ?? [];
  const importable = importableSources(catalogItems, connectionItems);
  const selectedSourceItem =
    importable.find((item) => item.source.plugin_id === selection.sourceId) ??
    importable[0] ??
    null;
  const fileCapability =
    selectedSourceItem?.source.capabilities.find(
      (capability) =>
        capability.capability === "FILE_IMPORT" &&
        capability.status === "ENABLED",
    ) ?? null;
  const connectionOptions = selectedSourceItem?.connections ?? [];
  const effectiveConnection =
    connectionOptions.length === 1
      ? connectionOptions[0]
      : (connectionOptions.find(
          (connection) => connection.id === selection.connectionId,
        ) ?? null);
  const formatVersions = fileCapability?.format_versions ?? [];
  const effectiveFormat =
    formatVersions.length === 1
      ? formatVersions[0]
      : formatVersions.includes(selection.formatVersion)
        ? selection.formatVersion
        : "";
  const docs = safeLink(selectedSourceItem?.source.docs_url ?? null);

  const member = set?.members[0] ?? null;
  const expiredNow = set !== null && isExpired(set, Date.now());
  let uploadReason: UploadReason | null = uploadAgainReason;
  if (!uploadReason && set && !confirmUncertain && !noChangePath) {
    if (set.state === "REJECTED") uploadReason = "rejected";
    else if (expiredNow) uploadReason = "expired";
    else if (
      set.state === "RECEIVING" &&
      file === null &&
      member &&
      (member.state === "waiting" || member.state === "reupload_required")
    )
      uploadReason = "missingFile";
  }
  const step = importStep(set, confirming);
  const waitingView =
    set !== null && WAITING_STATES.has(set.state) && !uploadReason;

  function sourceLabelForSet(row: SetResult): string {
    const first = row.members[0];
    if (!first) return t("app011j.history.unknownSource");
    const connection = connectionItems.find(
      (item) => item.id === first.connection_id,
    );
    const source =
      connection &&
      catalogItems.find((item) => item.plugin_id === connection.plugin_id);
    if (!connection || !source) return t("app011j.history.unknownSource");
    return `${source.display_name} · ${connection.display_label}`;
  }

  function selectSource(pluginId: string) {
    setSelection({
      sourceId: pluginId,
      connectionId: "",
      formatVersion: "",
    });
    pendingCreate.current = null;
    setCreateFailure(null);
  }

  function submitStep1(event: FormEvent) {
    event.preventDefault();
    void submitUpload();
  }

  let content: ReactNode = null;
  if (setParam && !set && (setLoading || !setProblem)) {
    content = <PageLoading />;
  } else if (setProblem && !set) {
    content = (
      <FailureNotice failure={setProblem} onAction={() => void readSetNow()} />
    );
  } else if (uploadReason) {
    content = (
      <UploadAgainPanel
        reason={uploadReason}
        errorCode={member?.error_code ?? null}
        onUploadAgain={cancelAndReturn}
      />
    );
  } else if (waitingView && set) {
    content = (
      <div className="v2-imports-waiting">
        <h2>{t("app011j.waiting.title")}</h2>
        {uploadProblem && (
          <div className="error v2-imports-alert" role="alert">
            <p>{t(uploadProblem)}</p>
            {uploadProblemKind === "resend" && file ? (
              <Button
                variant="secondary"
                type="button"
                disabled={uploading}
                onClick={() => void resendFile()}
              >
                {t("app011j.upload.sendAgain")}
              </Button>
            ) : (
              <Button
                variant="secondary"
                type="button"
                disabled={uploading}
                onClick={() => void retryUploadRead()}
              >
                {t("app011j.action.retry")}
              </Button>
            )}
          </div>
        )}
        <div className="v2-imports-waiting-line">
          <LoaderCircle className="v2-spin" size={20} aria-hidden="true" />
          <p>
            {uploading
              ? t("app011j.upload.sending")
              : t("app011j.waiting.text")}
          </p>
        </div>
        {slow && (
          <div className="v2-imports-slow">
            <p>{t("app011j.waiting.slow")}</p>
            <Button variant="secondary" type="button" onClick={cancelAndReturn}>
              {t("app011j.waiting.cancel")}
            </Button>
          </div>
        )}
      </div>
    );
  } else if (set && set.state === "COMMITTED") {
    content = (
      <div className="v2-imports-confirm">
        <h2>{t("app011j.confirm.title")}</h2>
        <p>{t("app011j.confirm.saved")}</p>
        <Link to="/app/total">{t("app011j.confirm.savedLink")}</Link>
      </div>
    );
  } else if (
    set &&
    (set.state === "NEEDS_MAPPING" ||
      set.state === "CONFLICT" ||
      set.state === "READY")
  ) {
    if (set.state === "READY" && confirming && accepted && noChangePath) {
      content = (
        <div className="v2-imports-confirm">
          <h2>{t("app011j.confirm.title")}</h2>
          <p>{t("app011j.confirm.nothingChanged")}</p>
          <Link to={noChangePath}>{t("app011j.confirm.openPage")}</Link>
        </div>
      );
    } else if (set.state === "READY" && confirming && accepted) {
      const acceptedCounts = counts(accepted.rows);
      content = (
        <div className="v2-imports-confirm">
          <h2>{t("app011j.confirm.title")}</h2>
          <CountsSummary counts={acceptedCounts} />
          <p>
            {fill(t("app011j.confirm.source"), {
              source: sourceLabelForSet(set),
            })}
          </p>
          {file && (
            <p>{fill(t("app011j.confirm.file"), { file: file.name })}</p>
          )}
          {confirmUncertain ? (
            <div className="error v2-imports-alert" role="alert">
              <p>{t("app011j.confirm.uncertain")}</p>
              {confirmFailure && <p>{t(confirmFailure.message)}</p>}
              <Button
                variant="secondary"
                type="button"
                disabled={confirmBusy}
                onClick={() => void sendConfirm()}
              >
                {t("app011j.confirm.checkAgain")}
              </Button>
            </div>
          ) : (
            <>
              {confirmFailure && (
                <FailureNotice
                  failure={confirmFailure}
                  onAction={confirmAction}
                />
              )}
              <div className="v2-imports-actions">
                <Button
                  type="button"
                  disabled={confirmBusy}
                  onClick={() => void sendConfirm()}
                >
                  {confirmBusy
                    ? t("app011j.confirm.saving")
                    : t("app011j.confirm.save")}
                </Button>
                <Button
                  variant="secondary"
                  type="button"
                  disabled={confirmBusy}
                  onClick={() => {
                    setConfirming(false);
                    setConfirmFailure(null);
                  }}
                >
                  {t("app011j.confirm.back")}
                </Button>
                <Button
                  variant="ghost"
                  type="button"
                  disabled={confirmBusy}
                  onClick={cancelAndReturn}
                >
                  {t("app011j.confirm.cancel")}
                </Button>
              </div>
            </>
          )}
        </div>
      );
    } else {
      content = (
        <ImportReview
          key={`${set.id}:${set.preview_id}:${set.state}:${set.revision}`}
          set={set}
          connections={connectionItems}
          zone={zone}
          onSet={applySet}
          onRefreshSet={readSetNow}
          onUploadAgain={(reason) => setUploadAgainReason(reason)}
          onContinue={(value) => {
            const entry = set ? confirmBySetRef.current.get(set.id) : undefined;
            setAccepted(value);
            setConfirmFailure(entry?.unsettled ? entry.failure : null);
            setConfirmUncertain(entry?.unsettled ?? false);
            setConfirmBusy(entry?.pending ?? false);
            setNoChangePath(null);
            setUploadAgainReason(null);
            setConfirming(true);
          }}
          onLeave={cancelAndReturn}
        />
      );
    }
  } else {
    const queriesLoading = catalogQuery.isPending || connectionsQuery.isPending;
    const queriesError = catalogQuery.isError || connectionsQuery.isError;
    content = (
      <div className="v2-imports-step">
        <h2>{t("app011j.step1.title")}</h2>
        {queriesLoading ? (
          <PageLoading />
        ) : queriesError ? (
          <PageError
            message={t("app011j.step1.loadFailed")}
            onRetry={() => {
              void catalogQuery.refetch();
              void connectionsQuery.refetch();
            }}
          />
        ) : importable.length === 0 ? (
          <PageEmpty
            message={t("app011j.step1.empty")}
            action={
              <Button variant="secondary" asChild>
                <Link to="/app/sources">{t("app011j.step1.sourcesLink")}</Link>
              </Button>
            }
          />
        ) : (
          <>
            <form className="v2-imports-form" onSubmit={submitStep1} noValidate>
              {importable.length > 1 ? (
                <div className="v2-field">
                  <label htmlFor={`${fileInputId}-source`}>
                    {t("app011j.step1.source")}
                  </label>
                  <select
                    id={`${fileInputId}-source`}
                    value={selectedSourceItem?.source.plugin_id ?? ""}
                    onChange={(event) => selectSource(event.target.value)}
                  >
                    {importable.map((item) => (
                      <option
                        key={item.source.plugin_id}
                        value={item.source.plugin_id}
                      >
                        {item.source.display_name}
                      </option>
                    ))}
                  </select>
                </div>
              ) : (
                <p>
                  <strong>{selectedSourceItem?.source.display_name}</strong>
                </p>
              )}
              {connectionOptions.length > 1 ? (
                <div className="v2-field">
                  <label htmlFor={`${fileInputId}-connection`}>
                    {t("app011j.step1.connection")}
                  </label>
                  <select
                    id={`${fileInputId}-connection`}
                    value={selection.connectionId}
                    onChange={(event) => {
                      setSelection((current) => ({
                        ...current,
                        connectionId: event.target.value,
                      }));
                      pendingCreate.current = null;
                      setCreateFailure(null);
                    }}
                  >
                    <option value="">
                      {t("app011j.step1.chooseConnection")}
                    </option>
                    {connectionOptions.map((connection) => (
                      <option key={connection.id} value={connection.id}>
                        {connection.display_label}
                      </option>
                    ))}
                  </select>
                </div>
              ) : connectionOptions.length === 1 ? (
                <p>
                  {fill(t("app011j.match.connectionLabel"), {
                    connection: connectionOptions[0].display_label,
                  })}
                </p>
              ) : null}
              {formatVersions.length > 1 ? (
                <div className="v2-field">
                  <label htmlFor={`${fileInputId}-format`}>
                    {t("app011j.step1.format")}
                  </label>
                  <select
                    id={`${fileInputId}-format`}
                    value={selection.formatVersion}
                    onChange={(event) => {
                      setSelection((current) => ({
                        ...current,
                        formatVersion: event.target.value,
                      }));
                      pendingCreate.current = null;
                      setCreateFailure(null);
                    }}
                  >
                    <option value="">{t("app011j.step1.chooseFormat")}</option>
                    {formatVersions.map((version) => (
                      <option key={version} value={version}>
                        {version}
                      </option>
                    ))}
                  </select>
                </div>
              ) : formatVersions.length === 1 ? (
                <p>
                  {fill(t("app011j.step1.formatVersion"), {
                    version: formatVersions[0],
                  })}
                </p>
              ) : null}
              <p className="muted">{t("app011j.step1.csvLimit")}</p>
              {docs && (
                <p>
                  <a href={docs} target="_blank" rel="noreferrer">
                    {t("app011j.step1.docs")}
                    <ExternalLink size={14} aria-hidden="true" />
                    <span className="sr-only">{t("wlP0011c.newTab")}</span>
                  </a>
                </p>
              )}
              <div className="v2-field">
                <label htmlFor={`${fileInputId}-file`}>
                  {t("app011j.step1.file")}
                </label>
                <small id={`${fileInputId}-file-hint`} className="muted">
                  {t("app011j.step1.chooseFile")}
                </small>
                <input
                  ref={fileInputRef}
                  key={fileInputKey}
                  id={`${fileInputId}-file`}
                  type="file"
                  accept=".csv,text/csv"
                  aria-invalid={fileError ? true : undefined}
                  aria-describedby={[
                    `${fileInputId}-file-hint`,
                    fileError ? `${fileInputId}-file-error` : null,
                  ]
                    .filter(Boolean)
                    .join(" ")}
                  onChange={(event) => {
                    setFile(event.target.files?.[0] ?? null);
                    setFileError(null);
                    pendingCreate.current = null;
                    setCreateFailure(null);
                  }}
                />
                {file && <p className="muted">{file.name}</p>}
                {fileError && (
                  <p
                    id={`${fileInputId}-file-error`}
                    className="v2-field-error"
                  >
                    {t(fileError)}
                  </p>
                )}
              </div>
              {createFailure && (
                <FailureNotice
                  failure={createFailure}
                  onAction={createAction}
                />
              )}
              <div className="v2-imports-actions">
                <Button
                  type="submit"
                  disabled={
                    !file ||
                    !effectiveConnection ||
                    !effectiveFormat ||
                    creating
                  }
                >
                  {creating ? t("loading") : t("app011j.step1.upload")}
                </Button>
              </div>
            </form>
            <p>
              <Link to="/app/sources">{t("app011j.step1.sourcesLink")}</Link>
            </p>
          </>
        )}
      </div>
    );
  }

  return (
    <div className="v2-imports">
      <p className="v2-imports-notice">{t("app011j.notice")}</p>
      <StepList step={step} />
      <div role="status" className="v2-imports-live">
        {notice ? t(notice) : announcement ? t(announcement) : ""}
      </div>
      {setProblem && set && (
        <FailureNotice
          failure={setProblem}
          onAction={() => void readSetNow()}
        />
      )}
      {content}
      <ImportHistory
        me={me}
        catalog={catalogItems}
        connections={connectionItems}
        zone={zone}
        onOpen={openSetFromHistory}
        onSetUpdated={(result) => {
          if (setRef.current?.id === result.id) applySet(result);
        }}
      />
    </div>
  );
}
