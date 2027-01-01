import type { Message } from "../lib/i18n";

// Client mirrors of the V2 ingestion wire shapes in
// src/kurafolio/ingestion/contracts.py and the display rules of APP-011J.
// The server stays authoritative; these helpers decide only what the trial
// import page can show or confirm.

export const MAX_FILE_BYTES = 10_485_760;
export const MAX_MAPPINGS = 128;

export type SetState =
  | "RECEIVING"
  | "NORMALIZING"
  | "RECONCILING"
  | "NEEDS_MAPPING"
  | "CONFLICT"
  | "READY"
  | "COMMITTED"
  | "REJECTED"
  | "CANCELLED"
  | "EXPIRED";
export type MemberState =
  | "waiting"
  | "receiving"
  | "normalizing"
  | "admitted"
  | "reupload_required"
  | "rejected"
  | "cancelled"
  | "expired"
  | "committed";
export type Instant = {
  tag: "instant";
  token: string;
  zone: string | null;
  fractional_digits: number;
};
export type MemberResult = {
  id: string;
  ordinal: number;
  connection_id: string;
  installation_id: string;
  format_version: string;
  state: MemberState;
  error_code: string | null;
  cleanup_state: string;
};
export type SetResult = {
  id: string;
  state: SetState;
  revision: string;
  created_at: Instant;
  expires_at: Instant;
  members: MemberResult[];
  preview_id: string | null;
  receipt_id: string | null;
  cleanup_state: string;
};
export type SetList = { items: SetResult[]; next_cursor: string | null };

export type EntityKind = "account" | "instrument" | "issuer";
export type Target = {
  mode: "existing" | "proposed";
  id: string;
  version: string;
};
export type AccountRole = "investment" | "crypto" | "funding";
export type AccountSource = {
  category: string;
  role: AccountRole;
  label: string;
  masked_identifier: string | null;
};
export type InstrumentSource = {
  kind: string;
  symbol: string | null;
  ticker: string | null;
  mic: string | null;
  currency: string | null;
};
export type IssuerSource = { label: string };
export type SourceEntityRow =
  | {
      type: "source_entity";
      ordinal?: string;
      member_id: string;
      entity_kind: "account";
      local_id: string;
      source: AccountSource;
    }
  | {
      type: "source_entity";
      ordinal?: string;
      member_id: string;
      entity_kind: "instrument";
      local_id: string;
      source: InstrumentSource;
    }
  | {
      type: "source_entity";
      ordinal?: string;
      member_id: string;
      entity_kind: "issuer";
      local_id: string;
      source: IssuerSource;
    };
export type TargetCandidateRow = {
  type: "target_candidate";
  ordinal?: string;
  candidate: {
    member_id: string;
    entity_kind: EntityKind;
    local_id: string;
    target: Target;
    body?: unknown;
  };
};
export type Mapping = {
  member_id: string;
  entity_kind: EntityKind;
  local_id: string;
  target: Target;
};
export type MappingRow = {
  type: "mapping";
  ordinal?: string;
  mapping: Mapping;
};
export type FactCollection =
  "records" | "coverage" | "snapshots" | "membership";
export type PositionRecord = {
  record_type: "position";
  source_account_local_id: string;
  asset_local_id: string;
  name: string;
  quantity: string;
  market_value: { amount: string; currency: string } | null;
  as_of: { token: string };
};
export type ActivityLeg = {
  account_local_id: string;
  asset_local_id: string;
  quantity: string;
  role: string;
};
export type ActivityRecord = {
  record_type: "activity";
  source_account_local_id: string;
  event_time: { token: string };
  kind: string;
  source_type: string;
  status: string;
  legs: ActivityLeg[];
  cash_flow: {
    cash_amount: { amount: string; currency: string };
    direction: "in" | "out";
  } | null;
};
export type ImportRecord = PositionRecord | ActivityRecord;
export type FactRow = {
  type: "fact";
  ordinal?: string;
  member_id: string;
  collection: FactCollection;
  local_id: string | null;
  action: string;
  accepted_revision_id?: string | null;
  record: ImportRecord | null;
  scope: unknown;
  required_decision: string | null;
};
export type AbsentAccountRow = {
  type: "absent_account";
  ordinal?: string;
  label: string;
};
export type CompetingStreamsRow = {
  type: "competing_streams";
  ordinal?: string;
  pair_count?: string;
};
export type DiagnosticRow = {
  type: "diagnostic";
  ordinal?: string;
  member_id: string;
  diagnostic: {
    code: string;
    severity: string;
    row_count?: string | null;
    duplicate_count?: string | null;
  };
};
export type OtherPreviewRow = {
  type: string;
  ordinal?: string;
  [key: string]: unknown;
};
export type PreviewRow =
  | SourceEntityRow
  | TargetCandidateRow
  | MappingRow
  | FactRow
  | AbsentAccountRow
  | CompetingStreamsRow
  | DiagnosticRow
  | OtherPreviewRow;

export type PreviewPage = {
  id: string;
  set_id: string;
  set_revision: string;
  state: SetState;
  preview_digest: string | null;
  expires_at: Instant;
  rows: PreviewRow[];
  next_cursor: string | null;
  can_confirm: boolean;
};

type Row = Record<string, unknown> & { type?: unknown };

function rowObjects(rows: PreviewRow[]): Row[] {
  return rows as unknown as Row[];
}

function object(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function text(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

export function fileProblem(file: {
  name: string;
  size: number;
}): "empty" | "large" | "type" | null {
  if (!/\.csv$/i.test(file.name)) return "type";
  if (file.size === 0) return "empty";
  if (file.size > MAX_FILE_BYTES) return "large";
  return null;
}

const FINAL_STATES: ReadonlySet<SetState> = new Set([
  "COMMITTED",
  "REJECTED",
  "CANCELLED",
  "EXPIRED",
]);
const WAITING_STATES: ReadonlySet<SetState> = new Set([
  "RECEIVING",
  "NORMALIZING",
  "RECONCILING",
]);

export function isFinal(state: SetState): boolean {
  return FINAL_STATES.has(state);
}

function expiresAt(set: SetResult): number {
  return Date.parse(set.expires_at.token);
}

export function isExpired(set: SetResult, now: number): boolean {
  if (set.state === "EXPIRED") return true;
  if (FINAL_STATES.has(set.state)) return false;
  const limit = expiresAt(set);
  return Number.isFinite(limit) && now >= limit;
}

export function importStep(
  set: SetResult | null,
  confirming: boolean,
): 1 | 2 | 3 {
  if (
    !set ||
    set.state === "REJECTED" ||
    set.state === "CANCELLED" ||
    set.state === "EXPIRED"
  )
    return 1;
  if (set.state === "COMMITTED") return 3;
  if (set.state === "READY" && confirming) return 3;
  return 2;
}

export function pollDelay(attempt: number): number {
  if (attempt < 2) return 3_000;
  if (attempt < 4) return 5_000;
  return 10_000;
}

export type EntityRef = {
  member_id: string;
  entity_kind: EntityKind;
  local_id: string;
};
export function entityKey(entity: EntityRef): string {
  return `${entity.member_id}|${entity.entity_kind}|${entity.local_id}`;
}

export type MatchQuestion = {
  entity: SourceEntityRow;
  existing: Target;
  proposed: Target;
};
export type AutomaticMatch = {
  entity: SourceEntityRow;
  target: Target;
};
export type MatchPlan =
  | { kind: "tooMany"; count: number }
  | { kind: "ambiguous"; entities: SourceEntityRow[] }
  | { kind: "ask"; questions: MatchQuestion[]; automatic: AutomaticMatch[] };

function sourceEntityRows(rows: Row[]): SourceEntityRow[] {
  return rows.filter(
    (row) => row.type === "source_entity",
  ) as unknown as SourceEntityRow[];
}

function candidateRows(rows: Row[]) {
  const result: {
    key: string;
    member_id: string;
    entity_kind: EntityKind;
    local_id: string;
    target: Target;
  }[] = [];
  for (const row of rows) {
    if (row.type !== "target_candidate") continue;
    const candidate = object(row.candidate);
    if (!candidate) continue;
    const member_id = text(candidate.member_id);
    const entity_kind = text(candidate.entity_kind);
    const local_id = text(candidate.local_id);
    const target = object(candidate.target);
    if (
      member_id === null ||
      local_id === null ||
      (entity_kind !== "account" &&
        entity_kind !== "instrument" &&
        entity_kind !== "issuer") ||
      !target ||
      (target.mode !== "existing" && target.mode !== "proposed") ||
      typeof target.id !== "string" ||
      typeof target.version !== "string"
    )
      continue;
    result.push({
      key: entityKey({ member_id, entity_kind, local_id }),
      member_id,
      entity_kind,
      local_id,
      target: {
        mode: target.mode,
        id: target.id,
        version: target.version,
      },
    });
  }
  return result;
}

function targetKey(target: Target): string {
  return `${target.mode}:${target.id}`;
}

export function matchPlan(rows: PreviewRow[]): MatchPlan {
  const list = rowObjects(rows);
  const entities = sourceEntityRows(list);
  if (entities.length > MAX_MAPPINGS)
    return { kind: "tooMany", count: entities.length };

  const candidates = candidateRows(list);
  const byKey = new Map<string, Target[]>();
  for (const candidate of candidates) {
    const list = byKey.get(candidate.key) ?? [];
    list.push(candidate.target);
    byKey.set(candidate.key, list);
  }

  const existingByEntity = new Map<string, Target[]>();
  const proposedByEntity = new Map<string, Target[]>();
  const existingOfferers = new Map<string, Set<string>>();
  for (const candidate of candidates) {
    if (candidate.target.mode === "existing") {
      const list = existingByEntity.get(candidate.key) ?? [];
      list.push(candidate.target);
      existingByEntity.set(candidate.key, list);
      const id = targetKey(candidate.target);
      const offerers = existingOfferers.get(id) ?? new Set<string>();
      offerers.add(candidate.key);
      existingOfferers.set(id, offerers);
    } else {
      const list = proposedByEntity.get(candidate.key) ?? [];
      list.push(candidate.target);
      proposedByEntity.set(candidate.key, list);
    }
  }

  const ambiguousKeys = new Set<string>();
  for (const entity of entities) {
    const key = entityKey(entity);
    const existing = existingByEntity.get(key) ?? [];
    const proposed = proposedByEntity.get(key) ?? [];
    if (existing.length >= 2 || proposed.length !== 1) {
      ambiguousKeys.add(key);
      continue;
    }
    for (const target of existing) {
      if ((existingOfferers.get(targetKey(target))?.size ?? 0) >= 2)
        ambiguousKeys.add(key);
    }
  }
  if (ambiguousKeys.size > 0) {
    const seen = new Set<string>();
    const ambiguous: SourceEntityRow[] = [];
    for (const entity of entities) {
      const key = entityKey(entity);
      if (!ambiguousKeys.has(key) || seen.has(key)) continue;
      seen.add(key);
      ambiguous.push(entity);
    }
    return { kind: "ambiguous", entities: ambiguous };
  }

  const questions: MatchQuestion[] = [];
  const automatic: AutomaticMatch[] = [];
  for (const entity of entities) {
    const key = entityKey(entity);
    const existing = existingByEntity.get(key) ?? [];
    const proposed = proposedByEntity.get(key) ?? [];
    if (entity.entity_kind === "account" && existing.length === 1) {
      questions.push({ entity, existing: existing[0], proposed: proposed[0] });
    } else {
      automatic.push({
        entity,
        target: existing.length === 1 ? existing[0] : proposed[0],
      });
    }
  }
  return { kind: "ask", questions, automatic };
}

export type Decisions = {
  set_id: string;
  decisions: {
    version: 2;
    operation_id: string;
    expected_set_revision: string;
    mappings: Mapping[];
    new_entities: {
      kind: EntityKind;
      id: string;
      version: string;
      member_id: string;
      local_id: string;
    }[];
    authorities: [];
    parents: [];
    closures: [];
  };
};

export type MatchAnswer = "existing" | "proposed";

export function buildDecisions(
  set: SetResult,
  plan: Extract<MatchPlan, { kind: "ask" }>,
  answers: Record<string, MatchAnswer>,
  operationId: string,
): Decisions {
  const chosen: { entity: SourceEntityRow; target: Target }[] = [];
  for (const question of plan.questions) {
    const answer = answers[entityKey(question.entity)];
    if (answer !== "existing" && answer !== "proposed")
      throw new Error("Every account question needs an answer");
    chosen.push({
      entity: question.entity,
      target: answer === "existing" ? question.existing : question.proposed,
    });
  }
  for (const item of plan.automatic)
    chosen.push({ entity: item.entity, target: item.target });

  const ordinals = chosen.every(
    (item) =>
      item.entity.ordinal !== undefined && /^[0-9]+$/.test(item.entity.ordinal),
  );
  if (ordinals)
    chosen.sort(
      (left, right) =>
        Number(left.entity.ordinal) - Number(right.entity.ordinal),
    );

  const mappings: Mapping[] = chosen.map(({ entity, target }) => ({
    member_id: entity.member_id,
    entity_kind: entity.entity_kind,
    local_id: entity.local_id,
    target,
  }));
  const new_entities = chosen
    .filter(({ target }) => target.mode === "proposed")
    .map(({ entity, target }) => ({
      kind: entity.entity_kind,
      id: target.id,
      version: target.version,
      member_id: entity.member_id,
      local_id: entity.local_id,
    }));

  return {
    set_id: set.id,
    decisions: {
      version: 2,
      operation_id: operationId,
      expected_set_revision: set.revision,
      mappings,
      new_entities,
      authorities: [],
      parents: [],
      closures: [],
    },
  };
}

export type RefusalCode =
  | "missingAccount"
  | "older"
  | "accountList"
  | "orders"
  | "changed"
  | "otherSource"
  | "unknown";
export type Affected = Record<FactCollection, number>;
export type Refusal = {
  reasons: RefusalCode[];
  affected: Affected;
  missingAccounts: string[];
};

const COLLECTIONS: ReadonlySet<string> = new Set([
  "records",
  "coverage",
  "snapshots",
  "membership",
]);
const ALLOWED_ROWS: ReadonlySet<string> = new Set([
  "source_entity",
  "target_candidate",
  "mapping",
  "fact",
  "effect",
  "head",
  "member",
  "diagnostic",
]);

function checkAppendRecords(
  list: Row[],
  member: string,
  recordValue: unknown,
): boolean {
  const accounts = new Set<string>();
  const instruments = new Set<string>();
  for (const row of list) {
    if (row.type !== "source_entity") continue;
    const rowMember = text(row.member_id);
    const local = text(row.local_id);
    if (rowMember === null || local === null) continue;
    if (row.entity_kind === "account") accounts.add(`${rowMember}|${local}`);
    else if (row.entity_kind === "instrument")
      instruments.add(`${rowMember}|${local}`);
  }
  const record = object(recordValue);
  if (!record) return false;
  const recordType = record.record_type;
  if (recordType !== "position" && recordType !== "activity") return false;
  const sourceAccount = text(record.source_account_local_id);
  if (sourceAccount === null || !accounts.has(`${member}|${sourceAccount}`))
    return false;
  if (recordType === "position") {
    const asset = text(record.asset_local_id);
    return asset !== null && instruments.has(`${member}|${asset}`);
  }
  const legs = record.legs;
  if (!Array.isArray(legs)) return false;
  if (legs.length === 0 && object(record.cash_flow) === null) return false;
  for (const legValue of legs) {
    const leg = object(legValue);
    if (!leg) return false;
    const account = text(leg.account_local_id);
    const asset = text(leg.asset_local_id);
    if (
      account === null ||
      asset === null ||
      !accounts.has(`${member}|${account}`) ||
      !instruments.has(`${member}|${asset}`)
    )
      return false;
  }
  return true;
}

export function refusalReasons(rows: PreviewRow[]): Refusal {
  const list = rowObjects(rows);
  const affected: Affected = {
    records: 0,
    coverage: 0,
    snapshots: 0,
    membership: 0,
  };
  const missingAccounts: string[] = [];
  const snapshotAuthorityMembers = new Set<string>();
  for (const row of list) {
    if (text(row.type) !== "fact") continue;
    if (text(row.collection) !== "snapshots") continue;
    if (row.required_decision !== "authority") continue;
    const rowMember = text(row.member_id);
    if (rowMember !== null) snapshotAuthorityMembers.add(rowMember);
  }
  let missingAccount = false;
  let older = false;
  let accountList = false;
  let orders = false;
  let changed = false;
  let otherSource = false;
  let unknown = false;

  for (const row of list) {
    const type = text(row.type);
    if (type === "absent_account") {
      missingAccount = true;
      const label = text(row.label);
      if (label && !missingAccounts.includes(label))
        missingAccounts.push(label);
      continue;
    }
    if (type === "competing_streams") {
      otherSource = true;
      continue;
    }
    if (type === "fact") {
      const member = text(row.member_id);
      const collection = text(row.collection);
      const action = text(row.action);
      const required = row.required_decision;
      if (
        member === null ||
        collection === null ||
        !COLLECTIONS.has(collection)
      ) {
        unknown = true;
        continue;
      }
      const slot = collection as FactCollection;
      const specific =
        required === "authority" && slot === "snapshots"
          ? "older"
          : required === "authority" &&
              (slot === "records" || slot === "coverage") &&
              snapshotAuthorityMembers.has(member)
            ? "older"
            : slot === "membership" && required === "parent"
              ? "accountList"
              : slot === "coverage" && required === "parent"
                ? "orders"
                : null;
      if (specific === "older") {
        older = true;
        affected[slot] += 1;
      } else if (specific === "accountList") {
        accountList = true;
        affected[slot] += 1;
      } else if (specific === "orders") {
        orders = true;
        affected[slot] += 1;
      } else if (
        (action !== "append" && action !== "duplicate") ||
        required !== null
      ) {
        changed = true;
        affected[slot] += 1;
      } else if (
        action === "append" &&
        slot === "records" &&
        !checkAppendRecords(list, member, row.record)
      ) {
        unknown = true;
        affected[slot] += 1;
      }
      continue;
    }
    if (type !== null && ALLOWED_ROWS.has(type)) continue;
    unknown = true;
  }

  const reasons: RefusalCode[] = [];
  if (missingAccount) reasons.push("missingAccount");
  if (older) reasons.push("older");
  if (accountList) reasons.push("accountList");
  if (orders) reasons.push("orders");
  if (changed) reasons.push("changed");
  if (otherSource) reasons.push("otherSource");
  if (unknown) reasons.push("unknown");
  return { reasons, affected, missingAccounts };
}

export type Review = Refusal & { supported: boolean };

export function reviewResult(page: PreviewPage, rows: PreviewRow[]): Review {
  const refusal = refusalReasons(rows);
  const pageOk =
    page.state === "READY" &&
    page.can_confirm === true &&
    page.preview_digest !== null &&
    page.next_cursor === null;
  const reasons = [...refusal.reasons];
  if (!pageOk && reasons.length === 0) reasons.push("unknown");
  return {
    supported: pageOk && refusal.reasons.length === 0,
    reasons,
    affected: refusal.affected,
    missingAccounts: refusal.missingAccounts,
  };
}

export type NewEntry = {
  id: string;
  account: string;
  what: string;
  direction: "in" | "out" | null;
  quantity: string;
  value: { amount: string; currency: string } | null;
  at: string;
  status: string | null;
};

function firstText(...values: (string | null | undefined)[]): string {
  for (const value of values)
    if (typeof value === "string" && value.length > 0) return value;
  return "";
}

export function newEntries(rows: PreviewRow[]): NewEntry[] {
  const list = rowObjects(rows);
  const accounts = new Map<string, string>();
  const instruments = new Map<string, InstrumentSource>();
  for (const row of list) {
    if (row.type !== "source_entity") continue;
    const member = text(row.member_id);
    const local = text(row.local_id);
    if (member === null || local === null) continue;
    const key = `${member}|${local}`;
    if (row.entity_kind === "account") {
      const source = object(row.source);
      const label = firstText(text(source?.label), local);
      accounts.set(key, label);
    } else if (row.entity_kind === "instrument") {
      const source = object(row.source) as InstrumentSource | null;
      if (source) instruments.set(key, source);
    }
  }
  function assetName(member: string, local: string): string {
    const source = instruments.get(`${member}|${local}`);
    if (!source) return local;
    return firstText(source.symbol, source.ticker, source.currency) || local;
  }
  function accountName(member: string, local: string): string {
    return accounts.get(`${member}|${local}`) ?? local;
  }

  const entries: NewEntry[] = [];
  for (const row of list) {
    if (row.type !== "fact") continue;
    if (row.collection !== "records" || row.action !== "append") continue;
    const member = text(row.member_id);
    const record = object(row.record);
    if (member === null || !record) continue;
    const recordType = record.record_type;
    const sourceAccount = firstText(text(record.source_account_local_id));
    const account = accountName(member, sourceAccount);
    const id = firstText(text(row.local_id));
    if (recordType === "position") {
      const asOf = object(record.as_of);
      const value = object(record.market_value);
      entries.push({
        id,
        account,
        what: firstText(text(record.name)),
        direction: null,
        quantity: firstText(text(record.quantity)),
        value:
          value &&
          typeof value.amount === "string" &&
          typeof value.currency === "string"
            ? { amount: value.amount, currency: value.currency }
            : null,
        at: firstText(text(asOf?.token)),
        status: null,
      });
    } else if (recordType === "activity") {
      const eventTime = object(record.event_time);
      const legs = Array.isArray(record.legs) ? record.legs : [];
      const cashFlow = object(record.cash_flow);
      const cashAmount = object(cashFlow?.cash_amount);
      let quantity = "";
      if (legs.length > 0) {
        quantity = legs
          .map((legValue) => {
            const leg = object(legValue) ?? {};
            const amount = firstText(text(leg.quantity));
            const asset = assetName(
              member,
              firstText(text(leg.asset_local_id)),
            );
            return asset ? `${amount} ${asset}` : amount;
          })
          .join(", ");
      } else if (cashAmount) {
        quantity = `${firstText(text(cashAmount.amount))} ${firstText(
          text(cashAmount.currency),
        )}`;
      }
      const direction =
        legs.length === 0 &&
        cashFlow &&
        (cashFlow.direction === "in" || cashFlow.direction === "out")
          ? cashFlow.direction
          : null;
      entries.push({
        id,
        account,
        what: firstText(text(record.kind)),
        direction,
        quantity,
        value: null,
        at: firstText(text(eventTime?.token)),
        status: text(record.status),
      });
    }
  }
  return entries;
}

export type Counts = { records: number; supporting: number; saved: number };

export function counts(rows: PreviewRow[]): Counts {
  const result = { records: 0, supporting: 0, saved: 0 };
  for (const row of rowObjects(rows)) {
    if (row.type !== "fact") continue;
    if (row.action === "append")
      row.collection === "records"
        ? (result.records += 1)
        : (result.supporting += 1);
    else if (row.action === "duplicate") result.saved += 1;
  }
  return result;
}

export function destination(roles: readonly string[]): string {
  const unique = new Set(roles);
  if (unique.size === 1 && unique.has("investment")) return "/app/investments";
  if (
    unique.size > 0 &&
    [...unique].every((role) => role === "crypto" || role === "funding")
  )
    return "/app/crypto";
  return "/app/total";
}

export type FailureAction =
  "file" | "restart" | "history" | "sources" | "wait" | "retry";
export type FailureAt = "create" | "upload" | "member" | "review" | "confirm";
export type Failure = { message: Message; action: FailureAction };

export function importFailure(code: string, at: FailureAt): Failure {
  switch (code) {
    case "import_invalid":
    case "import_evidence_unsupported":
    case "invalid_input":
      return { message: "app011j.error.format", action: "file" };
    case "import_limit":
      return at === "create"
        ? { message: "app011j.error.limitCreate", action: "history" }
        : { message: "app011j.error.limitFile", action: "file" };
    case "import_busy":
    case "rate_limited":
    case "authentication_busy":
      return { message: "app011j.error.busy", action: "wait" };
    case "import_stale":
    case "import_expired":
    case "import_conflict":
    case "import_mapping_required":
      return { message: "app011j.error.stale", action: "restart" };
    case "source_unavailable":
    case "source_repreview_required":
      return { message: "app011j.error.source", action: "sources" };
    case "import_runner_unavailable":
    case "instance_not_ready":
    case "source_catalog_unavailable":
    case "import_cleanup_pending":
      return { message: "app011j.error.unavailable", action: "wait" };
    case "import_operation_conflict":
      return { message: "app011j.error.operation", action: "retry" };
    default:
      return { message: "app011j.error.general", action: "retry" };
  }
}
