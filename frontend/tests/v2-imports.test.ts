import { afterEach, describe, expect, it, vi } from "vitest";
import { catalogs } from "../src/lib/i18n";
import {
  clearTransport,
  UNAUTHORIZED_EVENT,
  upload,
  V2Error,
} from "../src/v2/api";
import {
  buildDecisions,
  counts,
  destination,
  entityKey,
  fileProblem,
  importFailure,
  importStep,
  isExpired,
  isFinal,
  MAX_FILE_BYTES,
  MAX_MAPPINGS,
  matchPlan,
  newEntries,
  pollDelay,
  refusalReasons,
  reviewResult,
  type ActivityRecord,
  type EntityKind,
  type FactRow,
  type MemberResult,
  type PositionRecord,
  type PreviewPage,
  type PreviewRow,
  type SetResult,
  type SetState,
  type SourceEntityRow,
  type Target,
  type TargetCandidateRow,
} from "../src/v2/imports-model";

const HASH = "a".repeat(64);
const MEMBER_ID = "00000000-0000-4000-8000-0000000000a1";
const SET_ID = "00000000-0000-4000-8000-0000000000b1";
const PREVIEW_ID = "00000000-0000-4000-8000-0000000000c1";
const instant = (token = "2026-12-31T12:00:00Z") => ({
  tag: "instant" as const,
  token,
  zone: null,
  fractional_digits: 0,
});

function member(overrides: Partial<MemberResult> = {}): MemberResult {
  return {
    id: "00000000-0000-4000-8000-0000000000d1",
    ordinal: 0,
    connection_id: "00000000-0000-4000-8000-0000000000e1",
    installation_id: HASH,
    format_version: "holdings-v1",
    state: "waiting",
    error_code: null,
    cleanup_state: "not_needed",
    ...overrides,
  };
}

function setResult(overrides: Partial<SetResult> = {}): SetResult {
  return {
    id: SET_ID,
    state: "READY",
    revision: "7",
    created_at: instant("2026-12-31T11:00:00Z"),
    expires_at: instant("2027-01-01T11:00:00Z"),
    members: [member()],
    preview_id: PREVIEW_ID,
    receipt_id: null,
    cleanup_state: "not_needed",
    ...overrides,
  };
}

function page(overrides: Partial<PreviewPage> = {}): PreviewPage {
  return {
    id: PREVIEW_ID,
    set_id: SET_ID,
    set_revision: "8",
    state: "READY",
    preview_digest: HASH,
    expires_at: instant("2027-01-01T11:00:00Z"),
    rows: [],
    next_cursor: null,
    can_confirm: true,
    ...overrides,
  };
}

function accountEntity(
  local: string,
  label: string,
  overrides: Partial<Extract<SourceEntityRow, { entity_kind: "account" }>> = {},
): Extract<SourceEntityRow, { entity_kind: "account" }> {
  return {
    type: "source_entity",
    member_id: MEMBER_ID,
    entity_kind: "account",
    local_id: local,
    source: {
      category: "brokerage",
      role: "investment",
      label,
      masked_identifier: null,
    },
    ...overrides,
  };
}

function instrumentEntity(
  local: string,
  symbol: string | null,
  currency: string | null = "CAD",
  ticker: string | null = null,
): Extract<SourceEntityRow, { entity_kind: "instrument" }> {
  return {
    type: "source_entity",
    member_id: MEMBER_ID,
    entity_kind: "instrument",
    local_id: local,
    source: {
      kind: "SECURITY",
      symbol,
      ticker,
      mic: null,
      currency,
    },
  };
}

function issuerEntity(
  local: string,
  label: string,
): Extract<SourceEntityRow, { entity_kind: "issuer" }> {
  return {
    type: "source_entity",
    member_id: MEMBER_ID,
    entity_kind: "issuer",
    local_id: local,
    source: { label },
  };
}

function target(
  id: string,
  mode: Target["mode"] = "existing",
  version = HASH,
): Target {
  return { mode, id, version };
}

function candidate(entity: SourceEntityRow, value: Target): TargetCandidateRow {
  return {
    type: "target_candidate",
    candidate: {
      member_id: entity.member_id,
      entity_kind: entity.entity_kind,
      local_id: entity.local_id,
      target: value,
    },
  };
}

function fact(overrides: Partial<FactRow> = {}): FactRow {
  return {
    type: "fact",
    member_id: MEMBER_ID,
    collection: "records",
    local_id: "1",
    action: "append",
    record: null,
    scope: null,
    required_decision: null,
    ...overrides,
  };
}

function position(overrides: Partial<PositionRecord> = {}): PositionRecord {
  return {
    record_type: "position",
    source_account_local_id: "1",
    asset_local_id: "2",
    name: "Example security",
    quantity: "10",
    market_value: { amount: "100.00", currency: "CAD" },
    as_of: { token: "2026-12-01T00:00:00Z" },
    ...overrides,
  };
}

function activity(overrides: Partial<ActivityRecord> = {}): ActivityRecord {
  return {
    record_type: "activity",
    source_account_local_id: "1",
    event_time: { token: "2026-12-02T15:00:00Z" },
    kind: "BUY",
    source_type: "order",
    status: "completed",
    legs: [],
    cash_flow: null,
    ...overrides,
  };
}

function validLedgerRows(): PreviewRow[] {
  const account = accountEntity("1", "Example TFSA");
  const asset = instrumentEntity("2", "XEQT");
  return [
    account,
    asset,
    candidate(account, target("00000000-0000-4000-8000-000000000f01")),
    candidate(
      account,
      target("00000000-0000-4000-8000-000000000f02", "proposed"),
    ),
    candidate(asset, target("00000000-0000-4000-8000-000000000f03")),
    candidate(
      asset,
      target("00000000-0000-4000-8000-000000000f04", "proposed"),
    ),
    fact({ collection: "records", local_id: "3", record: position() }),
    fact({ collection: "coverage", local_id: "4" }),
    fact({ collection: "snapshots", local_id: "5" }),
    fact({ collection: "membership", local_id: "6" }),
    fact({ collection: "records", local_id: "7", action: "duplicate" }),
    { type: "effect", effect: {} },
    { type: "head", head: {} },
    { type: "member", member: member() },
    {
      type: "diagnostic",
      member_id: MEMBER_ID,
      diagnostic: { code: "market_math", severity: "warning" },
    },
  ];
}

function repeatedEntities(count: number): PreviewRow[] {
  const rows: PreviewRow[] = [];
  for (let index = 0; index < count; index++) {
    const entity = instrumentEntity(String(index), `S${index}`);
    rows.push(
      entity,
      candidate(entity, target(`proposed-${index}`, "proposed")),
    );
  }
  return rows;
}

afterEach(() => {
  clearTransport();
  vi.unstubAllGlobals();
});

describe("AC-APP-011J-09 file checks", () => {
  it("checks the type, empty size and the exact 10 MB limit", () => {
    expect(fileProblem({ name: "report.pdf", size: 10 })).toBe("type");
    expect(fileProblem({ name: "report.CSV", size: 10 })).toBeNull();
    expect(fileProblem({ name: "report.csv", size: 0 })).toBe("empty");
    expect(
      fileProblem({ name: "report.csv", size: MAX_FILE_BYTES }),
    ).toBeNull();
    expect(fileProblem({ name: "report.csv", size: MAX_FILE_BYTES + 1 })).toBe(
      "large",
    );
    expect(fileProblem({ name: "report.csv", size: -1 })).toBeNull();
  });
});

describe("AC-APP-011J-10 set state helpers", () => {
  it("classifies final and waiting states", () => {
    for (const state of [
      "COMMITTED",
      "REJECTED",
      "CANCELLED",
      "EXPIRED",
    ] as const)
      expect(isFinal(state)).toBe(true);
    for (const state of [
      "RECEIVING",
      "NORMALIZING",
      "RECONCILING",
      "NEEDS_MAPPING",
      "CONFLICT",
      "READY",
    ] as const)
      expect(isFinal(state)).toBe(false);
  });

  it("is expired one millisecond before and exactly at the limit", () => {
    const set = setResult({
      state: "READY",
      expires_at: instant("2026-12-31T12:00:00Z"),
    });
    const limit = Date.parse("2026-12-31T12:00:00Z");
    expect(isExpired(set, limit - 1)).toBe(false);
    expect(isExpired(set, limit)).toBe(true);
    expect(isExpired(setResult({ state: "EXPIRED" }), 0)).toBe(true);
    expect(
      isExpired(
        setResult({
          state: "COMMITTED",
          expires_at: instant("2020-01-01T00:00:00Z"),
        }),
        limit,
      ),
    ).toBe(false);
  });

  it("maps every state and the confirming flag to a step", () => {
    expect(importStep(null, false)).toBe(1);
    for (const state of ["REJECTED", "CANCELLED", "EXPIRED"] as const)
      expect(importStep(setResult({ state }), false)).toBe(1);
    for (const state of [
      "RECEIVING",
      "NORMALIZING",
      "RECONCILING",
      "NEEDS_MAPPING",
      "CONFLICT",
    ] as const)
      expect(importStep(setResult({ state }), true)).toBe(2);
    expect(importStep(setResult({ state: "READY" }), false)).toBe(2);
    expect(importStep(setResult({ state: "READY" }), true)).toBe(3);
    expect(importStep(setResult({ state: "COMMITTED" }), false)).toBe(3);
    expect(importStep(setResult({ state: "COMMITTED" }), true)).toBe(3);
  });

  it("polls at 3, 5 and 10 seconds", () => {
    expect([0, 1, 2, 3, 4, 5, 100].map(pollDelay)).toEqual([
      3_000, 3_000, 5_000, 5_000, 10_000, 10_000, 10_000,
    ]);
  });
});

describe("AC-APP-011J-04 and AC-APP-011J-05 matching", () => {
  function askRows() {
    const accountQuestion = accountEntity("1", "Example TFSA");
    const accountNew = accountEntity("2", "Example Cash");
    const securityKnown = instrumentEntity("3", "XEQT");
    const securityNew = instrumentEntity("4", "NEW");
    const issuerNew = issuerEntity("5", "Example issuer");
    const rows: PreviewRow[] = [
      accountQuestion,
      candidate(accountQuestion, target("existing-account")),
      candidate(accountQuestion, target("proposed-account", "proposed")),
      accountNew,
      candidate(accountNew, target("proposed-cash", "proposed")),
      securityKnown,
      candidate(securityKnown, target("existing-security")),
      candidate(securityKnown, target("proposed-security", "proposed")),
      securityNew,
      candidate(securityNew, target("proposed-new", "proposed")),
      issuerNew,
      candidate(issuerNew, target("proposed-issuer", "proposed")),
    ];
    return {
      rows,
      accountQuestion,
      accountNew,
      securityKnown,
      securityNew,
      issuerNew,
    };
  }

  it("detects too many entities before asking questions", () => {
    const rows = repeatedEntities(MAX_MAPPINGS + 1);
    expect(matchPlan(rows)).toEqual({
      kind: "tooMany",
      count: MAX_MAPPINGS + 1,
    });
    const plan = matchPlan(repeatedEntities(MAX_MAPPINGS));
    expect(plan.kind).toBe("ask");
    if (plan.kind !== "ask") return;
    expect(plan.questions).toEqual([]);
    expect(plan.automatic).toHaveLength(MAX_MAPPINGS);
    expect(plan.automatic[0].target).toEqual(target("proposed-0", "proposed"));
  });

  it("refuses two saved candidates or a shared saved target before asking", () => {
    const one = accountEntity("1", "First");
    const two = accountEntity("2", "Second");
    const twice: PreviewRow[] = [
      one,
      candidate(one, target("same")),
      candidate(one, target("other")),
      candidate(one, target("proposed", "proposed")),
    ];
    expect(matchPlan(twice)).toEqual({
      kind: "ambiguous",
      entities: [one],
    });
    const shared: PreviewRow[] = [
      one,
      two,
      candidate(one, target("same")),
      candidate(one, target("proposed-1", "proposed")),
      candidate(two, target("same")),
      candidate(two, target("proposed-2", "proposed")),
    ];
    expect(matchPlan(shared)).toEqual({
      kind: "ambiguous",
      entities: [one, two],
    });
    // The limit check runs before ambiguity.
    const many = [...shared];
    while (
      many.filter((row) => row.type === "source_entity").length <= MAX_MAPPINGS
    )
      many.push(instrumentEntity(String(many.length + 10), "X"));
    expect(matchPlan(many)).toMatchObject({ kind: "tooMany" });
  });

  it("asks only accounts with one existing candidate and decides everything else", () => {
    const {
      rows,
      accountQuestion,
      accountNew,
      securityKnown,
      securityNew,
      issuerNew,
    } = askRows();
    const plan = matchPlan(rows);
    expect(plan.kind).toBe("ask");
    if (plan.kind !== "ask") return;
    expect(plan.questions).toHaveLength(1);
    expect(plan.questions[0].entity).toBe(accountQuestion);
    expect(plan.questions[0].existing).toEqual(target("existing-account"));
    expect(plan.questions[0].proposed).toEqual(
      target("proposed-account", "proposed"),
    );
    expect(
      plan.automatic.map((item) => [item.entity.local_id, item.target]),
    ).toEqual([
      [accountNew.local_id, target("proposed-cash", "proposed")],
      [securityKnown.local_id, target("existing-security")],
      [securityNew.local_id, target("proposed-new", "proposed")],
      [issuerNew.local_id, target("proposed-issuer", "proposed")],
    ]);
  });

  it("builds decisions with existing and proposed mappings only", () => {
    const {
      rows,
      accountQuestion,
      accountNew,
      securityKnown,
      securityNew,
      issuerNew,
    } = askRows();
    const plan = matchPlan(rows);
    if (plan.kind !== "ask") throw new Error("expected ask");
    const set = setResult({ id: SET_ID, revision: "7" });
    const decisions = buildDecisions(
      set,
      plan,
      { [entityKey(accountQuestion)]: "existing" },
      "operation-1",
    );
    expect(decisions.set_id).toBe(SET_ID);
    expect(decisions.decisions).toMatchObject({
      version: 2,
      operation_id: "operation-1",
      expected_set_revision: "7",
      authorities: [],
      parents: [],
      closures: [],
    });
    expect(decisions.decisions.mappings).toHaveLength(5);
    expect(
      decisions.decisions.mappings.find(
        (item) => item.local_id === accountQuestion.local_id,
      ),
    ).toEqual({
      member_id: MEMBER_ID,
      entity_kind: "account",
      local_id: "1",
      target: target("existing-account"),
    });
    expect(
      decisions.decisions.mappings.find(
        (item) => item.local_id === securityKnown.local_id,
      )?.target,
    ).toEqual(target("existing-security"));
    expect(
      decisions.decisions.new_entities.map((item) => [
        item.kind,
        item.local_id,
        item.id,
        item.version,
      ]),
    ).toEqual([
      ["account", accountNew.local_id, "proposed-cash", HASH],
      ["instrument", securityNew.local_id, "proposed-new", HASH],
      ["issuer", issuerNew.local_id, "proposed-issuer", HASH],
    ]);

    const proposed = buildDecisions(
      set,
      plan,
      { [entityKey(accountQuestion)]: "proposed" },
      "operation-2",
    );
    expect(
      proposed.decisions.mappings.find(
        (item) => item.local_id === accountQuestion.local_id,
      )?.target,
    ).toEqual(target("proposed-account", "proposed"));
    expect(proposed.decisions.new_entities).toHaveLength(4);
    expect(proposed.decisions.new_entities).toContainEqual({
      kind: "account",
      id: "proposed-account",
      version: HASH,
      member_id: MEMBER_ID,
      local_id: accountQuestion.local_id,
    });
    expect(() => buildDecisions(set, plan, {}, "operation-3")).toThrow();
  });

  it("returns no questions when no account has one existing candidate", () => {
    const security = instrumentEntity("1", "XEQT");
    const rows: PreviewRow[] = [
      security,
      candidate(security, target("existing-security")),
      candidate(security, target("proposed-security", "proposed")),
    ];
    const plan = matchPlan(rows);
    expect(plan).toEqual({
      kind: "ask",
      questions: [],
      automatic: [{ entity: security, target: target("existing-security") }],
    });
  });
});

describe("AC-APP-011J-02, AC-APP-011J-03 and AC-APP-011J-06 review", () => {
  it("accepts a READY page with only new and duplicate facts", () => {
    const rows = validLedgerRows();
    const review = reviewResult(page(), rows);
    expect(review).toEqual({
      supported: true,
      reasons: [],
      affected: { records: 0, coverage: 0, snapshots: 0, membership: 0 },
      missingAccounts: [],
    });
    expect(counts(rows)).toEqual({ records: 1, supporting: 3, saved: 1 });
  });

  it("refuses every page-level condition it does not know", () => {
    const rows = validLedgerRows();
    for (const bad of [
      page({ state: "CONFLICT" }),
      page({ can_confirm: false }),
      page({ preview_digest: null }),
      page({ next_cursor: "next" }),
    ]) {
      const review = reviewResult(bad, rows);
      expect(review.supported).toBe(false);
      expect(review.reasons).toEqual(["unknown"]);
    }
  });

  it("reports the specific reasons in their fixed order", () => {
    const rows: PreviewRow[] = [
      { type: "mystery" },
      { type: "absent_account", label: "Example TFSA" },
      fact({
        collection: "snapshots",
        local_id: "1",
        action: "conflict",
        required_decision: "authority",
      }),
      fact({
        collection: "membership",
        local_id: "2",
        action: "conflict",
        required_decision: "parent",
      }),
      fact({
        collection: "coverage",
        local_id: "3",
        action: "conflict",
        required_decision: "parent",
      }),
      fact({
        collection: "records",
        local_id: "4",
        action: "conflict",
        required_decision: "identity",
      }),
      { type: "competing_streams", pair_count: "2" },
    ];
    expect(refusalReasons(rows)).toEqual({
      reasons: [
        "missingAccount",
        "older",
        "accountList",
        "orders",
        "changed",
        "otherSource",
        "unknown",
      ],
      affected: { records: 1, coverage: 1, snapshots: 1, membership: 1 },
      missingAccounts: ["Example TFSA"],
    });
    expect(reviewResult(page({ state: "CONFLICT" }), rows)).toMatchObject({
      supported: false,
      reasons: [
        "missingAccount",
        "older",
        "accountList",
        "orders",
        "changed",
        "otherSource",
        "unknown",
      ],
    });
  });

  it("treats a snapshot authority conflict and its children as older", () => {
    const rows: PreviewRow[] = [
      fact({
        collection: "snapshots",
        local_id: "1",
        action: "conflict",
        required_decision: "authority",
      }),
      fact({
        collection: "records",
        local_id: "2",
        action: "conflict",
        required_decision: "authority",
      }),
      fact({
        collection: "coverage",
        local_id: "3",
        action: "conflict",
        required_decision: "authority",
      }),
    ];
    expect(refusalReasons(rows)).toEqual({
      reasons: ["older"],
      affected: { records: 1, coverage: 1, snapshots: 1, membership: 0 },
      missingAccounts: [],
    });
  });

  it("classifies authority on records or coverage without a snapshot authority as changed", () => {
    const otherMember = "00000000-0000-4000-8000-0000000000a2";
    expect(
      refusalReasons([
        fact({
          collection: "records",
          local_id: "1",
          action: "conflict",
          required_decision: "authority",
        }),
        fact({
          collection: "coverage",
          local_id: "2",
          action: "conflict",
          required_decision: "authority",
        }),
      ]),
    ).toEqual({
      reasons: ["changed"],
      affected: { records: 1, coverage: 1, snapshots: 0, membership: 0 },
      missingAccounts: [],
    });
    // Snapshot authority for another member does not make this member's
    // record authority an older-file conflict.
    expect(
      refusalReasons([
        fact({
          collection: "snapshots",
          local_id: "1",
          action: "conflict",
          required_decision: "authority",
        }),
        fact({
          member_id: otherMember,
          collection: "records",
          local_id: "2",
          action: "conflict",
          required_decision: "authority",
        }),
      ]),
    ).toEqual({
      reasons: ["older", "changed"],
      affected: { records: 1, coverage: 0, snapshots: 1, membership: 0 },
      missingAccounts: [],
    });
  });

  it("classifies records-level identity, unsupported and invented actions", () => {
    for (const required_decision of ["identity", "unsupported"]) {
      const result = refusalReasons([
        fact({
          collection: "records",
          record: position(),
          action: "conflict",
          required_decision,
        }),
      ]);
      expect(result.reasons).toEqual(["changed"]);
    }
    expect(
      refusalReasons([
        fact({
          collection: "records",
          record: position(),
          action: "invented",
        }),
      ]),
    ).toMatchObject({ reasons: ["changed"], affected: { records: 1 } });
    expect(
      refusalReasons([
        fact({
          collection: "records",
          record: position(),
          action: "historical",
        }),
      ]),
    ).toMatchObject({ reasons: ["changed"] });
  });

  it("refuses append records whose account, assets or legs do not check", () => {
    const account = accountEntity("1", "Example TFSA");
    const asset = instrumentEntity("2", "XEQT");
    const goodRows = [account, asset];
    expect(
      refusalReasons([
        ...goodRows,
        fact({ collection: "records", record: position() }),
      ]).reasons,
    ).toEqual([]);
    // Missing asset entity.
    expect(
      refusalReasons([
        account,
        fact({ collection: "records", record: position() }),
      ]).reasons,
    ).toEqual(["unknown"]);
    // Missing account entity.
    expect(
      refusalReasons([
        asset,
        fact({ collection: "records", record: position() }),
      ]).reasons,
    ).toEqual(["unknown"]);
    // Unknown record type.
    expect(
      refusalReasons([
        ...goodRows,
        fact({
          collection: "records",
          record: { record_type: "other" } as unknown as PositionRecord,
        }),
      ]).reasons,
    ).toEqual(["unknown"]);
    // An activity needs a leg or a cash flow.
    expect(
      refusalReasons([
        ...goodRows,
        fact({ collection: "records", record: activity() }),
      ]).reasons,
    ).toEqual(["unknown"]);
    expect(
      refusalReasons([
        ...goodRows,
        fact({
          collection: "records",
          record: activity({
            legs: [
              {
                account_local_id: "1",
                asset_local_id: "2",
                quantity: "1",
                role: "ACQUISITION",
              },
            ],
          }),
        }),
      ]).reasons,
    ).toEqual([]);
    // A leg's asset must also be in the source entities.
    expect(
      refusalReasons([
        ...goodRows,
        fact({
          collection: "records",
          record: activity({
            legs: [
              {
                account_local_id: "1",
                asset_local_id: "9",
                quantity: "1",
                role: "ACQUISITION",
              },
            ],
          }),
        }),
      ]).reasons,
    ).toEqual(["unknown"]);
    expect(
      refusalReasons([
        ...goodRows,
        fact({
          collection: "records",
          record: activity({
            legs: [],
            cash_flow: {
              cash_amount: { amount: "500.00", currency: "CAD" },
              direction: "in",
            },
          }),
        }),
      ]).reasons,
    ).toEqual([]);
  });

  it("keeps refusal reasons unique and counts only affected facts", () => {
    const result = refusalReasons([
      fact({
        collection: "records",
        record: position(),
        action: "conflict",
        required_decision: "identity",
      }),
      fact({
        collection: "records",
        record: position(),
        action: "conflict",
        required_decision: "identity",
      }),
      { type: "absent_account", label: "A" },
      { type: "absent_account", label: "A" },
      { type: "absent_account", label: "B" },
    ]);
    expect(result.reasons).toEqual(["missingAccount", "changed"]);
    expect(result.missingAccounts).toEqual(["A", "B"]);
    expect(result.affected).toEqual({
      records: 2,
      coverage: 0,
      snapshots: 0,
      membership: 0,
    });
  });

  it("accepts duplicate-only facts and allows known non-fact rows", () => {
    const rows: PreviewRow[] = [
      ...validLedgerRows().filter(
        (row) => row.type !== "fact" || row.action === "duplicate",
      ),
    ];
    const review = reviewResult(page(), rows);
    expect(review.supported).toBe(true);
    expect(counts(rows)).toEqual({ records: 0, supporting: 0, saved: 1 });
  });
});

describe("AC-APP-011J-02 new entries and counts", () => {
  const account = accountEntity("1", "Example TFSA");
  const cash = instrumentEntity("2", null, "CAD");
  const btc = instrumentEntity("3", "BTC", null);
  const tickerOnly = instrumentEntity("4", null, "USD", "QQQ");
  const rows: PreviewRow[] = [
    account,
    cash,
    btc,
    tickerOnly,
    fact({
      collection: "records",
      local_id: "20",
      record: position({
        source_account_local_id: "1",
        asset_local_id: "2",
        name: "Cash position",
        quantity: "10.0000",
        market_value: { amount: "10.00", currency: "CAD" },
        as_of: { token: "2026-12-01T00:00:00Z" },
      }),
    }),
    fact({
      collection: "records",
      local_id: "21",
      record: position({
        source_account_local_id: "1",
        asset_local_id: "4",
        name: "Example holding",
        quantity: "3",
        market_value: null,
        as_of: { token: "2026-12-01T00:00:00Z" },
      }),
    }),
    fact({
      collection: "records",
      local_id: "22",
      record: activity({
        source_account_local_id: "1",
        kind: "BUY",
        status: "completed",
        event_time: { token: "2026-12-02T15:00:00Z" },
        legs: [
          {
            account_local_id: "1",
            asset_local_id: "2",
            quantity: "-500",
            role: "PAYMENT",
          },
          {
            account_local_id: "1",
            asset_local_id: "3",
            quantity: "0.01000000",
            role: "ACQUISITION",
          },
        ],
      }),
    }),
    fact({
      collection: "records",
      local_id: "23",
      record: activity({
        source_account_local_id: "1",
        kind: "FUNDING",
        status: "completed",
        event_time: { token: "2026-12-03T15:00:00Z" },
        legs: [],
        cash_flow: {
          cash_amount: { amount: "500.00", currency: "CAD" },
          direction: "in",
        },
      }),
    }),
    fact({
      collection: "records",
      local_id: "24",
      record: position(),
      action: "duplicate",
    }),
    fact({ collection: "coverage", local_id: "25" }),
  ];

  it("lists each new record with account, quantity, value and date", () => {
    const entries = newEntries(rows);
    expect(entries).toHaveLength(4);
    expect(entries[0]).toMatchObject({
      id: "20",
      account: "Example TFSA",
      what: "Cash position",
      direction: null,
      quantity: "10.0000",
      value: { amount: "10.00", currency: "CAD" },
      at: "2026-12-01T00:00:00Z",
      status: null,
    });
    expect(entries[1]).toMatchObject({
      id: "21",
      what: "Example holding",
      quantity: "3",
      value: null,
    });
    expect(entries[2]).toMatchObject({
      id: "22",
      what: "BUY",
      direction: null,
      quantity: "-500 CAD, 0.01000000 BTC",
      value: null,
      at: "2026-12-02T15:00:00Z",
      status: "completed",
    });
    expect(entries[3]).toMatchObject({
      id: "23",
      what: "FUNDING",
      direction: "in",
      quantity: "500.00 CAD",
      value: null,
      at: "2026-12-03T15:00:00Z",
      status: "completed",
    });
  });

  it("uses ticker and currency when a symbol is absent", () => {
    const entries = newEntries([
      account,
      tickerOnly,
      cash,
      fact({
        collection: "records",
        local_id: "30",
        record: activity({
          legs: [
            {
              account_local_id: "1",
              asset_local_id: "4",
              quantity: "1",
              role: "ACQUISITION",
            },
            {
              account_local_id: "1",
              asset_local_id: "2",
              quantity: "5",
              role: "PAYMENT",
            },
          ],
        }),
      }),
    ]);
    expect(entries[0].quantity).toBe("1 QQQ, 5 CAD");
  });

  it("counts new records, supporting entries and saved entries", () => {
    expect(counts(rows)).toEqual({ records: 4, supporting: 1, saved: 1 });
  });
});

describe("AC-APP-011J-01 destination", () => {
  it("chooses the page from the account roles", () => {
    expect(destination(["investment"])).toBe("/app/investments");
    expect(destination(["investment", "investment"])).toBe("/app/investments");
    expect(destination(["crypto"])).toBe("/app/crypto");
    expect(destination(["funding"])).toBe("/app/crypto");
    expect(destination(["crypto", "funding"])).toBe("/app/crypto");
    expect(destination([])).toBe("/app/total");
    expect(destination(["investment", "crypto"])).toBe("/app/total");
    expect(destination(["unknown"])).toBe("/app/total");
    expect(destination(["crypto", "unknown"])).toBe("/app/total");
  });
});

describe("AC-APP-011J-09 failure messages", () => {
  it("maps every table code and its next step", () => {
    expect(importFailure("import_invalid", "upload")).toEqual({
      message: "app011j.error.format",
      action: "file",
    });
    expect(importFailure("import_evidence_unsupported", "member")).toEqual({
      message: "app011j.error.format",
      action: "file",
    });
    expect(importFailure("invalid_input", "review")).toEqual({
      message: "app011j.error.format",
      action: "file",
    });
    expect(importFailure("import_limit", "create")).toEqual({
      message: "app011j.error.limitCreate",
      action: "history",
    });
    for (const at of ["upload", "member", "review", "confirm"] as const)
      expect(importFailure("import_limit", at)).toEqual({
        message: "app011j.error.limitFile",
        action: "file",
      });
    for (const code of ["import_busy", "rate_limited", "authentication_busy"])
      expect(importFailure(code, "upload")).toEqual({
        message: "app011j.error.busy",
        action: "wait",
      });
    for (const code of [
      "import_stale",
      "import_expired",
      "import_conflict",
      "import_mapping_required",
    ])
      expect(importFailure(code, "review")).toEqual({
        message: "app011j.error.stale",
        action: "restart",
      });
    for (const code of ["source_unavailable", "source_repreview_required"])
      expect(importFailure(code, "upload")).toEqual({
        message: "app011j.error.source",
        action: "sources",
      });
    for (const code of [
      "import_runner_unavailable",
      "instance_not_ready",
      "source_catalog_unavailable",
      "import_cleanup_pending",
    ])
      expect(importFailure(code, "upload")).toEqual({
        message: "app011j.error.unavailable",
        action: "wait",
      });
    expect(importFailure("import_operation_conflict", "confirm")).toEqual({
      message: "app011j.error.operation",
      action: "retry",
    });
    expect(importFailure("anything_else", "confirm")).toEqual({
      message: "app011j.error.general",
      action: "retry",
    });
  });
});

describe("AC-APP-011J-01 and AC-APP-011J-08 upload transport", () => {
  const csrf = "c".repeat(64);
  function response(status: number, body?: unknown) {
    return {
      ok: status >= 200 && status < 300,
      status,
      json: async () => body,
    };
  }

  it("sends one PUT with octet-stream and the CSRF token", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(response(200, { csrf_token: csrf }))
      .mockResolvedValueOnce(response(202, { id: "synthetic" }));
    vi.stubGlobal("fetch", fetch);
    vi.stubGlobal("window", { dispatchEvent: vi.fn() });
    const file = new Blob(["synthetic,file"]);
    await expect(upload("/import-sets/a/members/b/raw", file)).resolves.toEqual(
      { id: "synthetic" },
    );
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[0][0]).toBe("/api/v2/auth/csrf");
    const [url, init] = fetch.mock.calls[1];
    expect(url).toBe("/api/v2/import-sets/a/members/b/raw");
    expect(init).toMatchObject({
      method: "PUT",
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
      body: file,
      headers: {
        "Content-Type": "application/octet-stream",
        "X-CSRF-Token": csrf,
      },
    });
  });

  it("never resends after csrf_rejected and ends the session", async () => {
    const dispatch = vi.fn();
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(response(200, { csrf_token: csrf }))
      .mockResolvedValueOnce(
        response(403, { error: { code: "csrf_rejected" } }),
      );
    vi.stubGlobal("fetch", fetch);
    vi.stubGlobal("window", { dispatchEvent: dispatch });
    await expect(
      upload("/import-sets/a/members/b/raw", new Blob(["x"])),
    ).rejects.toMatchObject({ status: 403, code: "csrf_rejected" });
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(dispatch).toHaveBeenCalledWith(new Event(UNAUTHORIZED_EVENT));
    // The cached token was cleared; a later upload asks for a new one.
    const retryFetch = vi
      .fn()
      .mockResolvedValueOnce(response(200, { csrf_token: "d".repeat(64) }))
      .mockResolvedValueOnce(response(202, { id: "second" }));
    vi.stubGlobal("fetch", retryFetch);
    await upload("/import-sets/a/members/b/raw", new Blob(["x"]));
    expect(retryFetch.mock.calls[0][0]).toBe("/api/v2/auth/csrf");
  });
});

describe("APP-011J repair wording", () => {
  it("keeps stale and expired wording distinct and uses the Total menu name", () => {
    expect(catalogs["en-CA"]["app011j.uploadAgain.stale"]).toContain(
      "out of date",
    );
    expect(catalogs["en-CA"]["app011j.uploadAgain.stale"]).toContain(
      "saved data changed",
    );
    expect(catalogs["zh-TW"]["app011j.uploadAgain.stale"]).toContain("過時");
    expect(catalogs["zh-TW"]["app011j.uploadAgain.stale"]).not.toContain(
      "過期",
    );
    expect(catalogs["zh-TW"]["app011j.uploadAgain.expired"]).toContain(
      catalogs["zh-TW"]["app011j.state.EXPIRED"],
    );
    expect(catalogs["zh-TW"]["app011j.error.stale"]).toContain("過時");
    expect(catalogs["zh-TW"]["app011j.error.stale"]).toContain("失效");
    expect(catalogs["zh-CN"]["app011j.uploadAgain.stale"]).toContain("过时");
    expect(catalogs["zh-CN"]["app011j.uploadAgain.stale"]).not.toContain(
      "过期",
    );
    expect(catalogs["zh-CN"]["app011j.uploadAgain.expired"]).toContain(
      catalogs["zh-CN"]["app011j.state.EXPIRED"],
    );
    expect(catalogs["zh-CN"]["app011j.error.stale"]).toContain("过时");
    expect(catalogs["zh-CN"]["app011j.error.stale"]).toContain("过期");
    for (const locale of ["zh-TW", "zh-CN"] as const) {
      expect(catalogs[locale]["app011j.confirm.savedLink"]).toContain(
        catalogs[locale]["wlP0011a.total"],
      );
      expect(catalogs[locale]["app011j.match.changeNote"]).toContain(
        catalogs[locale]["app011j.history.title"],
      );
    }
    for (const key of Object.keys(catalogs["zh-CN"]).filter((item) =>
      item.startsWith("app011j."),
    ))
      expect(catalogs["zh-CN"][key], key).not.toContain("查看");
  });
});

describe("APP-011J locale keys", () => {
  it("defines the same app011j keys and placeholders in every locale", () => {
    const keys = Object.keys(catalogs["en-CA"])
      .filter((key) => key.startsWith("app011j."))
      .sort();
    expect(keys.length).toBeGreaterThan(0);
    const placeholders = (text: string) =>
      [...text.matchAll(/\{[a-z_]+\}/g)].map((match) => match[0]).sort();
    for (const locale of ["zh-TW", "zh-CN"] as const) {
      expect(
        Object.keys(catalogs[locale])
          .filter((key) => key.startsWith("app011j."))
          .sort(),
      ).toEqual(keys);
      for (const key of keys)
        expect(placeholders(catalogs[locale][key]), `${locale} ${key}`).toEqual(
          placeholders(catalogs["en-CA"][key]),
        );
    }
  });
});
