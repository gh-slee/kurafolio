import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import en from "../../src/locales/en-CA.json" with { type: "json" };
import tw from "../../src/locales/zh-TW.json" with { type: "json" };
import cn from "../../src/locales/zh-CN.json" with { type: "json" };
import type {
  ActivityRecord,
  FactRow,
  MemberResult,
  PositionRecord,
  PreviewPage,
  PreviewRow,
  SetList,
  SetResult,
  SetState,
  SourceEntityRow,
  Target,
  TargetCandidateRow,
} from "../../src/v2/imports-model";
import type {
  Capability,
  CatalogItem,
  SourceConnection,
} from "../../src/v2/sources-model";

// Stateful synthetic fake of the V2 source and ingestion routes. Every value
// is invented; no real provider, account, portfolio or file is represented.
const CSRF = "c".repeat(64);
const HASH = "a".repeat(64);
const realm = {
  incarnation: "00000000-0000-4000-8000-0000000000aa",
  restore_epoch: "0",
};
const BASE_TIME = "2026-12-31T12:00:00Z";
const FUTURE = "2030-01-01T00:00:00Z";
const PAST = "2020-01-01T00:00:00Z";
const MAX_FILE_BYTES = 10_485_760;
const catalogs = { "en-CA": en, "zh-TW": tw, "zh-CN": cn };
type LocaleCode = keyof typeof catalogs;
type AccountRole = "investment" | "crypto" | "funding";

const instant = (token = FUTURE) => ({
  tag: "instant" as const,
  token,
  zone: null,
  fractional_digits: 0,
});
const bump = (value: string) => String(Number(value) + 1);

function errorResponse(route: Route, status: number, code: string) {
  return route.fulfill({
    status,
    json: {
      error: {
        code,
        message: "synthetic",
        request_id: "0".repeat(32),
      },
    },
  });
}

function fileCapability(overrides: Partial<Capability> = {}): Capability {
  return {
    capability: "FILE_IMPORT",
    active_installation_id: HASH,
    availability_generation: "1",
    adapter_id: "example.adapter",
    package_version: "1.4.0",
    format_versions: ["orders-v1"],
    domain_contract_version: 1,
    parser_api_version: 2,
    enablement: {
      enabled: true,
      installation_id: HASH,
      revision: "2",
      generation: "1",
    },
    status: "ENABLED",
    reason: null,
    connection_count: 1,
    ...overrides,
  };
}

function disabledCapability(): Capability {
  return fileCapability({
    status: "DISABLED",
    enablement: {
      enabled: false,
      installation_id: null,
      revision: "0",
      generation: "0",
    },
    connection_count: 0,
  });
}

function source(
  pluginId: string,
  displayName: string,
  capability: Capability,
  docsUrl: string | null = "https://example.com/docs/exchange",
): CatalogItem {
  return {
    plugin_id: pluginId,
    provider_id: pluginId,
    display_name: displayName,
    publisher_label: "Kurafolio maintainers",
    docs_url: docsUrl,
    capabilities: [capability],
  };
}

function connection(
  id: string,
  pluginId: string,
  label: string,
  enabled = true,
): SourceConnection {
  return {
    id,
    connection_version: HASH,
    plugin_id: pluginId,
    provider_id: pluginId,
    capability: "FILE_IMPORT",
    installation_id: HASH,
    availability_generation: "1",
    display_label: label,
    parser_source_alias: null,
    enabled,
    revision: "1",
    generation: "1",
    status: enabled ? "ENABLED" : "DISABLED",
    reason: null,
  };
}

function defaultExchange(): CatalogItem {
  return source(
    "example.exchange",
    "Example Exchange",
    fileCapability({ format_versions: ["orders-v1"] }),
    "https://example.com/docs/exchange",
  );
}
function defaultExchangeConnection(): SourceConnection {
  return connection(
    "00000000-0000-4000-8000-000000000301",
    "example.exchange",
    "Example orders",
  );
}
function defaultBrokerage(): CatalogItem {
  return source(
    "example.brokerage",
    "Example Brokerage",
    disabledCapability(),
    null,
  );
}
function defaultBrokerageConnection(): SourceConnection {
  return connection(
    "00000000-0000-4000-8000-000000000101",
    "example.brokerage",
    "Example TFSA",
    false,
  );
}

function accountEntity(
  local: string,
  label: string,
  role: AccountRole = "investment",
  masked: string | null = null,
): Extract<SourceEntityRow, { entity_kind: "account" }> {
  return {
    type: "source_entity",
    member_id: "member",
    entity_kind: "account",
    local_id: local,
    source: {
      category: "brokerage",
      role,
      label,
      masked_identifier: masked,
    },
  };
}

function instrumentEntity(
  local: string,
  symbol: string | null,
  currency: string | null = "CAD",
  kind = "SECURITY",
): Extract<SourceEntityRow, { entity_kind: "instrument" }> {
  return {
    type: "source_entity",
    member_id: "member",
    entity_kind: "instrument",
    local_id: local,
    source: {
      kind,
      symbol,
      ticker: null,
      mic: null,
      currency,
    },
  };
}

function proposedCandidate(
  entity: SourceEntityRow,
  suffix = "",
): TargetCandidateRow {
  return {
    type: "target_candidate",
    candidate: {
      member_id: entity.member_id,
      entity_kind: entity.entity_kind,
      local_id: entity.local_id,
      target: {
        mode: "proposed",
        id: `proposed-${entity.local_id}${suffix}`,
        version: HASH,
      },
    },
  };
}

function existingCandidate(
  entity: SourceEntityRow,
  id: string,
): TargetCandidateRow {
  return {
    type: "target_candidate",
    candidate: {
      member_id: entity.member_id,
      entity_kind: entity.entity_kind,
      local_id: entity.local_id,
      target: { mode: "existing", id, version: HASH },
    },
  };
}

function chosenCandidate(
  entity: SourceEntityRow,
  target: Target,
): TargetCandidateRow {
  return {
    type: "target_candidate",
    candidate: {
      member_id: entity.member_id,
      entity_kind: entity.entity_kind,
      local_id: entity.local_id,
      target,
    },
  };
}

function positionRecord(
  account: string,
  asset: string,
  name: string,
  quantity: string,
  marketValue: { amount: string; currency: string } | null,
  asOf = "2026-12-01T00:00:00Z",
): PositionRecord {
  return {
    record_type: "position",
    source_account_local_id: account,
    asset_local_id: asset,
    name,
    quantity,
    market_value: marketValue,
    as_of: { token: asOf },
  };
}

function activityRecord(
  account: string,
  kind: string,
  quantity: string[] = [],
  cashFlow: ActivityRecord["cash_flow"] = null,
  eventTime = "2026-12-02T15:00:00Z",
  status = "completed",
): ActivityRecord {
  const legs = quantity.length
    ? [
        {
          account_local_id: account,
          asset_local_id: "2",
          quantity: quantity[0],
          role: "PAYMENT",
        },
        {
          account_local_id: account,
          asset_local_id: "3",
          quantity: quantity[1],
          role: "ACQUISITION",
        },
      ]
    : [];
  return {
    record_type: "activity",
    source_account_local_id: account,
    event_time: { token: eventTime },
    kind,
    source_type: "order",
    status,
    legs,
    cash_flow: cashFlow,
  };
}

function factRow(
  collection: FactRow["collection"],
  localId: string,
  overrides: Partial<FactRow> = {},
): FactRow {
  return {
    type: "fact",
    member_id: "member",
    collection,
    local_id: localId,
    action: "append",
    record: null,
    scope: null,
    required_decision: null,
    ...overrides,
  };
}

function previewPage(
  id: string,
  rows: PreviewRow[],
  state: SetState,
  overrides: Partial<PreviewPage> = {},
): PreviewPage {
  return {
    id,
    set_id: "synthetic-set",
    set_revision: "2",
    state,
    preview_digest: state === "READY" ? HASH : null,
    expires_at: instant(FUTURE),
    rows,
    next_cursor: null,
    can_confirm: state === "READY",
    ...overrides,
  };
}

function memberState(
  state: MemberResult["state"],
  errorCode: string | null = null,
): MemberResult {
  return {
    id: "member",
    ordinal: 0,
    connection_id: "00000000-0000-4000-8000-000000000301",
    installation_id: HASH,
    format_version: "orders-v1",
    state,
    error_code: errorCode,
    cleanup_state: "not_needed",
  };
}

type Flow = {
  matchingPages?: PreviewPage[];
  reviewPages?: PreviewPage[];
  uploadAction?: "normal" | "lose" | "error";
  uploadError?: {
    status: number;
    code: string;
    reject?: boolean;
    receiving?: boolean;
  };
  decideError?: { status: number; code: string };
  confirmError?: { status: number; code: string };
  confirmFailures?: { status: number; code: string; commit?: boolean }[];
  confirmNoChange?: boolean;
  confirmLost?: boolean;
  previewBusy?: { previewId: string; cursor: string };
};

type Fake = {
  sources: CatalogItem[];
  connections: SourceConnection[];
  preferences?: {
    locale: LocaleCode;
    time_zone: string;
    reporting_currency: string;
    revision: number;
  };
  previews: Map<string, PreviewPage[]>;
  previewFlows: Map<string, Flow>;
  sets: Map<string, SetResult>;
  setFlows: Map<string, Flow>;
  historyPages: SetList[];
  historyRequests: number;
  historyGate?: () => Promise<void>;
  analysisRequests: { scope: string; currency: string }[];
  onGetHistory?: (page: SetList) => void;
  historyError?: { status: number; code: string };
  createError?: { status: number; code: string };
  cancelError?: { status: number; code: string };
  cancelGate?: () => Promise<void>;
  confirmGate?: () => Promise<void>;
  nextFlow: Flow;
  nextSetNumber: number;
  nextMemberNumber: number;
  previewNumber: number;
  creates: Record<string, unknown>[];
  decides: { setId: string; body: Record<string, unknown> }[];
  confirms: { previewId: string; body: Record<string, unknown> }[];
  uploads: {
    setId: string;
    memberId: string;
    size: number;
    contentType: string;
  }[];
  cancels: { setId: string; body: Record<string, unknown> }[];
  receipts: Map<string, { id: string; no_change: boolean }>;
  savedCount: number;
  receiptNumber: number;
  events: string[];
  setReads: number;
  setReadFailures: { status: number; code: string }[];
  previewRequests: string[];
  previewBusyDone: boolean;
  onGetSet?: (set: SetResult) => void;
};

function newFake(overrides: Partial<Fake> = {}): Fake {
  return {
    sources: [defaultBrokerage(), defaultExchange()],
    connections: [defaultBrokerageConnection(), defaultExchangeConnection()],
    previews: new Map(),
    previewFlows: new Map(),
    sets: new Map(),
    setFlows: new Map(),
    historyPages: [{ items: [], next_cursor: null }],
    historyRequests: 0,
    analysisRequests: [],
    nextFlow: {},
    nextSetNumber: 1,
    nextMemberNumber: 1,
    previewNumber: 1,
    creates: [],
    decides: [],
    confirms: [],
    uploads: [],
    cancels: [],
    receipts: new Map(),
    savedCount: 0,
    receiptNumber: 1,
    events: [],
    setReads: 0,
    setReadFailures: [],
    previewRequests: [],
    previewBusyDone: false,
    ...overrides,
  };
}

function registerFlow(fake: Fake, flow: Flow): Flow {
  for (const pages of [flow.matchingPages, flow.reviewPages]) {
    if (!pages) continue;
    for (const page of pages) {
      fake.previews.set(page.id, pages);
      fake.previewFlows.set(page.id, flow);
    }
  }
  return flow;
}

function nextSetId(fake: Fake): string {
  return `00000000-0000-4000-8000-${String(fake.nextSetNumber++).padStart(12, "0")}`;
}
function nextMemberId(fake: Fake): string {
  return `00000000-0000-4000-8000-9${String(fake.nextMemberNumber++).padStart(11, "0")}`;
}

function createSetRecord(
  fake: Fake,
  options: {
    state?: SetState;
    preview_id?: string | null;
    expires_at?: ReturnType<typeof instant>;
    created_at?: ReturnType<typeof instant>;
    revision?: string;
    memberState?: MemberResult["state"];
    memberError?: string | null;
    connectionId?: string;
    flow?: Flow;
  } = {},
): SetResult {
  const id = nextSetId(fake);
  const memberId = nextMemberId(fake);
  const set: SetResult = {
    id,
    state: options.state ?? "RECEIVING",
    revision: options.revision ?? "1",
    created_at: options.created_at ?? instant(BASE_TIME),
    expires_at: options.expires_at ?? instant(FUTURE),
    members: [
      {
        ...memberState(options.memberState ?? "waiting", options.memberError),
        id: memberId,
        connection_id:
          options.connectionId ?? "00000000-0000-4000-8000-000000000301",
      },
    ],
    preview_id: options.preview_id ?? null,
    receipt_id: null,
    cleanup_state: "not_needed",
  };
  fake.sets.set(id, set);
  if (options.flow) {
    const flow = registerFlow(fake, options.flow);
    fake.setFlows.set(id, flow);
  }
  return set;
}

function seedSet(
  fake: Fake,
  options: {
    rows?: PreviewRow[];
    state?: "READY" | "CONFLICT" | "NEEDS_MAPPING" | SetState;
    pages?: PreviewPage[];
    pageState?: "READY" | "CONFLICT" | "NEEDS_MAPPING";
    canConfirm?: boolean;
    previewDigest?: string | null;
    expiresAt?: string;
    revision?: string;
    createdAt?: string;
    flow?: Partial<Flow>;
    setState?: SetState;
    memberState?: MemberResult["state"];
    memberError?: string | null;
    previewId?: string;
  } = {},
): { set: SetResult; page: PreviewPage; flow: Flow } {
  const state = options.pageState ?? "READY";
  const previewId = options.previewId ?? `pv-${fake.previewNumber++}`;
  const pages = options.pages ?? [
    previewPage(previewId, options.rows ?? [], state, {
      can_confirm: options.canConfirm ?? (state === "READY" ? true : false),
      preview_digest:
        options.previewDigest !== undefined
          ? options.previewDigest
          : state === "READY"
            ? HASH
            : null,
    }),
  ];
  const flow: Flow = registerFlow(fake, {
    reviewPages: pages,
    ...(options.flow ?? {}),
  });
  const set = createSetRecord(fake, {
    state: options.setState ?? state,
    preview_id: pages[0]?.id ?? null,
    expires_at: instant(options.expiresAt ?? FUTURE),
    created_at: instant(options.createdAt ?? BASE_TIME),
    revision: options.revision ?? "3",
    memberState: options.memberState ?? "admitted",
    memberError: options.memberError ?? null,
    flow,
  });
  return { set, page: pages[0], flow };
}

function advanceAfterUpload(set: SetResult, flow: Flow) {
  set.revision = bump(set.revision);
  if (set.members[0]) set.members[0].state = "admitted";
  if (flow.matchingPages?.length) {
    set.state = "NEEDS_MAPPING";
    set.preview_id = flow.matchingPages[0].id;
  } else if (flow.reviewPages?.length) {
    set.state = flow.reviewPages[0].state;
    set.preview_id = flow.reviewPages[0].id;
  } else {
    set.state = "NEEDS_MAPPING";
    set.preview_id = null;
  }
}

function seedReadyReview(
  fake: Fake,
  rows: PreviewRow[],
  options: {
    pageState?: "READY" | "CONFLICT" | "NEEDS_MAPPING";
    setState?: SetState;
    canConfirm?: boolean;
    previewDigest?: string | null;
    flow?: Partial<Flow>;
    expiresAt?: string;
    pages?: PreviewPage[];
    memberState?: MemberResult["state"];
  } = {},
) {
  const pageState = options.pageState ?? "READY";
  const previewId = `pv-${fake.previewNumber++}`;
  const pages = options.pages ?? [
    previewPage(previewId, rows, pageState, {
      can_confirm: options.canConfirm ?? (pageState === "READY" ? true : false),
      preview_digest:
        options.previewDigest !== undefined
          ? options.previewDigest
          : pageState === "READY"
            ? HASH
            : null,
    }),
  ];
  const page = pages[0];
  const flow: Flow = registerFlow(fake, {
    reviewPages: pages,
    ...(options.flow ?? {}),
  });
  const set = createSetRecord(fake, {
    state: options.setState ?? pageState,
    preview_id: page.id,
    expires_at: instant(options.expiresAt ?? FUTURE),
    revision: "3",
    memberState: options.memberState ?? "admitted",
    flow,
  });
  return { set, page, flow };
}

async function mockV2(page: Page, fake: Fake) {
  await page.route("**/api/v2/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace("/api/v2", "");
    const method = request.method();
    fake.events.push(`${method} ${path}${url.search}`);
    if (method === "GET" && path === "/auth/csrf") {
      return route.fulfill({
        json: { authenticated: true, csrf_token: CSRF },
      });
    }
    if (method === "GET" && path === "/me") {
      return route.fulfill({
        json: {
          authenticated: true,
          user: {
            id: "00000000-0000-4000-8000-000000000002",
            username: "example-member",
            role: "member",
          },
          portfolio: { id: "00000000-0000-4000-8000-0000000000ff" },
        },
      });
    }
    if (path === "/auth/activity") {
      return route.fulfill({ status: 204 });
    }
    if (path === "/me/preferences") {
      if (!fake.preferences) return errorResponse(route, 404, "not_found");
      if (method === "PUT") {
        const body = request.postDataJSON() as Record<string, unknown>;
        fake.preferences = {
          ...fake.preferences,
          locale: (body.locale as LocaleCode) ?? fake.preferences.locale,
          time_zone: (body.time_zone as string) ?? fake.preferences.time_zone,
          reporting_currency:
            (body.reporting_currency as string) ??
            fake.preferences.reporting_currency,
          revision: fake.preferences.revision + 1,
        };
      }
      return route.fulfill({ json: fake.preferences });
    }
    if (method === "GET" && path === "/sources") {
      return route.fulfill({
        json: {
          items: fake.sources,
          next_after: null,
          catalog_revision: "1",
          state_revision: "1",
          realm,
        },
      });
    }
    if (method === "GET" && path === "/source-connections") {
      return route.fulfill({
        json: {
          items: fake.connections,
          next_after: null,
          catalog_revision: "1",
          state_revision: "1",
          realm,
        },
      });
    }
    const mutating = method === "POST" || method === "PUT";
    if (mutating && request.headers()["x-csrf-token"] !== CSRF) {
      return errorResponse(route, 403, "csrf_rejected");
    }
    if (method === "GET" && path === "/analysis/securities") {
      const currency = url.searchParams.get("currency") ?? "CAD";
      fake.analysisRequests.push({ scope: "securities", currency });
      const none = {
        status: "unavailable",
        known_subtotal: null,
        complete_total: null,
        counted_count: 0,
        position_count: 0,
        reasons: ["no_positions"],
      };
      return route.fulfill({
        json: {
          scope: "securities",
          contract_version: 1,
          report_currency: currency === "USD" ? "USD" : "CAD",
          calculation_id: "synthetic-empty",
          fact_generation: { accepted: "0", mapping: "0" },
          references: {
            btc: {
              status: "unavailable",
              as_of: null,
              price: null,
              source: null,
            },
            fx: [],
          },
          valuation_time: BASE_TIME,
          assumptions: [],
          gaps: [],
          rows: [],
          observations: [],
          lines: [
            { asset_class: "securities", native_known: [], value: none },
            { asset_class: "cash", native_known: [], value: none },
          ],
          value: none,
          cost: none,
          unrealized_gain: none,
        },
      });
    }
    if (method === "GET" && path === "/import-sets") {
      fake.historyRequests += 1;
      if (fake.historyGate) await fake.historyGate();
      if (fake.historyError)
        return errorResponse(
          route,
          fake.historyError.status,
          fake.historyError.code,
        );
      const cursor = url.searchParams.get("cursor");
      const pages =
        fake.historyPages.length > 0
          ? fake.historyPages
          : [{ items: [], next_cursor: null }];
      const pageData = !cursor
        ? pages[0]
        : (pages[Number(cursor.replace("next-", "")) || 1] ?? {
            items: [],
            next_cursor: null,
          });
      fake.onGetHistory?.(pageData);
      return route.fulfill({ json: pageData });
    }
    if (method === "POST" && path === "/import-sets") {
      if (fake.createError)
        return errorResponse(
          route,
          fake.createError.status,
          fake.createError.code,
        );
      const body = request.postDataJSON() as Record<string, unknown>;
      fake.creates.push(body);
      const members = Array.isArray(body.members)
        ? (body.members as Record<string, unknown>[])
        : [];
      const first = members[0] ?? {};
      const flow = registerFlow(fake, fake.nextFlow ?? {});
      const set = createSetRecord(fake, {
        state: "RECEIVING",
        revision: "1",
        memberState: "waiting",
        connectionId:
          typeof first.connection_id === "string"
            ? first.connection_id
            : undefined,
        flow,
      });
      if (set.members[0]) {
        set.members[0].installation_id =
          typeof first.installation_id === "string"
            ? first.installation_id
            : HASH;
        set.members[0].format_version =
          typeof first.format_version === "string"
            ? first.format_version
            : "orders-v1";
      }
      return route.fulfill({ status: 201, json: set });
    }
    const uploadMatch = path.match(
      /^\/import-sets\/([^/]+)\/members\/([^/]+)\/raw$/,
    );
    if (method === "PUT" && uploadMatch) {
      const [, setId, memberId] = uploadMatch;
      const set = fake.sets.get(setId);
      if (!set) return errorResponse(route, 404, "not_found");
      const size = Number(request.headers()["content-length"] ?? "0");
      fake.uploads.push({
        setId,
        memberId,
        size,
        contentType: request.headers()["content-type"] ?? "",
      });
      const flow = fake.setFlows.get(setId) ?? {};
      if (flow.uploadAction === "error" && flow.uploadError) {
        if (flow.uploadError.receiving && !flow.uploadError.reject) {
          set.state = "RECEIVING";
          set.revision = bump(set.revision);
          if (set.members[0]) set.members[0].state = "receiving";
        }
        if (flow.uploadError.reject) {
          set.state = "REJECTED";
          set.revision = bump(set.revision);
          set.cleanup_state = "pending";
          if (set.members[0]) {
            set.members[0].state = "rejected";
            set.members[0].error_code = flow.uploadError.code;
            set.members[0].cleanup_state = "pending";
          }
        }
        return errorResponse(
          route,
          flow.uploadError.status,
          flow.uploadError.code,
        );
      }
      if (flow.uploadAction === "lose") {
        advanceAfterUpload(set, flow);
        return route.abort("connectionreset");
      }
      advanceAfterUpload(set, flow);
      return route.fulfill({ status: 202, json: set });
    }
    const decideMatch = path.match(/^\/import-sets\/([^/]+)\/decisions$/);
    if (method === "PUT" && decideMatch) {
      const [, setId] = decideMatch;
      const set = fake.sets.get(setId);
      if (!set) return errorResponse(route, 404, "not_found");
      const body = request.postDataJSON() as Record<string, unknown>;
      fake.decides.push({ setId, body });
      const flow = fake.setFlows.get(setId) ?? {};
      if (flow.decideError)
        return errorResponse(
          route,
          flow.decideError.status,
          flow.decideError.code,
        );
      set.revision = bump(set.revision);
      if (flow.reviewPages?.length) {
        set.state = flow.reviewPages[0].state;
        set.preview_id = flow.reviewPages[0].id;
      } else {
        set.state = "RECEIVING";
        set.preview_id = null;
      }
      if (set.members[0]) set.members[0].state = "admitted";
      return route.fulfill({ status: 202, json: set });
    }
    const cancelMatch = path.match(/^\/import-sets\/([^/]+)\/cancel$/);
    if (method === "POST" && cancelMatch) {
      const [, setId] = cancelMatch;
      const set = fake.sets.get(setId);
      if (!set) return errorResponse(route, 404, "not_found");
      const body = request.postDataJSON() as Record<string, unknown>;
      fake.cancels.push({ setId, body });
      if (fake.cancelError)
        return errorResponse(
          route,
          fake.cancelError.status,
          fake.cancelError.code,
        );
      if (body.expected_set_revision !== set.revision)
        return errorResponse(route, 409, "import_stale");
      if (set.state !== "COMMITTED") {
        set.state = "CANCELLED";
        set.revision = bump(set.revision);
        set.cleanup_state = "pending";
        if (set.members[0]) {
          set.members[0].state = "cancelled";
          set.members[0].cleanup_state = "pending";
        }
      }
      for (const pageData of fake.historyPages) {
        pageData.items = pageData.items.map((item) =>
          item.id === setId ? { ...set } : item,
        );
      }
      if (fake.cancelGate) await fake.cancelGate();
      return route.fulfill({ json: set });
    }
    const setMatch = path.match(/^\/import-sets\/([^/]+)$/);
    if (method === "GET" && setMatch) {
      const [, setId] = setMatch;
      const set = fake.sets.get(setId);
      if (!set) return errorResponse(route, 404, "not_found");
      fake.setReads += 1;
      const failure = fake.setReadFailures?.shift();
      if (failure) return errorResponse(route, failure.status, failure.code);
      fake.onGetSet?.(set);
      return route.fulfill({ json: set });
    }
    const confirmMatch = path.match(/^\/import-previews\/([^/]+)\/confirm$/);
    if (method === "POST" && confirmMatch) {
      const [, previewId] = confirmMatch;
      const body = request.postDataJSON() as Record<string, unknown>;
      fake.confirms.push({ previewId, body });
      if (fake.confirmGate) await fake.confirmGate();
      const flow = fake.previewFlows.get(previewId) ?? {};
      const failure = flow.confirmFailures?.shift();
      if (failure) {
        if (failure.commit) {
          const set = [...fake.sets.values()].find(
            (item) => item.preview_id === previewId,
          );
          if (set) {
            set.state = "COMMITTED";
            set.revision = bump(set.revision);
            if (set.members[0]) set.members[0].state = "committed";
          }
        }
        return errorResponse(route, failure.status, failure.code);
      }
      if (flow.confirmError)
        return errorResponse(
          route,
          flow.confirmError.status,
          flow.confirmError.code,
        );
      const operation = String(body.operation_id);
      const existing = fake.receipts.get(operation);
      if (existing) return route.fulfill({ json: existing });
      const receipt = {
        id: `receipt-${fake.receiptNumber++}`,
        no_change: flow.confirmNoChange ?? false,
      };
      fake.receipts.set(operation, receipt);
      fake.savedCount += 1;
      const set = [...fake.sets.values()].find(
        (item) => item.preview_id === previewId,
      );
      if (set) {
        set.state = "COMMITTED";
        set.revision = bump(set.revision);
        set.receipt_id = receipt.id;
        if (set.members[0]) set.members[0].state = "committed";
      }
      if (flow.confirmLost) return route.abort("connectionreset");
      return route.fulfill({ json: receipt });
    }
    const previewMatch = path.match(/^\/import-previews\/([^/]+)$/);
    if (method === "GET" && previewMatch) {
      const [, previewId] = previewMatch;
      const pages = fake.previews.get(previewId);
      if (!pages) return errorResponse(route, 404, "not_found");
      const cursor = url.searchParams.get("cursor") ?? "";
      fake.previewRequests.push(`${previewId}?cursor=${cursor}`);
      const flow = fake.previewFlows.get(previewId) ?? {};
      if (
        flow.previewBusy &&
        flow.previewBusy.previewId === previewId &&
        flow.previewBusy.cursor === cursor &&
        !fake.previewBusyDone
      ) {
        fake.previewBusyDone = true;
        return errorResponse(route, 429, "import_busy");
      }
      const index = cursor ? Number(cursor) : 0;
      const pageData = pages[index];
      if (!pageData) return errorResponse(route, 404, "not_found");
      return route.fulfill({ json: pageData });
    }
    return errorResponse(route, 404, "not_found");
  });
}

async function expectAccessible(page: Page) {
  await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
  expect(
    (
      await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21aa"])
        .analyze()
    ).violations,
  ).toEqual([]);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
}

function uploadFile(
  name = "synthetic.csv",
  size?: number,
  text = "synthetic,csv\n",
) {
  return {
    name,
    mimeType: "text/csv",
    buffer: size === undefined ? Buffer.from(text) : Buffer.alloc(size),
  };
}

async function chooseFileAndUpload(page: Page, file = uploadFile()) {
  await expect(page.getByLabel("File")).toBeVisible();
  await page.getByLabel("File").setInputFiles(file);
  await page.getByRole("button", { name: "Upload and review" }).click();
}

async function finishFirstImport(
  page: Page,
  fake: Fake,
  role: AccountRole,
  expectedPath: string,
) {
  const account = accountEntity("1", "Example TFSA", role);
  const assets = [
    instrumentEntity("2", "CASH", "CAD"),
    instrumentEntity("3", "XEQT"),
    instrumentEntity("4", "VEQT"),
  ];
  const entities = [account, ...assets];
  const matchingRows: PreviewRow[] = [
    ...entities,
    ...entities.map((entity) => proposedCandidate(entity)),
  ];
  const reviewRows: PreviewRow[] = [
    ...entities,
    ...entities.map((entity) => proposedCandidate(entity)),
    factRow("records", "20", {
      record: positionRecord("1", "2", "Cash", "100.00", {
        amount: "100.00",
        currency: "CAD",
      }),
    }),
    factRow("records", "21", {
      record: positionRecord("1", "3", "Example ETF", "10", {
        amount: "250.00",
        currency: "CAD",
      }),
    }),
    factRow("records", "22", {
      record: positionRecord("1", "4", "Example ETF 2", "5", {
        amount: "125.00",
        currency: "CAD",
      }),
    }),
  ];
  fake.nextFlow = registerFlow(fake, {
    matchingPages: [
      previewPage(`pv-match-${role}`, matchingRows, "NEEDS_MAPPING"),
    ],
    reviewPages: [previewPage(`pv-review-${role}`, reviewRows, "READY")],
  });
  await page.goto("/app/import");
  await chooseFileAndUpload(page);
  await expect(
    page.getByRole("heading", { name: "Check this file" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Check this file" }).click();
  await expect(
    page.getByRole("heading", { name: "Review this file" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(
    page.getByRole("heading", { name: "Confirm this import" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Save import" }).click();
  await expect(page).toHaveURL(new RegExp(`${expectedPath}$`));
}

test.describe("AC-APP-011J-01 first import and destination", () => {
  test("a new user imports and reaches the matching analysis page without snapshot, timestamp or portfolio inputs", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    await finishFirstImport(page, fake, "investment", "/app/investments");
    expect(fake.creates).toHaveLength(1);
    expect(fake.creates[0]).toMatchObject({
      members: [
        {
          connection_id: "00000000-0000-4000-8000-000000000301",
          installation_id: HASH,
          format_version: "orders-v1",
          declared_bytes: expect.any(Number),
        },
      ],
    });
    expect(Object.keys(fake.creates[0]).sort()).toEqual([
      "members",
      "operation_id",
    ]);
    expect(
      Object.keys(
        (fake.creates[0].members as Record<string, unknown>[])[0],
      ).sort(),
    ).toEqual([
      "connection_id",
      "declared_bytes",
      "format_version",
      "installation_id",
    ]);
    expect(fake.decides).toHaveLength(1);
    const decisions = fake.decides[0].body.decisions as Record<string, unknown>;
    expect(decisions.version).toBe(2);
    expect(decisions.mappings).toHaveLength(4);
    expect(decisions.new_entities).toHaveLength(4);
    const allBodies = JSON.stringify({
      creates: fake.creates,
      decides: fake.decides,
      confirms: fake.confirms,
      uploads: fake.uploads,
    }).toLowerCase();
    for (const forbidden of ["snapshot", "timestamp", "portfolio"]) {
      expect(allBodies).not.toContain(forbidden);
    }
    // The same flow with a crypto account and with a funding account.
    for (const [role, path] of [
      ["crypto", "/app/crypto"],
      ["funding", "/app/crypto"],
    ] as const) {
      fake.sets.clear();
      fake.setFlows.clear();
      fake.previews.clear();
      fake.previewFlows.clear();
      fake.creates = [];
      fake.decides = [];
      fake.confirms = [];
      fake.uploads = [];
      fake.receipts.clear();
      await finishFirstImport(page, fake, role, path);
    }
  });
});

test("AC-APP-011J-02 review lists new entries with unknown values and names new entities", async ({
  page,
}) => {
  const fake = newFake();
  const account = accountEntity("1", "Example TFSA");
  const cash = instrumentEntity("2", null, "CAD", "CASH");
  const btc = instrumentEntity("3", "BTC", null, "CRYPTO");
  const etf = instrumentEntity("4", "XEQT");
  const entities = [account, cash, btc, etf];
  const matchingRows: PreviewRow[] = [
    ...entities,
    ...entities.map((entity) => proposedCandidate(entity)),
  ];
  const reviewRows: PreviewRow[] = [
    ...entities,
    ...entities.map((entity) => proposedCandidate(entity)),
    factRow("records", "20", {
      record: positionRecord("1", "4", "Example ETF with value", "10.0000", {
        amount: "250.00",
        currency: "CAD",
      }),
    }),
    factRow("records", "21", {
      record: positionRecord("1", "4", "Example without value", "2", null),
    }),
    factRow("records", "22", {
      record: positionRecord("1", "2", "Example cash", "100.00", {
        amount: "100.00",
        currency: "CAD",
      }),
    }),
    factRow("records", "23", {
      record: activityRecord("1", "BUY", ["-500", "0.01000000"]),
    }),
    factRow("records", "24", {
      record: activityRecord(
        "1",
        "FUNDING",
        [],
        {
          cash_amount: { amount: "500.00", currency: "CAD" },
          direction: "in",
        },
        "2026-12-03T15:00:00Z",
      ),
    }),
  ];
  fake.nextFlow = registerFlow(fake, {
    matchingPages: [previewPage("pv-match-02", matchingRows, "NEEDS_MAPPING")],
    reviewPages: [previewPage("pv-review-02", reviewRows, "READY")],
  });
  await mockV2(page, fake);
  await page.goto("/app/import");
  await chooseFileAndUpload(page);
  await page.getByRole("button", { name: "Check this file" }).click();
  await expect(
    page.getByRole("heading", { name: "Review this file" }),
  ).toBeVisible();
  const main = page.getByRole("main");
  await expect(main).toContainText("5 new entries");
  await expect(main).toContainText("0 entries already saved");
  // New accounts and securities are named.
  const added = main.locator(".v2-imports-new");
  await expect(added).toContainText("Example TFSA");
  await expect(added).toContainText("XEQT");
  await expect(added).toContainText("BTC");
  // Three position rows, one with an unknown value shown as Unknown.
  const rows = main.locator(".v2-imports-entries tbody tr");
  await expect(rows).toHaveCount(5);
  const unknownRow = rows.filter({ hasText: "Example without value" });
  await expect(unknownRow).toContainText("Unknown");
  await expect(unknownRow).toContainText("2");
  const valuedRow = rows.filter({ hasText: "Example ETF with value" });
  await expect(valuedRow).toContainText("250.00 CAD");
  const buyRow = rows.filter({ hasText: "Buy" });
  await expect(buyRow).toContainText("-500 CAD, 0.01000000 BTC");
  await expect(buyRow).toContainText("Not applicable");
  const depositRow = rows.filter({ hasText: "Funding, money in" });
  await expect(depositRow).toContainText("500.00 CAD");
  await expect(depositRow).toContainText("Completed");
});

test("AC-APP-011J-03 an already imported file says nothing is new and nothing changed", async ({
  page,
}) => {
  const fake = newFake();
  const account = accountEntity("1", "Example TFSA");
  const etf = instrumentEntity("2", "XEQT");
  fake.nextFlow = registerFlow(fake, {
    matchingPages: [
      previewPage(
        "pv-match-03",
        [account, etf, proposedCandidate(account), proposedCandidate(etf)],
        "NEEDS_MAPPING",
      ),
    ],
    reviewPages: [
      previewPage(
        "pv-review-03",
        [
          account,
          etf,
          factRow("records", "20", { action: "duplicate" }),
          factRow("coverage", "21", { action: "duplicate" }),
        ],
        "READY",
      ),
    ],
    confirmNoChange: true,
  });
  await mockV2(page, fake);
  await page.goto("/app/import");
  await chooseFileAndUpload(page);
  await page.getByRole("button", { name: "Check this file" }).click();
  const main = page.getByRole("main");
  await expect(main).toContainText("Everything in this file is already saved.");
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(
    page.getByRole("heading", { name: "Confirm this import" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Save import" }).click();
  await expect(main).toContainText(
    "Nothing changed. Everything in this file was already saved.",
  );
  await expect(page).toHaveURL(/\/app\/import\?set=/);
  await expect(
    main.getByRole("link", { name: "Open your analysis" }),
  ).toHaveAttribute("href", "/app/investments");
  expect(fake.savedCount).toBe(1);
});

test("AC-APP-011J-04 matching asks about each account with no preselection", async ({
  page,
}) => {
  const fake = newFake();
  const a1 = accountEntity("1", "Example TFSA");
  const a2 = accountEntity("2", "Example RRSP");
  const s1 = instrumentEntity("3", "XEQT");
  const s2 = instrumentEntity("4", "VEQT");
  const entities = [a1, a2, s1, s2];
  const matchingRows: PreviewRow[] = [
    ...entities,
    existingCandidate(a1, "saved-account-1"),
    proposedCandidate(a1),
    existingCandidate(a2, "saved-account-2"),
    proposedCandidate(a2),
    existingCandidate(s1, "saved-security-1"),
    proposedCandidate(s1),
    existingCandidate(s2, "saved-security-2"),
    proposedCandidate(s2),
  ];
  const reviewRows: PreviewRow[] = [
    ...entities,
    chosenCandidate(a1, {
      mode: "existing",
      id: "saved-account-1",
      version: HASH,
    }),
    chosenCandidate(a2, {
      mode: "existing",
      id: "saved-account-2",
      version: HASH,
    }),
    chosenCandidate(s1, {
      mode: "existing",
      id: "saved-security-1",
      version: HASH,
    }),
    chosenCandidate(s2, {
      mode: "existing",
      id: "saved-security-2",
      version: HASH,
    }),
    factRow("records", "20", {
      record: positionRecord("1", "3", "Example ETF", "10", {
        amount: "250.00",
        currency: "CAD",
      }),
    }),
  ];
  fake.nextFlow = registerFlow(fake, {
    matchingPages: [previewPage("pv-match-04", matchingRows, "NEEDS_MAPPING")],
    reviewPages: [previewPage("pv-review-04", reviewRows, "READY")],
  });
  await mockV2(page, fake);
  await page.goto("/app/import");
  await chooseFileAndUpload(page);
  await expect(
    page.getByRole("heading", { name: "Check this file" }),
  ).toBeVisible();
  const questions = page.locator("fieldset.v2-imports-question");
  await expect(questions).toHaveCount(2);
  await expect(page.locator('input[type="radio"]:checked')).toHaveCount(0);
  const check = page.getByRole("button", { name: "Check this file" });
  await expect(check).toBeDisabled();
  await questions.nth(0).getByLabel("Yes, the same account").check();
  await expect(check).toBeDisabled();
  await questions.nth(1).getByLabel("Yes, the same account").check();
  await expect(check).toBeEnabled();
  await check.click();
  await expect(
    page.getByRole("heading", { name: "Review this file" }),
  ).toBeVisible();
  expect(fake.decides).toHaveLength(1);
  const decisions = fake.decides[0].body.decisions as {
    mappings: { target: { mode: string } }[];
    new_entities: unknown[];
  };
  expect(decisions.mappings).toHaveLength(4);
  expect(
    decisions.mappings.every((mapping) => mapping.target.mode === "existing"),
  ).toBe(true);
  expect(decisions.new_entities).toEqual([]);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(
    page.getByRole("heading", { name: "Confirm this import" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Save import" }).click();
  await expect(page).toHaveURL(/\/app\/investments$/);
  expect(fake.savedCount).toBe(1);
});

test("AC-APP-011J-05 ambiguous matches are refused without questions or decisions", async ({
  page,
}) => {
  const fake = newFake();
  await mockV2(page, fake);
  const one = accountEntity("1", "Example TFSA");
  const twice = seedReadyReview(
    fake,
    [
      one,
      existingCandidate(one, "saved-1"),
      existingCandidate(one, "saved-2"),
      proposedCandidate(one),
    ],
    { pageState: "NEEDS_MAPPING", setState: "NEEDS_MAPPING" },
  );
  await page.goto(`/app/import?set=${twice.set.id}`);
  await expect(
    page.getByRole("heading", {
      name: "This file cannot be imported yet",
    }),
  ).toBeVisible();
  await expect(page.locator('input[type="radio"]')).toHaveCount(0);
  expect(fake.decides).toEqual([]);

  // Two entries of the file matching the same saved account.
  const left = accountEntity("1", "Example TFSA");
  const right = accountEntity("2", "Example RRSP");
  const shared = seedReadyReview(
    fake,
    [
      left,
      right,
      existingCandidate(left, "saved-shared"),
      proposedCandidate(left),
      existingCandidate(right, "saved-shared"),
      proposedCandidate(right),
    ],
    { pageState: "NEEDS_MAPPING", setState: "NEEDS_MAPPING" },
  );
  await page.goto(`/app/import?set=${shared.set.id}`);
  await expect(
    page.getByRole("heading", {
      name: "This file cannot be imported yet",
    }),
  ).toBeVisible();
  await expect(page.locator('input[type="radio"]')).toHaveCount(0);
  expect(fake.decides).toEqual([]);
});

test.describe("AC-APP-011J-06 refusal panel", () => {
  const cases: {
    name: string;
    rows: PreviewRow[];
    expected: string[];
    affected?: string[];
    pageState?: "READY" | "CONFLICT";
    canConfirm?: boolean;
  }[] = [
    {
      name: "membership parent with an absent account",
      rows: [
        { type: "absent_account", label: "Example TFSA" },
        factRow("membership", "1", {
          action: "conflict",
          required_decision: "parent",
        }),
      ],
      expected: [
        "The file does not include the saved account Example TFSA.",
        "The file would change the saved list of accounts.",
      ],
      affected: ["Account list: 1"],
      pageState: "CONFLICT",
    },
    {
      name: "coverage parent",
      rows: [
        factRow("coverage", "1", {
          action: "conflict",
          required_decision: "parent",
        }),
      ],
      expected: ["The file would change saved order coverage."],
      affected: ["Coverage: 1"],
      pageState: "CONFLICT",
    },
    {
      name: "snapshot authority with children",
      rows: [
        factRow("snapshots", "1", {
          action: "conflict",
          required_decision: "authority",
        }),
        factRow("records", "2", {
          action: "conflict",
          required_decision: "authority",
        }),
        factRow("coverage", "3", {
          action: "conflict",
          required_decision: "authority",
        }),
      ],
      expected: ["The file is older than data already saved."],
      affected: ["Entries: 1", "Coverage: 1", "Snapshots: 1"],
      pageState: "CONFLICT",
    },
    {
      name: "record identity and unsupported conflicts",
      rows: [
        factRow("records", "1", {
          action: "conflict",
          required_decision: "identity",
        }),
        factRow("records", "2", {
          action: "conflict",
          required_decision: "unsupported",
        }),
      ],
      expected: [
        "The file would change, replace, close or contradict data already saved.",
      ],
      affected: ["Entries: 2"],
      pageState: "CONFLICT",
    },
    {
      name: "competing streams",
      rows: [{ type: "competing_streams", pair_count: "2", pairs: [] }],
      expected: ["The file would overlap activity saved from another source."],
      pageState: "CONFLICT",
    },
    {
      name: "invented row type",
      rows: [
        accountEntity("1", "Example TFSA"),
        instrumentEntity("2", "XEQT"),
        { type: "mystery_row" } as PreviewRow,
      ],
      expected: ["The file contains data this page cannot check yet."],
      pageState: "READY",
      canConfirm: true,
    },
    {
      name: "invented fact action",
      rows: [
        accountEntity("1", "Example TFSA"),
        instrumentEntity("2", "XEQT"),
        factRow("records", "1", {
          action: "invented",
          record: positionRecord("1", "2", "Example ETF", "1", {
            amount: "10.00",
            currency: "CAD",
          }),
        }),
      ],
      expected: [
        "The file would change, replace, close or contradict data already saved.",
      ],
      affected: ["Entries: 1"],
      pageState: "READY",
      canConfirm: true,
    },
  ];

  test("every conflict or unknown review is refused and cannot be confirmed", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    for (const item of cases) {
      const pageState = item.pageState ?? "CONFLICT";
      const seeded = seedReadyReview(fake, item.rows, {
        pageState,
        setState: pageState === "READY" ? "READY" : "CONFLICT",
        canConfirm: item.canConfirm ?? false,
        previewDigest: pageState === "READY" ? HASH : null,
      });
      await page.goto(`/app/import?set=${seeded.set.id}`);
      const main = page.getByRole("main");
      await expect(
        main.getByRole("heading", {
          name: "This file cannot be imported yet",
        }),
      ).toBeVisible();
      for (const text of item.expected) await expect(main).toContainText(text);
      for (const text of item.affected ?? [])
        await expect(main).toContainText(text);
      await expect(main).toContainText("Nothing from this file was saved.");
      await expect(main).toContainText(
        "Keep using your existing application for this file.",
      );
      await expect(main.getByRole("button", { name: "Continue" })).toHaveCount(
        0,
      );
      await expect(
        main.getByRole("button", { name: "Save import" }),
      ).toHaveCount(0);
    }
    expect(fake.confirms).toEqual([]);
  });
});

test.describe("AC-APP-011J-07 stale, expired and unavailable reviews", () => {
  const rows: PreviewRow[] = [
    accountEntity("1", "Example TFSA"),
    instrumentEntity("2", "XEQT"),
    factRow("records", "20", {
      record: positionRecord("1", "2", "Example ETF", "1", {
        amount: "10.00",
        currency: "CAD",
      }),
    }),
  ];

  for (const [code, text] of [
    [
      "import_stale",
      "This review is out of date because saved data changed. Nothing from this file was saved. Files are not kept.",
    ],
    [
      "import_expired",
      "This review has expired. Nothing from this file was saved. Files are not kept.",
    ],
  ] as const) {
    test(`confirmation refused with ${code} shows Upload again without navigating`, async ({
      page,
    }) => {
      const fake = newFake();
      await mockV2(page, fake);
      const seeded = seedReadyReview(fake, rows, {
        flow: {
          confirmError: { status: 409, code },
        },
      });
      await page.goto(`/app/import?set=${seeded.set.id}`);
      await page.getByRole("button", { name: "Continue" }).click();
      await page.getByRole("button", { name: "Save import" }).click();
      const main = page.getByRole("main");
      await expect(main).toContainText(text);
      await expect(
        main.getByRole("button", { name: "Upload again" }),
      ).toBeVisible();
      await expect(page).toHaveURL(/\/app\/import\?set=/);
      expect(fake.confirms).toHaveLength(1);
      expect(fake.savedCount).toBe(0);
    });
  }

  test("an overdue READY review shows expired before any preview or confirmation", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rows, {
      expiresAt: PAST,
    });
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await expect(main).toContainText(
      "This review has expired. Nothing from this file was saved. Files are not kept.",
    );
    await expect(
      main.getByRole("button", { name: "Upload again" }),
    ).toBeVisible();
    expect(fake.confirms).toEqual([]);
    expect(fake.previewRequests).toEqual([]);
    await main.getByRole("button", { name: "Upload again" }).click();
    await expect(page).toHaveURL(/\/app\/import$/);
    await expect(
      page.getByRole("heading", { name: "Choose a source and file" }),
    ).toBeVisible();
  });

  test("an unknown set ID clears the parameter and says it is unavailable", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    await page.goto("/app/import?set=00000000-0000-4000-8000-00000000ffff");
    await expect(page).toHaveURL(/\/app\/import$/);
    await expect(page.getByRole("main")).toContainText(
      "This import is no longer available.",
    );
    await expect(
      page.getByRole("heading", { name: "Choose a source and file" }),
    ).toBeVisible();
  });

  test("a reload with a READY set shows the review again", async ({ page }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rows);
    await page.goto(`/app/import?set=${seeded.set.id}`);
    await expect(
      page.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    expect(fake.previewRequests).toHaveLength(1);
    await page.reload();
    await expect(
      page.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    expect(fake.previewRequests).toHaveLength(2);
    expect(fake.confirms).toEqual([]);
  });

  test("a reload after a saved import says it was saved and links to Total", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rows, {
      setState: "COMMITTED",
      pageState: "READY",
    });
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await expect(main).toContainText("This import was saved.");
    await expect(
      main.getByRole("link", { name: "Open Total" }),
    ).toHaveAttribute("href", "/app/total");
  });

  test("a reload of RECEIVING without the file offers Upload again", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rows, {
      setState: "RECEIVING",
      memberState: "waiting",
      pageState: "READY",
    });
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await expect(main).toContainText(
      "The file is no longer in this browser. Files are not kept. Nothing from this file was saved.",
    );
    await expect(
      main.getByRole("button", { name: "Upload again" }),
    ).toBeVisible();
  });
});

test("AC-APP-011J-08 a lost confirmation is retried with the identical request and saved once", async ({
  page,
}) => {
  const fake = newFake();
  await mockV2(page, fake);
  const rows: PreviewRow[] = [
    accountEntity("1", "Example TFSA"),
    instrumentEntity("2", "XEQT"),
    factRow("records", "20", {
      record: positionRecord("1", "2", "Example ETF", "10", {
        amount: "250.00",
        currency: "CAD",
      }),
    }),
  ];
  const seeded = seedReadyReview(fake, rows, {
    flow: { confirmLost: true },
  });
  await page.goto(`/app/import?set=${seeded.set.id}`);
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("button", { name: "Save import" }).click();
  const main = page.getByRole("main");
  await expect(main).toContainText("We could not tell whether this was saved.");
  await expect(
    main.getByRole("button", { name: "Back to review" }),
  ).toHaveCount(0);
  await expect(main.getByRole("button", { name: "Cancel import" })).toHaveCount(
    0,
  );
  await main.getByRole("button", { name: "Check again" }).click();
  await expect(page).toHaveURL(/\/app\/investments$/);
  expect(fake.confirms).toHaveLength(2);
  expect(fake.confirms[1].body).toEqual(fake.confirms[0].body);
  expect(fake.savedCount).toBe(1);
});

test.describe("AC-APP-011J-09 input and server errors", () => {
  test("wrong type, empty and over-limit files send nothing; the exact limit is sent", async ({
    page,
  }) => {
    const fake = newFake();
    const account = accountEntity("1", "Example TFSA");
    fake.nextFlow = registerFlow(fake, {
      matchingPages: [
        previewPage(
          "pv-match-09",
          [account, proposedCandidate(account)],
          "NEEDS_MAPPING",
        ),
      ],
      reviewPages: [previewPage("pv-review-09", [account], "READY")],
    });
    await mockV2(page, fake);
    await page.goto("/app/import");
    const main = page.getByRole("main");
    const input = page.getByLabel("File");
    const uploadButton = page.getByRole("button", {
      name: "Upload and review",
    });
    await input.setInputFiles({
      name: "statement.pdf",
      mimeType: "application/pdf",
      buffer: Buffer.from("synthetic"),
    });
    await uploadButton.click();
    await expect(main).toContainText("This file is not a CSV file.");
    expect(fake.creates).toHaveLength(0);
    expect(fake.uploads).toHaveLength(0);
    await input.setInputFiles(uploadFile("empty.csv", 0));
    await uploadButton.click();
    await expect(main).toContainText("This file is empty.");
    expect(fake.creates).toHaveLength(0);
    await input.setInputFiles(uploadFile("large.csv", MAX_FILE_BYTES + 1));
    await uploadButton.click();
    await expect(main).toContainText("This file is larger than 10 MB.");
    expect(fake.creates).toHaveLength(0);
    await input.setInputFiles(uploadFile("max.csv", MAX_FILE_BYTES));
    await uploadButton.click();
    await expect(
      page.getByRole("heading", { name: "Check this file" }),
    ).toBeVisible();
    expect(fake.creates).toHaveLength(1);
    const members = fake.creates[0].members as {
      declared_bytes: number;
    }[];
    expect(members[0].declared_bytes).toBe(MAX_FILE_BYTES);
    expect(fake.uploads).toHaveLength(1);
  });

  test("a lost upload answer reads the set before any second upload", async ({
    page,
  }) => {
    const fake = newFake();
    const account = accountEntity("1", "Example TFSA");
    fake.nextFlow = registerFlow(fake, {
      uploadAction: "lose",
      matchingPages: [
        previewPage(
          "pv-match-lost",
          [account, proposedCandidate(account)],
          "NEEDS_MAPPING",
        ),
      ],
      reviewPages: [previewPage("pv-review-lost", [account], "READY")],
    });
    await mockV2(page, fake);
    await page.goto("/app/import");
    await chooseFileAndUpload(page);
    await expect(
      page.getByRole("heading", { name: "Check this file" }),
    ).toBeVisible();
    expect(fake.uploads).toHaveLength(1);
    expect(fake.setReads).toBeGreaterThanOrEqual(1);
    const setId = fake.uploads[0].setId;
    const uploadIndex = fake.events.findIndex((event) =>
      event.startsWith(`PUT /import-sets/${setId}/members/`),
    );
    const readIndex = fake.events.findIndex(
      (event, index) =>
        index > uploadIndex && event === `GET /import-sets/${setId}`,
    );
    expect(uploadIndex).toBeGreaterThanOrEqual(0);
    expect(readIndex).toBeGreaterThan(uploadIndex);
    expect(
      fake.events.filter((event) =>
        event.includes(`/import-sets/${setId}/members/`),
      ),
    ).toHaveLength(1);
  });

  test("a member import_invalid refusal explains the format and offers Upload again", async ({
    page,
  }) => {
    const fake = newFake();
    fake.nextFlow = registerFlow(fake, {
      uploadAction: "error",
      uploadError: { status: 422, code: "import_invalid", reject: true },
    });
    await mockV2(page, fake);
    await page.goto("/app/import");
    await chooseFileAndUpload(page);
    const main = page.getByRole("main");
    await expect(main).toContainText(
      "The source could not read this file as CSV in the expected format. Choose another file.",
    );
    await expect(
      main.getByRole("button", { name: "Upload again" }),
    ).toBeVisible();
    expect(fake.setReads).toBeGreaterThanOrEqual(1);
  });

  test("129 entities are refused without Decide and 128 are sent", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    for (const count of [129, 128]) {
      fake.sets.clear();
      fake.setFlows.clear();
      fake.previews.clear();
      fake.previewFlows.clear();
      fake.decides = [];
      fake.uploads = [];
      fake.creates = [];
      const rows: PreviewRow[] = [];
      for (let index = 0; index < count; index++) {
        const entity = instrumentEntity(String(index + 1), `S${index + 1}`);
        rows.push(entity, proposedCandidate(entity));
      }
      fake.nextFlow = registerFlow(fake, {
        matchingPages: [
          previewPage(`pv-match-${count}`, rows, "NEEDS_MAPPING"),
        ],
        reviewPages: [previewPage(`pv-review-${count}`, [], "READY")],
      });
      await page.goto("/app/import");
      await chooseFileAndUpload(page, uploadFile(`count-${count}.csv`));
      const main = page.getByRole("main");
      if (count === 129) {
        await expect(main).toContainText(
          "This file has 129 accounts, securities and issuers. One import can hold 128.",
        );
        await expect(main).toContainText(
          "Export fewer accounts, or keep using your existing application for this file.",
        );
        await expect(
          main.getByRole("button", { name: "Check this file" }),
        ).toHaveCount(0);
        expect(fake.decides).toHaveLength(0);
      } else {
        await expect(
          page.getByRole("heading", { name: "Check this file" }),
        ).toBeVisible();
        await page.getByRole("button", { name: "Check this file" }).click();
        await expect(
          page.getByRole("heading", { name: "Review this file" }),
        ).toBeVisible();
        expect(fake.decides).toHaveLength(1);
        const decisions = fake.decides[0].body.decisions as {
          mappings: unknown[];
          new_entities: unknown[];
        };
        expect(decisions.mappings).toHaveLength(128);
        expect(decisions.new_entities).toHaveLength(128);
      }
    }
  });

  test("import_busy on preview page 2 keeps page 1 and continues after 30 seconds", async ({
    page,
  }) => {
    test.setTimeout(120000);
    const fake = newFake();
    const account = accountEntity("1", "Example TFSA");
    const etf = instrumentEntity("2", "XEQT");
    const page1 = previewPage(
      "pv-busy-review",
      [
        account,
        etf,
        factRow("records", "20", {
          record: positionRecord("1", "2", "First page entry", "1", {
            amount: "10.00",
            currency: "CAD",
          }),
        }),
      ],
      "READY",
      { next_cursor: "1" },
    );
    const page2 = previewPage(
      "pv-busy-review",
      [
        factRow("records", "21", {
          record: positionRecord("1", "2", "Second page entry", "2", {
            amount: "20.00",
            currency: "CAD",
          }),
        }),
      ],
      "READY",
      { next_cursor: null },
    );
    const seeded = seedReadyReview(fake, [], {
      pages: [page1, page2],
      flow: {
        previewBusy: { previewId: "pv-busy-review", cursor: "1" },
      },
    });
    await mockV2(page, fake);
    await page.clock.install();
    await page.goto(`/app/import?set=${seeded.set.id}`);
    await expect.poll(() => fake.previewBusyDone).toBe(true);
    await expect(
      page.getByRole("heading", { name: "Review this file" }),
    ).toHaveCount(0);
    await page.clock.fastForward(30_000);
    const main = page.getByRole("main");
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    await expect(main).toContainText("First page entry");
    await expect(main).toContainText("Second page entry");
    expect(
      fake.previewRequests.filter((item) =>
        item.startsWith("pv-busy-review?cursor=1"),
      ),
    ).toHaveLength(2);
  });

  test("import_limit on create points to history", async ({ page }) => {
    const fake = newFake({
      createError: { status: 413, code: "import_limit" },
    });
    await mockV2(page, fake);
    await page.goto("/app/import");
    await chooseFileAndUpload(page);
    const main = page.getByRole("main");
    await expect(main).toContainText(
      "You have too many unfinished imports. Cancel one in history.",
    );
    await expect(
      main.getByRole("link", { name: "Go to history" }),
    ).toHaveAttribute("href", "#import-history");
    expect(fake.creates).toHaveLength(0);
    expect(fake.uploads).toHaveLength(0);
  });

  test("a busy server preview error names the problem and a next step", async ({
    page,
  }) => {
    const fake = newFake();
    fake.nextFlow = registerFlow(fake, {
      uploadAction: "error",
      uploadError: { status: 429, code: "import_busy" },
    });
    await mockV2(page, fake);
    await page.goto("/app/import");
    await chooseFileAndUpload(page);
    // The upload error leads to a set read; the fake keeps the set waiting.
    const main = page.getByRole("main");
    await expect(main).toContainText(
      "The server is busy or has had too many requests. Wait a few minutes, then try again.",
    );
    await expect(
      main.getByRole("button", { name: "Send the file again" }),
    ).toBeVisible();
    expect(fake.uploads).toHaveLength(1);
  });
});

test.describe("AC-APP-011J-10 history", () => {
  test("step 1 is current, rows show source, time and outcome, Show more works and cancel uses the row revision", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const running = createSetRecord(fake, {
      state: "RECEIVING",
      revision: "4",
      created_at: instant("2026-12-31T12:00:00Z"),
      memberState: "waiting",
    });
    const committed1 = createSetRecord(fake, {
      state: "COMMITTED",
      revision: "5",
      created_at: instant("2026-12-30T10:00:00Z"),
      memberState: "committed",
    });
    const committed2 = createSetRecord(fake, {
      state: "COMMITTED",
      revision: "6",
      created_at: instant("2026-12-29T09:00:00Z"),
      memberState: "committed",
    });
    fake.historyPages = [
      {
        items: [running, committed1],
        next_cursor: "next-1",
      },
      {
        items: [committed2],
        next_cursor: null,
      },
    ];
    await page.goto("/app/import");
    const current = page.locator('ol.v2-imports-steps [aria-current="step"]');
    await expect(current).toContainText("Choose a source and file");
    const history = page.locator("#import-history");
    const rows = history.locator("tbody tr");
    await expect(rows).toHaveCount(2);
    await expect(
      history.getByRole("button", { name: "Show more" }),
    ).toBeVisible();
    await history.getByRole("button", { name: "Show more" }).click();
    await expect(rows).toHaveCount(3);
    const texts = await rows.allTextContents();
    expect(new Set(texts).size).toBe(3);
    for (const text of texts) {
      expect(text).toContain("Example Exchange · Example orders");
      expect(text).toMatch(/2026/);
    }
    // Continue sets ?set.
    const runningRow = rows.filter({ hasText: "Uploading" });
    await runningRow.getByRole("button", { name: "Continue" }).click();
    await expect(page).toHaveURL(
      new RegExp(`\\?set=${running.id.replace(/-/g, "\\-")}$`),
    );
    // Go back and cancel the same running row.
    await page.goto("/app/import");
    await history.getByRole("button", { name: "Show more" }).click();
    const rowToCancel = history.locator("tbody tr").first();
    await expect(rowToCancel).toContainText("Uploading");
    await rowToCancel.getByRole("button", { name: "Cancel" }).click();
    const dialog = page.getByRole("dialog", {
      name: "Cancel this import?",
    });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Cancel import" }).click();
    await expect(rowToCancel).toContainText("Cancelled");
    await expect(
      rowToCancel.getByRole("button", { name: "Continue" }),
    ).toHaveCount(0);
    expect(fake.cancels).toHaveLength(1);
    expect(fake.cancels[0].body.expected_set_revision).toBe("4");
  });

  test("a server without the import profile says imports are unavailable", async ({
    page,
  }) => {
    const fake = newFake({
      historyError: { status: 404, code: "not_found" },
    });
    await mockV2(page, fake);
    await page.goto("/app/import");
    await expect(page.locator("#import-history")).toContainText(
      "Imports are not available on this server.",
    );
  });
});

test("AC-APP-011J-11 only enabled sources are offered and the store link is always present", async ({
  page,
}) => {
  const fake = newFake();
  await mockV2(page, fake);
  await page.goto("/app/import");
  const main = page.getByRole("main");
  await expect(main).toContainText("Example Exchange");
  await expect(main).not.toContainText("Example Brokerage");
  await expect(main).toContainText("Example orders");
  await expect(main).toContainText("orders-v1");
  await expect(main).toContainText("CSV, up to 10 MB");
  await expect(
    main.getByRole("link", { name: /Source documentation/ }),
  ).toHaveAttribute("href", "https://example.com/docs/exchange");
  await expect(
    main.getByRole("link", { name: "Manage sources and connections" }),
  ).toHaveAttribute("href", "/app/sources");

  fake.sources = [
    source("example.exchange", "Example Exchange", disabledCapability()),
  ];
  fake.connections = [
    connection(
      "00000000-0000-4000-8000-000000000301",
      "example.exchange",
      "Example orders",
      false,
    ),
  ];
  await page.reload();
  await expect(main).toContainText("No enabled source is ready to import.");
  await expect(
    main.getByRole("link", { name: "Manage sources and connections" }),
  ).toHaveAttribute("href", "/app/sources");
});

test.describe("AC-APP-011J-12 locales, themes, widths, keyboard and polling", () => {
  test("all three locales work in light, dark, 375 px and 1024 px across the steps and refusal panel", async ({
    browser,
  }) => {
    test.setTimeout(300000);
    for (const locale of ["en-CA", "zh-TW", "zh-CN"] as LocaleCode[]) {
      const context = await browser.newContext();
      const page = await context.newPage();
      await page.addInitScript(
        (value) => localStorage.setItem("kurafolio-v2-locale", value),
        locale,
      );
      const fake = newFake();
      const rows: PreviewRow[] = [
        accountEntity("1", "Example TFSA"),
        instrumentEntity("2", "XEQT"),
        proposedCandidate(accountEntity("1", "Example TFSA")),
        proposedCandidate(instrumentEntity("2", "XEQT")),
        factRow("records", "20", {
          record: positionRecord("1", "2", "Example ETF", "10", {
            amount: "250.00",
            currency: "CAD",
          }),
        }),
      ];
      const ready = seedReadyReview(fake, rows);
      const conflict = seedReadyReview(
        fake,
        [
          { type: "absent_account", label: "Example TFSA" },
          factRow("membership", "1", {
            action: "conflict",
            required_decision: "parent",
          }),
        ],
        { pageState: "CONFLICT", previewDigest: null },
      );
      await mockV2(page, fake);
      const copy = catalogs[locale];
      for (const scheme of ["light", "dark"] as const) {
        for (const width of [375, 1024]) {
          await page.setViewportSize({ width, height: 900 });
          await page.emulateMedia({ colorScheme: scheme });
          await page.goto("/app/import");
          await expect(page.getByRole("heading", { level: 1 })).toHaveText(
            copy["wlP0011a.import"],
          );
          await expect(
            page.getByText(copy["app011j.notice"], { exact: true }),
          ).toBeVisible();
          await expectAccessible(page);

          await page.goto(`/app/import?set=${ready.set.id}`);
          await expect(
            page.getByRole("heading", {
              name: copy["app011j.review.title"],
            }),
          ).toBeVisible();
          await expect(
            page.getByText(copy["app011j.notice"], { exact: true }),
          ).toBeVisible();
          await expectAccessible(page);

          await page
            .getByRole("button", { name: copy["app011j.review.continue"] })
            .click();
          await expect(
            page.getByRole("heading", {
              name: copy["app011j.confirm.title"],
            }),
          ).toBeVisible();
          await expect(
            page.getByText(copy["app011j.notice"], { exact: true }),
          ).toBeVisible();
          await expectAccessible(page);

          await page.goto(`/app/import?set=${conflict.set.id}`);
          await expect(
            page.getByRole("heading", {
              name: copy["app011j.refuse.title"],
            }),
          ).toBeVisible();
          await expect(
            page.getByText(copy["app011j.notice"], { exact: true }),
          ).toBeVisible();
          await expectAccessible(page);
        }
      }
      await context.close();
    }
  });

  test("controls work by keyboard with visible focus", async ({ page }) => {
    const fake = newFake();
    const account = accountEntity("1", "Example TFSA");
    const matching = seedReadyReview(
      fake,
      [
        account,
        existingCandidate(account, "saved-account"),
        proposedCandidate(account),
      ],
      { pageState: "NEEDS_MAPPING", setState: "NEEDS_MAPPING" },
    );
    fake.nextFlow = registerFlow(fake, {
      matchingPages: [matching.page],
      reviewPages: [previewPage("pv-keyboard-review", [account], "READY")],
    });
    // Make the matching set's Decide return the ready review.
    const flowForMatching = registerFlow(fake, {
      matchingPages: [matching.page],
      reviewPages: [previewPage("pv-keyboard-review", [account], "READY")],
    });
    fake.setFlows.set(matching.set.id, flowForMatching);
    await mockV2(page, fake);
    await page.setViewportSize({ width: 1024, height: 900 });
    await page.goto("/app/import");
    await expect(
      page.getByRole("heading", { name: "Choose a source and file" }),
    ).toBeVisible();
    let focused = false;
    for (let index = 0; index < 40; index++) {
      await page.keyboard.press("Tab");
      focused = await page.evaluate(
        () => document.activeElement?.getAttribute("type") === "file",
      );
      if (focused) break;
    }
    expect(focused).toBe(true);
    const outline = await page.evaluate(
      () => getComputedStyle(document.activeElement!).outlineStyle,
    );
    expect(outline).not.toBe("none");

    await page.goto(`/app/import?set=${matching.set.id}`);
    await expect(
      page.getByRole("heading", { name: "Check this file" }),
    ).toBeVisible();
    let radioFocused = false;
    for (let index = 0; index < 50; index++) {
      await page.keyboard.press("Tab");
      radioFocused = await page.evaluate(
        () => document.activeElement?.getAttribute("type") === "radio",
      );
      if (radioFocused) break;
    }
    expect(radioFocused).toBe(true);
    const labelOutline = await page.evaluate(() => {
      const parent = document.activeElement?.closest("label");
      return parent ? getComputedStyle(parent).outlineStyle : "none";
    });
    expect(labelOutline).not.toBe("none");
    await page.keyboard.press("Space");
    const radio = page.locator('input[type="radio"]').first();
    await expect(radio).toBeChecked();
    async function focusedButton(label: string) {
      return page.evaluate((text) => {
        const active = document.activeElement;
        return (
          active?.tagName === "BUTTON" &&
          (active.textContent ?? "").includes(text)
        );
      }, label);
    }
    let checkFocused = false;
    for (let index = 0; index < 50; index++) {
      if (await focusedButton("Check this file")) {
        checkFocused = true;
        break;
      }
      await page.keyboard.press("Tab");
    }
    expect(checkFocused).toBe(true);
    await page.keyboard.press("Enter");
    await expect(
      page.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    let continueFocused = false;
    for (let index = 0; index < 50; index++) {
      if (await focusedButton("Continue")) {
        continueFocused = true;
        break;
      }
      await page.keyboard.press("Tab");
    }
    expect(continueFocused).toBe(true);
    await page.keyboard.press("Enter");
    await expect(
      page.getByRole("heading", { name: "Confirm this import" }),
    ).toBeVisible();
  });

  test("polling announces once and does not move focus", async ({ page }) => {
    const fake = newFake();
    const rows: PreviewRow[] = [
      accountEntity("1", "Example TFSA"),
      instrumentEntity("2", "XEQT"),
      factRow("records", "20", {
        record: positionRecord("1", "2", "Example ETF", "10", {
          amount: "250.00",
          currency: "CAD",
        }),
      }),
    ];
    const waiting = seedReadyReview(fake, rows, {
      setState: "RECEIVING",
      memberState: "receiving",
      pageState: "READY",
    });
    fake.historyPages = [
      {
        items: [waiting.set],
        next_cursor: null,
      },
    ];
    let released = false;
    fake.onGetSet = (set) => {
      if (released && set.state === "RECEIVING") {
        set.state = "READY";
        set.preview_id = "pv-polling-ready";
        set.members[0].state = "admitted";
        fake.previews.set("pv-polling-ready", [
          previewPage("pv-polling-ready", rows, "READY"),
        ]);
      }
    };
    await mockV2(page, fake);
    await page.goto(`/app/import?set=${waiting.set.id}`);
    await expect(
      page.getByRole("heading", { name: "Reading your file" }),
    ).toBeVisible();
    const continueButton = page
      .locator("#import-history")
      .getByRole("button", { name: "Continue" });
    await expect(continueButton).toBeVisible();
    await continueButton.focus();
    released = true;
    await expect(
      page.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible({ timeout: 15000 });
    await expect(continueButton).toBeFocused();
    await expect(page.locator(".v2-imports-live")).toHaveText(
      "The file is ready to review.",
    );
  });
});

test.describe("APP-011J repair round 1", () => {
  const reviewRows = () => {
    const account = accountEntity("1", "Example TFSA");
    const asset = instrumentEntity("2", "XEQT");
    return [
      account,
      asset,
      factRow("records", "20", {
        record: positionRecord("1", "2", "Example ETF", "10", {
          amount: "250.00",
          currency: "CAD",
        }),
      }),
    ] as PreviewRow[];
  };

  test("AC-APP-011J-10: Continue on the set already in the URL reloads it instead of loading forever (finding 1)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, reviewRows());
    fake.historyPages = [{ items: [seeded.set], next_cursor: null }];
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    const row = page.locator("#import-history tbody tr").first();
    await expect(row).toContainText("Ready to save");
    const previewsBefore = fake.previewRequests.length;
    await row.getByRole("button", { name: "Continue" }).click();
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    await expect
      .poll(() => fake.previewRequests.length)
      .toBeGreaterThan(previewsBefore);
  });

  test("AC-APP-011J-09: polling to reupload_required offers Send the file again when the file is in memory (finding 2)", async ({
    page,
  }) => {
    const fake = newFake();
    const account = accountEntity("1", "Example TFSA");
    fake.nextFlow = registerFlow(fake, {
      uploadAction: "error",
      uploadError: {
        status: 503,
        code: "import_runner_unavailable",
        receiving: true,
      },
      matchingPages: [
        previewPage(
          "pv-reup-match",
          [account, proposedCandidate(account)],
          "NEEDS_MAPPING",
        ),
      ],
      reviewPages: [previewPage("pv-reup-review", [account], "READY")],
    });
    let setReadCount = 0;
    fake.onGetSet = (set) => {
      setReadCount += 1;
      if (setReadCount >= 2 && set.state === "RECEIVING" && set.members[0])
        set.members[0].state = "reupload_required";
    };
    await mockV2(page, fake);
    await page.goto("/app/import");
    await chooseFileAndUpload(page);
    await expect(
      page.getByRole("heading", { name: "Reading your file" }),
    ).toBeVisible();
    expect(fake.uploads).toHaveLength(1);
    const sendAgain = page.getByRole("button", {
      name: "Send the file again",
    });
    await expect(sendAgain).toBeVisible({ timeout: 8000 });
    const setId = fake.uploads[0].setId;
    const flow = fake.setFlows.get(setId);
    expect(flow).toBeDefined();
    if (flow) flow.uploadAction = "normal";
    await sendAgain.click();
    await expect(
      page.getByRole("heading", { name: "Check this file" }),
    ).toBeVisible();
    expect(fake.uploads).toHaveLength(2);
  });

  test("AC-APP-011J-08: a busy Check again keeps the uncertain state, hidden buttons and identical request (finding 3)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, reviewRows(), {
      flow: {
        confirmFailures: [
          { status: 503, code: "import_commit_uncertain" },
          { status: 429, code: "import_busy" },
        ],
      },
    });
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("button", { name: "Save import" }).click();
    await expect(main).toContainText(
      "We could not tell whether this was saved.",
    );
    await main.getByRole("button", { name: "Check again" }).click();
    await expect.poll(() => fake.confirms.length).toBe(2);
    await page.waitForTimeout(100);
    await expect(main).toContainText(
      "We could not tell whether this was saved.",
    );
    await expect(
      main.getByRole("button", { name: "Check again" }),
    ).toBeVisible();
    await expect(
      main.getByRole("button", { name: "Back to review" }),
    ).toHaveCount(0);
    await expect(
      main.getByRole("button", { name: "Cancel import" }),
    ).toHaveCount(0);
    expect(fake.confirms[1].body).toEqual(fake.confirms[0].body);
    await main.getByRole("button", { name: "Check again" }).click();
    await expect(page).toHaveURL(/\/app\/investments$/);
    expect(fake.confirms).toHaveLength(3);
    expect(fake.confirms[2].body).toEqual(fake.confirms[0].body);
  });

  test("AC-APP-011J-07: an unknown confirmation outcome is not replaced by the expired panel (finding 4)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, reviewRows(), {
      expiresAt: "2026-12-31T12:00:05Z",
      flow: {
        confirmFailures: [{ status: 503, code: "import_commit_uncertain" }],
      },
    });
    await page.clock.install({
      time: new Date("2026-12-31T12:00:00Z"),
    });
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("button", { name: "Save import" }).click();
    await expect(main).toContainText(
      "We could not tell whether this was saved.",
    );
    await page.clock.fastForward(10_000);
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    fake.confirmGate = () => gate;
    await main.getByRole("button", { name: "Check again" }).click();
    await expect.poll(() => fake.confirms.length).toBe(2);
    await expect(main).toContainText(
      "We could not tell whether this was saved.",
    );
    await expect(main).not.toContainText("This review has expired");
    await expect(main).not.toContainText("Nothing from this file was saved.");
    release();
    await expect(page).toHaveURL(/\/app\/investments$/);
  });

  for (const code of [
    "import_expired",
    "import_stale",
    "import_operation_conflict",
  ]) {
    test(`AC-APP-011J-07: Check again after ${code} reads the set and reports a saved commit (finding 4)`, async ({
      page,
    }) => {
      const fake = newFake();
      await mockV2(page, fake);
      const seeded = seedReadyReview(fake, reviewRows(), {
        flow: {
          confirmFailures: [
            { status: 503, code: "import_commit_uncertain" },
            { status: 409, code, commit: true },
          ],
        },
      });
      await page.goto(`/app/import?set=${seeded.set.id}`);
      const main = page.getByRole("main");
      await page.getByRole("button", { name: "Continue" }).click();
      await page.getByRole("button", { name: "Save import" }).click();
      await expect(main).toContainText(
        "We could not tell whether this was saved.",
      );
      const readsBefore = fake.setReads;
      await main.getByRole("button", { name: "Check again" }).click();
      await expect(main).toContainText("This import was saved.");
      await expect(
        main.getByRole("link", { name: "Open Total" }),
      ).toHaveAttribute("href", "/app/total");
      await expect(main).not.toContainText("Nothing from this file was saved.");
      expect(fake.setReads).toBeGreaterThan(readsBefore);
      expect(fake.confirms).toHaveLength(2);
      expect(fake.confirms[1].body).toEqual(fake.confirms[0].body);
    });
  }

  test("AC-APP-011J-09: import_operation_conflict at confirmation shows the operation message when READY (finding 9)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, reviewRows(), {
      flow: {
        confirmFailures: [{ status: 409, code: "import_operation_conflict" }],
      },
    });
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("button", { name: "Save import" }).click();
    await expect(main).toContainText(
      "This import changed. Read its state again.",
    );
    await expect(main.getByRole("button", { name: "Try again" })).toBeVisible();
    expect(fake.setReads).toBeGreaterThanOrEqual(2);
  });

  test("AC-APP-011J-10: creating an import refreshes history (finding 7)", async ({
    page,
  }) => {
    const fake = newFake();
    const account = accountEntity("1", "Example TFSA");
    fake.nextFlow = registerFlow(fake, {
      matchingPages: [
        previewPage(
          "pv-create-history-match",
          [account, proposedCandidate(account)],
          "NEEDS_MAPPING",
        ),
      ],
      reviewPages: [
        previewPage("pv-create-history-review", [account], "READY"),
      ],
    });
    await mockV2(page, fake);
    await page.goto("/app/import");
    await expect.poll(() => fake.historyRequests).toBeGreaterThanOrEqual(1);
    const before = fake.historyRequests;
    await chooseFileAndUpload(page);
    await expect(
      page.getByRole("heading", { name: "Check this file" }),
    ).toBeVisible();
    await expect
      .poll(() => fake.historyRequests, { timeout: 3000 })
      .toBeGreaterThan(before);
  });

  test("AC-APP-011J-10: Cancel import refreshes history after the cancellation settles (finding 7)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, reviewRows());
    fake.historyPages = [{ items: [seeded.set], next_cursor: null }];
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    fake.cancelGate = () => gate;
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    await expect.poll(() => fake.historyRequests).toBeGreaterThanOrEqual(1);
    const before = fake.historyRequests;
    await main.getByRole("button", { name: "Cancel import" }).click();
    await expect.poll(() => fake.cancels.length).toBe(1);
    await page.waitForTimeout(150);
    expect(fake.historyRequests).toBe(before);
    release();
    await expect
      .poll(() => fake.historyRequests, { timeout: 3000 })
      .toBeGreaterThan(before);
    const cancelIndex = fake.events.findIndex((event) =>
      event.startsWith(`POST /import-sets/${seeded.set.id}/cancel`),
    );
    const historyIndex = fake.events.findIndex(
      (event, index) =>
        index > cancelIndex && event.startsWith("GET /import-sets?limit=20"),
    );
    expect(cancelIndex).toBeGreaterThanOrEqual(0);
    expect(historyIndex).toBeGreaterThan(cancelIndex);
  });

  test("AC-APP-011J-07: Upload again refreshes history after the cancellation settles (finding 7)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, reviewRows(), {
      flow: { confirmError: { status: 409, code: "import_stale" } },
    });
    fake.historyPages = [{ items: [seeded.set], next_cursor: null }];
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    await page.getByRole("button", { name: "Save import" }).click();
    const uploadAgain = main.getByRole("button", { name: "Upload again" });
    await expect(uploadAgain).toBeVisible();
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    fake.cancelGate = () => gate;
    await expect.poll(() => fake.historyRequests).toBeGreaterThanOrEqual(1);
    const before = fake.historyRequests;
    await uploadAgain.click();
    await expect.poll(() => fake.cancels.length).toBe(1);
    await page.waitForTimeout(150);
    expect(fake.historyRequests).toBe(before);
    release();
    await expect
      .poll(() => fake.historyRequests, { timeout: 3000 })
      .toBeGreaterThan(before);
  });

  test("AC-APP-011J-04: matching view has no cancel button and names history as the place to cancel (finding 7)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const account = accountEntity("1", "Example TFSA");
    const seeded = seedReadyReview(
      fake,
      [
        account,
        existingCandidate(account, "saved-account"),
        proposedCandidate(account),
      ],
      { pageState: "NEEDS_MAPPING", setState: "NEEDS_MAPPING" },
    );
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await expect(
      main.getByRole("heading", { name: "Check this file" }),
    ).toBeVisible();
    await expect(
      main.getByRole("button", { name: "Cancel import" }),
    ).toHaveCount(0);
    await expect(main).toContainText("cancel the import in Import history");
  });

  test("AC-APP-011J-02: review table sorts dates by source time and values exactly within currency (finding 8)", async ({
    page,
  }) => {
    const fake = newFake();
    const account = accountEntity("1", "Example TFSA");
    const asset = instrumentEntity("2", "XEQT");
    const rows: PreviewRow[] = [
      account,
      asset,
      factRow("records", "20", {
        record: positionRecord(
          "1",
          "2",
          "November low",
          "1",
          { amount: "9.99", currency: "CAD" },
          "2026-11-15T00:00:00Z",
        ),
      }),
      factRow("records", "21", {
        record: positionRecord(
          "1",
          "2",
          "December ten",
          "1",
          { amount: "10.00", currency: "CAD" },
          "2026-12-02T00:00:00Z",
        ),
      }),
      factRow("records", "22", {
        record: positionRecord(
          "1",
          "2",
          "December usd",
          "1",
          { amount: "20.00", currency: "USD" },
          "2026-12-01T00:00:00Z",
        ),
      }),
      factRow("records", "23", {
        record: positionRecord(
          "1",
          "2",
          "October unknown",
          "1",
          null,
          "2026-10-01T00:00:00Z",
        ),
      }),
    ];
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rows);
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    const tableRows = main.locator(".v2-imports-entries tbody tr");
    await expect(tableRows).toHaveCount(4);
    await main.getByRole("button", { name: "Date" }).click();
    await expect(tableRows.nth(0)).toContainText("October unknown");
    await expect(tableRows.nth(1)).toContainText("November low");
    await expect(tableRows.nth(2)).toContainText("December usd");
    await expect(tableRows.nth(3)).toContainText("December ten");
    await main.getByRole("button", { name: "Value" }).click();
    await expect(tableRows.nth(0)).toContainText("November low");
    await expect(tableRows.nth(1)).toContainText("December ten");
    await expect(tableRows.nth(2)).toContainText("December usd");
    await expect(tableRows.nth(3)).toContainText("October unknown");
  });

  test("AC-APP-011J-04: matching labels a masked number and step 1 shows the file hint (finding 11)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const account = accountEntity(
      "1",
      "Example TFSA",
      "investment",
      "•••• 4821",
    );
    const seeded = seedReadyReview(
      fake,
      [
        account,
        existingCandidate(account, "saved-account"),
        proposedCandidate(account),
      ],
      { pageState: "NEEDS_MAPPING", setState: "NEEDS_MAPPING" },
    );
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await expect(
      main.getByRole("heading", { name: "Check this file" }),
    ).toBeVisible();
    await expect(main).toContainText("Number •••• 4821");
    await page.goto("/app/import");
    await expect(main).toContainText("Choose a CSV file");
  });
});

test("AC-APP-011J-04: an unanswered account shows Answer below and its marker follows the current answer (finding 6)", async ({
  browser,
}) => {
  const unansweredText = {
    "en-CA": "Answer below",
    "zh-TW": "請在下方回答",
    "zh-CN": "请在下方回答",
  } as const;
  for (const locale of ["en-CA", "zh-TW", "zh-CN"] as LocaleCode[]) {
    const context = await browser.newContext();
    const page = await context.newPage();
    await page.addInitScript(
      (value) => localStorage.setItem("kurafolio-v2-locale", value),
      locale,
    );
    const fake = newFake();
    const a1 = accountEntity("1", "Example TFSA");
    const a2 = accountEntity("2", "Example RRSP");
    const s1 = instrumentEntity("3", "XEQT");
    const s2 = instrumentEntity("4", "VEQT");
    const seeded = seedReadyReview(
      fake,
      [
        a1,
        a2,
        s1,
        s2,
        existingCandidate(a1, "saved-account-1"),
        proposedCandidate(a1),
        existingCandidate(a2, "saved-account-2"),
        proposedCandidate(a2),
        existingCandidate(s1, "saved-security-1"),
        proposedCandidate(s1),
        existingCandidate(s2, "saved-security-2"),
        proposedCandidate(s2),
      ],
      { pageState: "NEEDS_MAPPING", setState: "NEEDS_MAPPING" },
    );
    await mockV2(page, fake);
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const copy = catalogs[locale];
    const markerText = unansweredText[locale];
    const main = page.getByRole("main");
    await expect(
      main.getByRole("heading", { name: copy["app011j.match.title"] }),
    ).toBeVisible();
    const entity = (name: string) =>
      main.locator(".v2-imports-entity").filter({ hasText: name });
    const first = entity("Example TFSA");
    const second = entity("Example RRSP");
    await expect(first).toContainText(markerText);
    await expect(second).toContainText(markerText);
    await expect(first).not.toContainText(copy["app011j.match.saved"]);
    await expect(first).not.toContainText(copy["app011j.match.new"]);
    await expect(second).not.toContainText(copy["app011j.match.saved"]);
    await expect(second).not.toContainText(copy["app011j.match.new"]);
    await expect(entity("XEQT")).toContainText(copy["app011j.match.saved"]);
    await expect(entity("VEQT")).toContainText(copy["app011j.match.saved"]);
    expect(fake.decides).toEqual([]);
    if (locale === "en-CA") {
      const questions = main.locator("fieldset.v2-imports-question");
      await expect(questions).toHaveCount(2);
      await questions.nth(0).getByLabel(copy["app011j.match.yes"]).check();
      await expect(first).toContainText(copy["app011j.match.saved"]);
      await expect(first).not.toContainText(markerText);
      await expect(second).toContainText(markerText);
      await questions.nth(0).getByLabel(copy["app011j.match.no"]).check();
      await expect(first).toContainText(copy["app011j.match.new"]);
      await expect(first).not.toContainText(copy["app011j.match.saved"]);
      await expect(second).toContainText(markerText);
      await questions.nth(0).getByLabel(copy["app011j.match.yes"]).check();
      await expect(first).toContainText(copy["app011j.match.saved"]);
      await expect(second).toContainText(markerText);
      expect(fake.decides).toEqual([]);
    }
    await context.close();
  }
});

test.describe("APP-011J repair round 2", () => {
  const rowsFor = (label = "Example TFSA") => {
    const account = accountEntity("1", label);
    const asset = instrumentEntity("2", "XEQT");
    return [
      account,
      asset,
      factRow("records", "20", {
        record: positionRecord("1", "2", "Example ETF", "10", {
          amount: "250.00",
          currency: "CAD",
        }),
      }),
    ] as PreviewRow[];
  };

  test("AC-APP-011J-03 and AC-APP-011J-08: no_change found after expiry says nothing changed, not expired (N1)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rowsFor(), {
      expiresAt: "2026-12-31T12:00:05Z",
      flow: {
        confirmFailures: [{ status: 503, code: "import_commit_uncertain" }],
        confirmNoChange: true,
      },
    });
    await page.clock.install({
      time: new Date("2026-12-31T12:00:00Z"),
    });
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("button", { name: "Save import" }).click();
    await expect(main).toContainText(
      "We could not tell whether this was saved.",
    );
    await page.clock.fastForward(10_000);
    await main.getByRole("button", { name: "Check again" }).click();
    await expect(main).toContainText(
      "Nothing changed. Everything in this file was already saved.",
    );
    await expect(main).not.toContainText("This review has expired");
    await expect(
      main.getByRole("link", { name: "Open your analysis" }),
    ).toHaveAttribute("href", "/app/investments");
  });

  test("AC-APP-011J-10: history refreshes when the current set changes state or revision (N2)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rowsFor());
    const staleRow: SetResult = {
      ...seeded.set,
      state: "RECEIVING",
      revision: "1",
      members: seeded.set.members.map((item) => ({
        ...item,
        state: "waiting",
      })),
    };
    fake.historyPages = [{ items: [staleRow], next_cursor: null }];
    let historyCalls = 0;
    fake.onGetHistory = (pageData) => {
      historyCalls += 1;
      if (historyCalls >= 2) pageData.items = [seeded.set];
    };
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    const row = page.locator("#import-history tbody tr").first();
    await expect(row).toContainText("Ready to save");
    await row.getByRole("button", { name: "Cancel" }).click();
    const dialog = page.getByRole("dialog", {
      name: "Cancel this import?",
    });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Cancel import" }).click();
    await expect(row).toContainText("Cancelled");
    expect(fake.cancels).toHaveLength(1);
    expect(fake.cancels[0].body.expected_set_revision).toBe("3");
  });

  test("AC-APP-011J-07: a late success for import A does not change import B and still invalidates queries (N3)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const a = seedReadyReview(fake, rowsFor("Example A"));
    const b = seedReadyReview(fake, rowsFor("Example B"));
    fake.historyPages = [{ items: [b.set], next_cursor: null }];
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.goto(`/app/import?set=${a.set.id}`);
    const main = page.getByRole("main");
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(
      main.getByRole("heading", { name: "Confirm this import" }),
    ).toBeVisible();
    fake.confirmGate = () => gate;
    await main.getByRole("button", { name: "Save import" }).click();
    await expect.poll(() => fake.confirms.length).toBe(1);
    await page
      .locator("#import-history tbody tr")
      .first()
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(page).toHaveURL(new RegExp(`/app/import\\?set=${b.set.id}$`));
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    await expect(main).toContainText("Example B");
    await page.waitForTimeout(200);
    const historyBefore = fake.historyRequests;
    fake.confirmGate = undefined;
    release();
    await expect.poll(() => fake.savedCount).toBe(1);
    await expect
      .poll(() => fake.historyRequests, { timeout: 3000 })
      .toBeGreaterThan(historyBefore);
    await expect(page).toHaveURL(new RegExp(`/app/import\\?set=${b.set.id}$`));
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    await expect(main).toContainText("Example B");
    await expect(main).not.toContainText("Nothing changed");
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(
      main.getByRole("heading", { name: "Confirm this import" }),
    ).toBeVisible();
    await main.getByRole("button", { name: "Save import" }).click();
    await expect(page).toHaveURL(/\/app\/investments$/);
    expect(fake.confirms).toHaveLength(2);
    expect(fake.confirms[1].previewId).toBe(b.page.id);
  });

  test("AC-APP-011J-07: a late no-change for import A does not show under import B (N3)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const a = seedReadyReview(fake, rowsFor("Example A"), {
      flow: { confirmNoChange: true },
    });
    const b = seedReadyReview(fake, rowsFor("Example B"));
    fake.historyPages = [{ items: [b.set], next_cursor: null }];
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.goto(`/app/import?set=${a.set.id}`);
    const main = page.getByRole("main");
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(
      main.getByRole("heading", { name: "Confirm this import" }),
    ).toBeVisible();
    fake.confirmGate = () => gate;
    await main.getByRole("button", { name: "Save import" }).click();
    await expect.poll(() => fake.confirms.length).toBe(1);
    await page
      .locator("#import-history tbody tr")
      .first()
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(page).toHaveURL(new RegExp(`/app/import\\?set=${b.set.id}$`));
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    fake.confirmGate = undefined;
    release();
    await expect.poll(() => fake.savedCount).toBe(1);
    await page.waitForTimeout(150);
    await expect(page).toHaveURL(new RegExp(`/app/import\\?set=${b.set.id}$`));
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    await expect(main).toContainText("Example B");
    await expect(main).not.toContainText("Nothing changed");
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(
      main.getByRole("heading", { name: "Confirm this import" }),
    ).toBeVisible();
    await expect(main).not.toContainText("Nothing changed");
  });

  test("AC-APP-011J-07: a late error for import A does not read or alter import B (N3)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const a = seedReadyReview(fake, rowsFor("Example A"), {
      flow: {
        confirmFailures: [{ status: 409, code: "import_stale" }],
      },
    });
    const b = seedReadyReview(fake, rowsFor("Example B"));
    fake.historyPages = [{ items: [b.set], next_cursor: null }];
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.goto(`/app/import?set=${a.set.id}`);
    const main = page.getByRole("main");
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(
      main.getByRole("heading", { name: "Confirm this import" }),
    ).toBeVisible();
    fake.confirmGate = () => gate;
    await main.getByRole("button", { name: "Save import" }).click();
    await expect.poll(() => fake.confirms.length).toBe(1);
    await page
      .locator("#import-history tbody tr")
      .first()
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(page).toHaveURL(new RegExp(`/app/import\\?set=${b.set.id}$`));
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    await page.waitForTimeout(150);
    const readsBefore = fake.setReads;
    fake.confirmGate = undefined;
    release();
    await page.waitForTimeout(200);
    expect(fake.setReads).toBe(readsBefore);
    expect(fake.cancels).toEqual([]);
    await expect(
      main.getByRole("button", { name: "Upload again" }),
    ).toHaveCount(0);
    await expect(page).toHaveURL(new RegExp(`/app/import\\?set=${b.set.id}$`));
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    await expect(main).toContainText("Example B");
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(
      main.getByRole("heading", { name: "Confirm this import" }),
    ).toBeVisible();
    await main.getByRole("button", { name: "Save import" }).click();
    await expect(page).toHaveURL(/\/app\/investments$/);
    expect(fake.confirms).toHaveLength(2);
    expect(fake.confirms[1].previewId).toBe(b.page.id);
  });

  test("AC-APP-011J-09: a definite refusal after an unknown confirmation names the problem and keeps Check again (N4)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rowsFor(), {
      flow: {
        confirmFailures: [
          { status: 503, code: "import_commit_uncertain" },
          { status: 409, code: "source_unavailable" },
        ],
      },
    });
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("button", { name: "Save import" }).click();
    await expect(main).toContainText(
      "We could not tell whether this was saved.",
    );
    const readsBefore = fake.setReads;
    await main.getByRole("button", { name: "Check again" }).click();
    await expect.poll(() => fake.confirms.length).toBe(2);
    await expect(main).toContainText(
      "The source was turned off or changed. Open the Parser Plugin Store.",
    );
    await expect(main).toContainText(
      "We could not tell whether this was saved.",
    );
    await expect(
      main.getByRole("button", { name: "Check again" }),
    ).toBeVisible();
    await expect(
      main.getByRole("button", { name: "Back to review" }),
    ).toHaveCount(0);
    await expect(
      main.getByRole("button", { name: "Cancel import" }),
    ).toHaveCount(0);
    await expect(main).not.toContainText("Nothing from this file was saved.");
    expect(fake.setReads).toBeGreaterThan(readsBefore);
    expect(fake.confirms[1].body).toEqual(fake.confirms[0].body);
    await main.getByRole("button", { name: "Check again" }).click();
    await expect(page).toHaveURL(/\/app\/investments$/);
    expect(fake.confirms).toHaveLength(3);
    expect(fake.confirms[2].body).toEqual(fake.confirms[0].body);
  });

  test("AC-APP-011J-09: a definite refusal after unknown outcome reports saved when the set is COMMITTED (N4)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rowsFor(), {
      flow: {
        confirmFailures: [
          { status: 503, code: "import_commit_uncertain" },
          { status: 409, code: "source_unavailable", commit: true },
        ],
      },
    });
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("button", { name: "Save import" }).click();
    await expect(main).toContainText(
      "We could not tell whether this was saved.",
    );
    const readsBefore = fake.setReads;
    await main.getByRole("button", { name: "Check again" }).click();
    await expect(main).toContainText("This import was saved.");
    await expect(
      main.getByRole("link", { name: "Open Total" }),
    ).toHaveAttribute("href", "/app/total");
    await expect(main).not.toContainText(
      "The source was turned off or changed.",
    );
    expect(fake.setReads).toBeGreaterThan(readsBefore);
  });

  test("AC-APP-011J-07: a saved set found after a failed uncertain read invalidates history and analysis (round 1 note)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rowsFor(), {
      flow: {
        confirmFailures: [
          { status: 503, code: "import_commit_uncertain" },
          { status: 409, code: "import_expired", commit: true },
        ],
      },
    });
    fake.historyPages = [{ items: [seeded.set], next_cursor: null }];
    await page.goto("/app/investments");
    await expect
      .poll(() => fake.analysisRequests.length, { timeout: 3000 })
      .toBe(1);
    const navigation = page.getByRole("navigation");
    await navigation
      .getByRole("link", { name: "Import Data", exact: true })
      .click();
    await expect(page).toHaveURL(/\/app\/import$/);
    await page
      .locator("#import-history tbody tr")
      .first()
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(page).toHaveURL(new RegExp(`set=${seeded.set.id}`));
    const main = page.getByRole("main");
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    await main.getByRole("button", { name: "Save import" }).click();
    await expect(main).toContainText(
      "We could not tell whether this was saved.",
    );
    fake.setReadFailures = [{ status: 503, code: "internal_error" }];
    await main.getByRole("button", { name: "Check again" }).click();
    await expect(main.getByRole("button", { name: "Try again" })).toBeVisible();
    await page.waitForTimeout(150);
    const historyBefore = fake.historyRequests;
    await main.getByRole("button", { name: "Try again" }).click();
    await expect(main).toContainText("This import was saved.");
    await expect
      .poll(() => fake.historyRequests, { timeout: 3000 })
      .toBeGreaterThan(historyBefore);
    const analysisBefore = fake.analysisRequests.length;
    await navigation
      .getByRole("link", { name: "Stock/Bond", exact: true })
      .click();
    await expect(page).toHaveURL(/\/app\/investments$/);
    await expect
      .poll(() => fake.analysisRequests.length, { timeout: 3000 })
      .toBeGreaterThan(analysisBefore);
  });
});

test.describe("APP-011J repair round 3", () => {
  const rowsFor = (
    label = "Example TFSA",
    role: AccountRole = "investment",
  ) => {
    const account = accountEntity("1", label, role);
    const asset = instrumentEntity("2", "XEQT");
    return [
      account,
      asset,
      factRow("records", "20", {
        record: positionRecord("1", "2", "Example ETF", "10", {
          amount: "250.00",
          currency: "CAD",
        }),
      }),
    ] as PreviewRow[];
  };

  const openConfirm = async (page: Page, setId: string) => {
    await page.goto(`/app/import?set=${setId}`);
    const main = page.getByRole("main");
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(
      main.getByRole("heading", { name: "Confirm this import" }),
    ).toBeVisible();
    return main;
  };

  const finalStates: {
    state: SetState;
    member: MemberResult["state"];
  }[] = [
    { state: "EXPIRED", member: "expired" },
    { state: "CANCELLED", member: "cancelled" },
    { state: "REJECTED", member: "rejected" },
  ];
  const confirmErrors = [
    { status: 404, code: "not_found" },
    { status: 429, code: "import_busy" },
  ];

  for (const { state, member } of finalStates) {
    for (const failure of confirmErrors) {
      test(`AC-APP-011J-07 and AC-APP-011J-09: ${state} with ${failure.status} clears uncertain and shows its reason (R1)`, async ({
        page,
      }) => {
        const fake = newFake();
        await mockV2(page, fake);
        const seeded = seedReadyReview(fake, rowsFor(), {
          flow: {
            confirmFailures: [
              { status: 503, code: "import_commit_uncertain" },
              failure,
            ],
          },
        });
        const main = await openConfirm(page, seeded.set.id);
        await main.getByRole("button", { name: "Save import" }).click();
        await expect(main).toContainText(
          "We could not tell whether this was saved.",
        );
        seeded.set.state = state;
        seeded.set.revision = bump(seeded.set.revision);
        if (seeded.set.members[0]) seeded.set.members[0].state = member;
        const readsBefore = fake.setReads;
        await main.getByRole("button", { name: "Check again" }).click();
        await expect.poll(() => fake.confirms.length).toBe(2);
        await expect(main).not.toContainText(
          "We could not tell whether this was saved.",
        );
        expect(fake.setReads).toBeGreaterThan(readsBefore);
        expect(fake.confirms[1].body).toEqual(fake.confirms[0].body);
        if (state === "CANCELLED") {
          await expect(main).toContainText("Import cancelled.");
          await expect(
            main.getByRole("heading", { name: "Choose a source and file" }),
          ).toBeVisible();
        } else {
          await expect(main).toContainText(
            state === "EXPIRED"
              ? "This review has expired. Nothing from this file was saved. Files are not kept."
              : "The server refused this file. Nothing from this file was saved. Files are not kept.",
          );
          await expect(
            main.getByRole("button", { name: "Upload again" }),
          ).toBeVisible();
        }
      });
    }
  }

  test("AC-APP-011J-08: reopening the same import while its confirmation is pending sends no second request (R2)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rowsFor());
    fake.historyPages = [{ items: [seeded.set], next_cursor: null }];
    const main = await openConfirm(page, seeded.set.id);
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    fake.confirmGate = () => gate;
    await main.getByRole("button", { name: "Save import" }).click();
    await expect.poll(() => fake.confirms.length).toBe(1);
    try {
      await page
        .locator("#import-history tbody tr")
        .first()
        .getByRole("button", { name: "Continue" })
        .click();
      await expect(
        main.getByRole("heading", { name: "Review this file" }),
      ).toBeVisible();
      await main
        .locator(".v2-imports-actions")
        .getByRole("button", { name: "Continue" })
        .click();
      await expect(
        main.getByRole("heading", { name: "Confirm this import" }),
      ).toBeVisible();
      const save = main
        .locator(".v2-imports-actions")
        .getByRole("button")
        .first();
      await expect(save).toHaveText("Saving…");
      await expect(save).toBeDisabled();
      expect(fake.confirms).toHaveLength(1);
    } finally {
      fake.confirmGate = undefined;
      release();
    }
    await expect(page).toHaveURL(/\/app\/investments$/);
    expect(fake.confirms).toHaveLength(1);
    expect(fake.savedCount).toBe(1);
  });

  test("AC-APP-011J-08: reopening an unsettled import keeps its uncertain state and request object (R2)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rowsFor(), {
      flow: {
        confirmFailures: [{ status: 503, code: "import_commit_uncertain" }],
      },
    });
    fake.historyPages = [{ items: [seeded.set], next_cursor: null }];
    const main = await openConfirm(page, seeded.set.id);
    await main.getByRole("button", { name: "Save import" }).click();
    await expect(main).toContainText(
      "We could not tell whether this was saved.",
    );
    await page
      .getByRole("navigation")
      .getByRole("link", { name: "Import Data", exact: true })
      .click();
    await page
      .locator("#import-history tbody tr")
      .first()
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(page).toHaveURL(new RegExp(`set=${seeded.set.id}`));
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toBeVisible();
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(
      main.getByRole("heading", { name: "Confirm this import" }),
    ).toBeVisible();
    await expect(main).toContainText(
      "We could not tell whether this was saved.",
    );
    await expect(main.getByRole("button", { name: "Save import" })).toHaveCount(
      0,
    );
    await main.getByRole("button", { name: "Check again" }).click();
    await expect(page).toHaveURL(/\/app\/investments$/);
    expect(fake.confirms).toHaveLength(2);
    expect(fake.confirms[1].body).toEqual(fake.confirms[0].body);
  });

  test("AC-APP-011J-07: a saved set applies before its history refresh finishes (R3)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rowsFor(), {
      flow: {
        confirmFailures: [
          { status: 503, code: "import_commit_uncertain" },
          { status: 409, code: "source_unavailable", commit: true },
        ],
      },
    });
    const main = await openConfirm(page, seeded.set.id);
    await main.getByRole("button", { name: "Save import" }).click();
    await expect(main).toContainText(
      "We could not tell whether this was saved.",
    );
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    fake.historyGate = () => gate;
    const historyBefore = fake.historyRequests;
    try {
      await main.getByRole("button", { name: "Check again" }).click();
      await expect
        .poll(() => fake.historyRequests, { timeout: 3000 })
        .toBeGreaterThan(historyBefore);
      await expect(main).toContainText("This import was saved.", {
        timeout: 1500,
      });
    } finally {
      fake.historyGate = undefined;
      release();
    }
  });

  test("AC-APP-011J-07 and AC-APP-011J-08: browser Back advances the flow so import B's late no-change does not affect import A (E1)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const a = seedReadyReview(fake, rowsFor("Example A"));
    const b = seedReadyReview(fake, rowsFor("Example B"), {
      flow: { confirmNoChange: true },
    });
    fake.historyPages = [{ items: [b.set], next_cursor: null }];
    await page.goto(`/app/import?set=${a.set.id}`);
    const main = page.getByRole("main");
    await expect(main).toContainText("Example A");
    await page
      .getByRole("navigation")
      .getByRole("link", { name: "Import Data", exact: true })
      .click();
    await page
      .locator("#import-history tbody tr")
      .first()
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(page).toHaveURL(new RegExp(`set=${b.set.id}`));
    await expect(main).toContainText("Example B");
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    fake.confirmGate = () => gate;
    await main.getByRole("button", { name: "Save import" }).click();
    await expect.poll(() => fake.confirms.length).toBe(1);
    try {
      await page.goBack();
      await expect(page).toHaveURL(new RegExp(`set=${a.set.id}`));
      await expect(main).toContainText("Example A");
    } finally {
      fake.confirmGate = undefined;
      release();
    }
    await expect.poll(() => fake.savedCount).toBe(1);
    await page.waitForTimeout(200);
    await expect(page).toHaveURL(new RegExp(`set=${a.set.id}`));
    await expect(main).toContainText("Example A");
    await expect(main).not.toContainText("Nothing changed");
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(
      main.getByRole("heading", { name: "Confirm this import" }),
    ).toBeVisible();
    await expect(
      main.getByRole("button", { name: "Save import" }),
    ).toBeVisible();
    await expect(main).not.toContainText("Nothing changed");
  });

  test("AC-APP-011J-07 and AC-APP-011J-08: browser Back advances the flow so import B's late stale error stays out of import A (E1)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const a = seedReadyReview(fake, rowsFor("Example A"));
    const b = seedReadyReview(fake, rowsFor("Example B"), {
      flow: {
        confirmFailures: [{ status: 409, code: "import_stale" }],
      },
    });
    fake.historyPages = [{ items: [b.set], next_cursor: null }];
    await page.goto(`/app/import?set=${a.set.id}`);
    const main = page.getByRole("main");
    await expect(main).toContainText("Example A");
    await page
      .getByRole("navigation")
      .getByRole("link", { name: "Import Data", exact: true })
      .click();
    await page
      .locator("#import-history tbody tr")
      .first()
      .getByRole("button", { name: "Continue" })
      .click();
    await expect(page).toHaveURL(new RegExp(`set=${b.set.id}`));
    await expect(main).toContainText("Example B");
    await main
      .locator(".v2-imports-actions")
      .getByRole("button", { name: "Continue" })
      .click();
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    fake.confirmGate = () => gate;
    await main.getByRole("button", { name: "Save import" }).click();
    await expect.poll(() => fake.confirms.length).toBe(1);
    try {
      await page.goBack();
      await expect(page).toHaveURL(new RegExp(`set=${a.set.id}`));
      await expect(main).toContainText("Example A");
    } finally {
      fake.confirmGate = undefined;
      release();
    }
    await page.waitForTimeout(250);
    await expect(page).toHaveURL(new RegExp(`set=${a.set.id}`));
    await expect(main).toContainText("Example A");
    await expect(
      main.getByRole("button", { name: "Upload again" }),
    ).toHaveCount(0);
    await expect(main).not.toContainText("This review is out of date");
  });

  test("AC-APP-011J-10: the Import Data link without a set clears the current review and shows step 1 (E2)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rowsFor("Example A"));
    await page.goto(`/app/import?set=${seeded.set.id}`);
    const main = page.getByRole("main");
    await expect(main).toContainText("Example A");
    await page
      .getByRole("navigation")
      .getByRole("link", { name: "Import Data", exact: true })
      .click();
    await expect(page).toHaveURL(/\/app\/import$/);
    await expect(
      main.getByRole("heading", { name: "Choose a source and file" }),
    ).toBeVisible();
    await expect(
      main.getByRole("heading", { name: "Review this file" }),
    ).toHaveCount(0);
    await expect(main).not.toContainText("Example A");
  });

  test("AC-APP-011J-07 and AC-APP-011J-08: a late success does not navigate after the import page unmounts but still invalidates analysis (E3)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rowsFor("Example Crypto", "crypto"));
    const main = await openConfirm(page, seeded.set.id);
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    fake.confirmGate = () => gate;
    await main.getByRole("button", { name: "Save import" }).click();
    await expect.poll(() => fake.confirms.length).toBe(1);
    try {
      await page
        .getByRole("navigation")
        .getByRole("link", { name: "Stock/Bond", exact: true })
        .click();
      await expect(page).toHaveURL(/\/app\/investments$/);
      await expect
        .poll(() => fake.analysisRequests.length, { timeout: 3000 })
        .toBe(1);
    } finally {
      fake.confirmGate = undefined;
      release();
    }
    await expect.poll(() => fake.savedCount).toBe(1);
    const before = fake.analysisRequests.length;
    await expect
      .poll(() => fake.analysisRequests.length, { timeout: 3000 })
      .toBeGreaterThan(before);
    await page.waitForTimeout(200);
    await expect(page).toHaveURL(/\/app\/investments$/);
  });

  test("AC-APP-011J-08: Saving does not wait for the history refresh after a successful confirmation (E4)", async ({
    page,
  }) => {
    const fake = newFake();
    await mockV2(page, fake);
    const seeded = seedReadyReview(fake, rowsFor());
    const main = await openConfirm(page, seeded.set.id);
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    fake.historyGate = () => gate;
    const historyBefore = fake.historyRequests;
    try {
      await main.getByRole("button", { name: "Save import" }).click();
      await expect.poll(() => fake.confirms.length).toBe(1);
      await expect
        .poll(() => fake.historyRequests, { timeout: 3000 })
        .toBeGreaterThan(historyBefore);
      await expect(page).toHaveURL(/\/app\/investments$/, { timeout: 1500 });
    } finally {
      fake.historyGate = undefined;
      release();
    }
    expect(fake.savedCount).toBe(1);
  });
});
