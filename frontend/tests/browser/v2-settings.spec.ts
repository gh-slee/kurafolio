import AxeBuilder from "@axe-core/playwright";
import {
  expect,
  test,
  type Locator,
  type Page,
  type Route,
} from "@playwright/test";
import en from "../../src/locales/en-CA.json" with { type: "json" };
import tw from "../../src/locales/zh-TW.json" with { type: "json" };
import cn from "../../src/locales/zh-CN.json" with { type: "json" };

// A stateful synthetic fake of the V2 settings, identity and preferences API.
// Every value is invented; no real account, portfolio or server is represented.
// AC-APP-011F-06 chart data as a table is not applicable: neither page has a chart.
const CSRF = "c".repeat(64);
const EXAMPLE_PASSWORD = "synthetic browser password";
const NEW_PASSWORD = "synthetic new browser password";
const catalogs = { "en-CA": en, "zh-TW": tw, "zh-CN": cn };
type LocaleCode = keyof typeof catalogs;

type Role = "instance_admin" | "member";
type Account = { id: string; username: string; role: Role };
type Preferences = {
  locale: LocaleCode;
  time_zone: string;
  reporting_currency: string;
  revision: number;
};
type Failure = { status: number; code: string };

const admin: Account = {
  id: "00000000-0000-4000-8000-000000000001",
  username: "example-admin",
  role: "instance_admin",
};
const member: Account = {
  id: "00000000-0000-4000-8000-000000000002",
  username: "example-member",
  role: "member",
};

type Fake = {
  signedIn: Account | null;
  requests: string[];
  bodies: Record<string, unknown>[];
  puts: Record<string, unknown>[];
  preferences: Preferences;
  preferencesReadFailure?: Failure;
  beforePreferencesRead?: () => Promise<void>;
  beforePut?: (body: Record<string, unknown>) => Promise<void>;
  putFailures: Failure[];
  beforePassword?: () => Promise<void>;
  passwordFailures: Failure[];
  passwords: Record<string, string>;
};

function newFake(overrides: Partial<Fake> = {}): Fake {
  return {
    signedIn: null,
    requests: [],
    bodies: [],
    puts: [],
    preferences: {
      locale: "en-CA",
      time_zone: "UTC",
      reporting_currency: "CAD",
      revision: 0,
    },
    putFailures: [],
    passwordFailures: [],
    passwords: {
      "example-admin": EXAMPLE_PASSWORD,
      "example-member": EXAMPLE_PASSWORD,
    },
    ...overrides,
  };
}

function error(route: Route, status: number, code: string) {
  return route.fulfill({
    status,
    json: { error: { code, message: "synthetic", request_id: "0".repeat(32) } },
  });
}

async function mockV2(page: Page, fake: Fake) {
  await page.route("**/api/v2/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace("/api/v2", "");
    const method = request.method();
    fake.requests.push(`${method} ${path}${url.search}`);
    const mutating = method === "POST" || method === "PUT";
    if (mutating && request.headers()["x-csrf-token"] !== CSRF)
      return error(route, 403, "csrf_rejected");
    const body = (mutating ? request.postDataJSON() : null) as Record<
      string,
      unknown
    > | null;
    if (mutating && body) fake.bodies.push({ path, ...body });
    switch (`${method} ${path}`) {
      case "GET /auth/csrf":
        return route.fulfill({
          json: { authenticated: fake.signedIn !== null, csrf_token: CSRF },
        });
      case "GET /me":
        return fake.signedIn
          ? route.fulfill({
              json: {
                authenticated: true,
                user: fake.signedIn,
                portfolio: { id: "00000000-0000-4000-8000-0000000000ff" },
              },
            })
          : error(route, 401, "authentication_required");
      case "POST /auth/login": {
        const account = [admin, member].find(
          (item) => item.username === body?.username,
        );
        if (!account || body?.password !== fake.passwords[account.username])
          return error(route, 401, "invalid_credentials");
        fake.signedIn = account;
        return route.fulfill({
          json: { authenticated: true, csrf_token: CSRF },
        });
      }
      case "POST /auth/logout":
        fake.signedIn = null;
        return route.fulfill({ status: 204 });
      case "POST /auth/activity":
        return route.fulfill({ status: 204 });
      case "GET /sources":
      case "GET /source-connections":
        return route.fulfill({
          json: {
            items: [],
            next_after: null,
            catalog_revision: "1",
            state_revision: "1",
            realm: {
              incarnation: "00000000-0000-4000-8000-0000000000aa",
              restore_epoch: "0",
            },
          },
        });
      case "GET /import-sets":
        return route.fulfill({ json: { items: [], next_cursor: null } });
      case "GET /me/preferences": {
        if (!fake.signedIn) return error(route, 401, "authentication_required");
        if (fake.beforePreferencesRead) await fake.beforePreferencesRead();
        if (fake.preferencesReadFailure)
          return error(
            route,
            fake.preferencesReadFailure.status,
            fake.preferencesReadFailure.code,
          );
        return route.fulfill({ json: fake.preferences });
      }
      case "PUT /me/preferences": {
        if (!fake.signedIn) return error(route, 401, "authentication_required");
        if (!body) return error(route, 400, "invalid_input");
        fake.puts.push(body);
        if (fake.beforePut) await fake.beforePut(body);
        const nextFailure = fake.putFailures.shift();
        if (nextFailure)
          return error(route, nextFailure.status, nextFailure.code);
        if (body.expected_revision !== fake.preferences.revision)
          return error(route, 409, "revision_conflict");
        fake.preferences = {
          locale: body.locale as LocaleCode,
          time_zone: body.time_zone as string,
          reporting_currency: body.reporting_currency as string,
          revision: fake.preferences.revision + 1,
        };
        return route.fulfill({ json: fake.preferences });
      }
      case "POST /auth/password": {
        if (!fake.signedIn) return error(route, 401, "authentication_required");
        if (fake.beforePassword) await fake.beforePassword();
        const nextFailure = fake.passwordFailures.shift();
        if (nextFailure)
          return error(route, nextFailure.status, nextFailure.code);
        if (body?.current_password !== fake.passwords[fake.signedIn.username])
          return error(route, 401, "invalid_credentials");
        fake.passwords[fake.signedIn.username] = body.new_password as string;
        // The server ends every session and clears the cookie.
        fake.signedIn = null;
        return route.fulfill({ status: 204 });
      }
    }
    if (path.startsWith("/admin/")) {
      if (!fake.signedIn) return error(route, 401, "authentication_required");
      if (fake.signedIn.role !== "instance_admin")
        return error(route, 403, "admin_required");
      if (method === "GET" && path === "/admin/invitations")
        return route.fulfill({ json: { items: [], next_after: null } });
    }
    return error(route, 404, "not_found");
  });
}

function gate() {
  let resolve!: () => void;
  const promise = new Promise<void>((release) => {
    resolve = release;
  });
  return { promise, resolve };
}

function main(page: Page) {
  return page.getByRole("main");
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

async function signIn(page: Page, account: Account) {
  await page.getByLabel("Username").fill(account.username);
  await page.getByLabel("Password", { exact: true }).fill(EXAMPLE_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/app$/);
}

async function openPage(
  page: Page,
  fake: Fake,
  account: Account,
  path: "/app/profile" | "/app/settings",
) {
  await mockV2(page, fake);
  await page.goto("/login");
  await signIn(page, account);
  await page.goto(path);
  await expect(main(page).getByRole("heading", { level: 1 })).toHaveText(
    catalogs["en-CA"][
      path === "/app/profile" ? "wlP0011a.profile" : "wlP0011a.settings"
    ],
  );
}

test("AC-APP-011F-01: saved preferences load in a fresh browser profile", async ({
  page,
  browser,
}) => {
  const fake = newFake();
  await openPage(page, fake, member, "/app/profile");
  const region = main(page).getByRole("region", { name: "Account" });
  await expect(region).toContainText(member.username);
  await expect(region.locator("input")).toHaveCount(0);

  const zone = main(page).locator("#profile-time-zone");
  const currency = main(page).locator("#profile-currency");
  const preferencesForm = main(page).locator("form").first();
  await zone.selectOption("America/Toronto");
  await currency.selectOption("EUR");
  await main(page).locator("#profile-language").selectOption("zh-TW");
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
  await expect.poll(() => fake.puts.length).toBe(1);
  expect(fake.puts[0]).toMatchObject({
    locale: "zh-TW",
    time_zone: "UTC",
    reporting_currency: "CAD",
    expected_revision: 0,
  });
  // Unsaved edits stay in the form after the language-only save.
  await expect(zone).toHaveValue("America/Toronto");
  await expect(currency).toHaveValue("EUR");
  await preferencesForm.getByRole("button").click();
  await expect(main(page).locator(".v2-settings-status")).toHaveText(
    catalogs["zh-TW"]["wlP0011f.preferences.saved"],
  );
  await expect.poll(() => fake.puts.length).toBe(2);
  expect(fake.puts[1]).toMatchObject({
    locale: "zh-TW",
    time_zone: "America/Toronto",
    reporting_currency: "EUR",
    expected_revision: 1,
  });

  const origin = new URL(page.url()).origin;
  fake.signedIn = null;
  const secondContext = await browser.newContext();
  const secondPage = await secondContext.newPage();
  try {
    await mockV2(secondPage, fake);
    await secondPage.goto(`${origin}/login`);
    await secondPage.getByLabel("Username").fill(member.username);
    await secondPage
      .getByLabel("Password", { exact: true })
      .fill(EXAMPLE_PASSWORD);
    await secondPage.getByRole("button", { name: "Sign in" }).click();
    await expect(secondPage).toHaveURL(/\/app$/);
    await expect(secondPage.locator("html")).toHaveAttribute("lang", "zh-TW");
    await secondPage.goto(`${origin}/app/profile`);
    await expect(secondPage.locator("html")).toHaveAttribute("lang", "zh-TW");
    const secondMain = main(secondPage);
    await expect(secondMain.locator("#profile-language")).toHaveValue("zh-TW");
    await expect(secondMain.locator("#profile-time-zone")).toHaveValue(
      "America/Toronto",
    );
    await expect(secondMain.locator("#profile-currency")).toHaveValue("EUR");
  } finally {
    await secondContext.close();
  }
});

test("AC-APP-011F-01: a language change on Profile applies before the response and saves once", async ({
  page,
}) => {
  const hold = gate();
  const fake = newFake({ beforePut: () => hold.promise });
  try {
    await openPage(page, fake, member, "/app/profile");
    await main(page).locator("#profile-language").selectOption("zh-TW");
    await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
    await expect.poll(() => fake.puts.length).toBe(1);
  } finally {
    hold.resolve();
  }
  await expect(main(page).locator(".v2-settings-status")).toHaveText(
    catalogs["zh-TW"]["wlP0011f.preferences.languageSaved"],
  );
  expect(fake.puts).toHaveLength(1);
  expect(fake.puts[0]).toMatchObject({
    locale: "zh-TW",
    time_zone: "UTC",
    reporting_currency: "CAD",
    expected_revision: 0,
  });
});

test("AC-APP-011F-01: preference controls are disabled while a save is pending and the draft is not overwritten", async ({
  page,
}) => {
  const hold = gate();
  const fake = newFake({ signedIn: member, beforePut: () => hold.promise });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const language = main(page).locator("#profile-language");
  const zone = main(page).locator("#profile-time-zone");
  const currency = main(page).locator("#profile-currency");
  const save = main(page).locator("form").first().getByRole("button");
  await currency.selectOption("EUR");
  await expect(currency).toBeEnabled();
  await save.click();
  try {
    await expect.poll(() => fake.puts.length).toBe(1);
    await expect(language).toBeDisabled();
    await expect(zone).toBeDisabled();
    await expect(currency).toBeDisabled();
    await expect(save).toBeDisabled();
    expect(currency).toHaveValue("EUR");
  } finally {
    hold.resolve();
  }
  await expect(main(page).locator(".v2-settings-status")).toHaveText(
    catalogs["en-CA"]["wlP0011f.preferences.saved"],
  );
  await expect(language).toBeEnabled();
  await expect(zone).toBeEnabled();
  await expect(currency).toBeEnabled();
  await expect(save).toBeEnabled();
  await expect(currency).toHaveValue("EUR");
  expect(fake.puts).toHaveLength(1);
  expect(fake.puts[0]).toMatchObject({
    locale: "en-CA",
    time_zone: "UTC",
    reporting_currency: "EUR",
    expected_revision: 0,
  });
});

test("AC-APP-011F-05: unsaved time zone and currency edits survive a pending language save", async ({
  page,
}) => {
  const hold = gate();
  const fake = newFake({ signedIn: member, beforePut: () => hold.promise });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const zone = main(page).locator("#profile-time-zone");
  const currency = main(page).locator("#profile-currency");
  const language = main(page).locator("#profile-language");
  await zone.selectOption("America/Toronto");
  await currency.selectOption("EUR");
  await language.selectOption("zh-TW");
  try {
    await expect.poll(() => fake.puts.length).toBe(1);
    await expect(language).toBeDisabled();
    await expect(zone).toBeDisabled();
    await expect(currency).toBeDisabled();
    expect(fake.puts[0]).toMatchObject({
      locale: "zh-TW",
      time_zone: "UTC",
      reporting_currency: "CAD",
      expected_revision: 0,
    });
  } finally {
    hold.resolve();
  }
  await expect(main(page).locator(".v2-settings-status")).toHaveText(
    catalogs["zh-TW"]["wlP0011f.preferences.languageSaved"],
  );
  await expect(zone).toHaveValue("America/Toronto");
  await expect(currency).toHaveValue("EUR");
  expect(fake.puts).toHaveLength(1);
});

test("AC-APP-011F-06: a pending language save keeps focus on the control the user moved to", async ({
  page,
}) => {
  const hold = gate();
  const fake = newFake({
    signedIn: member,
    preferences: {
      locale: "zh-TW",
      time_zone: "UTC",
      reporting_currency: "CAD",
      revision: 0,
    },
    beforePut: () => hold.promise,
  });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const language = main(page).locator("#profile-language");
  const appearance = main(page).locator("#profile-theme");
  await language.focus();
  await page.keyboard.press("e");
  try {
    await expect.poll(() => fake.puts.length).toBe(1);
    await expect(language).toBeDisabled();
    await expect(page.locator("#profile-time-zone")).toBeDisabled();
    await expect(page.locator("#profile-currency")).toBeDisabled();
    // The user moves on to an enabled control while the save is pending.
    await appearance.focus();
    await expect(appearance).toBeFocused();
  } finally {
    hold.resolve();
  }
  await expect(main(page).locator(".v2-settings-status")).toHaveText(
    catalogs["en-CA"]["wlP0011f.preferences.languageSaved"],
  );
  await expect(appearance).toBeFocused();
  await expect(language).toBeEnabled();
  expect(fake.puts).toHaveLength(1);
});

test("AC-APP-011F-06: a save started from a focused select returns focus to that select", async ({
  page,
}) => {
  const hold = gate();
  const fake = newFake({ signedIn: member, beforePut: () => hold.promise });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const zone = main(page).locator("#profile-time-zone");
  const currency = main(page).locator("#profile-currency");
  await currency.selectOption("EUR");
  // A save submitted from the select's form while the select still has focus.
  await currency.focus();
  await currency.evaluate((select) => {
    (select as HTMLSelectElement).form?.requestSubmit();
  });
  try {
    await expect.poll(() => fake.puts.length).toBe(1);
    await expect(zone).toBeDisabled();
    await expect(currency).toBeDisabled();
  } finally {
    hold.resolve();
  }
  await expect(main(page).locator(".v2-settings-status")).toHaveText(
    catalogs["en-CA"]["wlP0011f.preferences.saved"],
  );
  await expect(currency).toBeFocused();
  expect(fake.puts).toHaveLength(1);
});

test("AC-APP-011F-06: keyboard language change restores focus after the pending save", async ({
  page,
}) => {
  const hold = gate();
  const fake = newFake({
    signedIn: member,
    preferences: {
      locale: "zh-TW",
      time_zone: "UTC",
      reporting_currency: "CAD",
      revision: 0,
    },
    beforePut: () => hold.promise,
  });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const language = main(page).locator("#profile-language");
  await expect(language).toBeEnabled();
  await expect(language).toHaveValue("zh-TW");
  await language.focus();
  await expect(language).toBeFocused();
  // "e" selects the English option by native select typeahead.
  await page.keyboard.press("e");
  await expect(language).toHaveValue("en-CA");
  try {
    await expect.poll(() => fake.puts.length).toBe(1);
    await expect(language).toBeDisabled();
    expect(fake.puts[0]).toMatchObject({
      locale: "en-CA",
      time_zone: "UTC",
      reporting_currency: "CAD",
      expected_revision: 0,
    });
  } finally {
    hold.resolve();
  }
  await expect(main(page).locator(".v2-settings-status")).toHaveText(
    catalogs["en-CA"]["wlP0011f.preferences.languageSaved"],
  );
  await expect(language).toBeFocused();
  await expect(language).toHaveValue("en-CA");
  expect(fake.puts).toHaveLength(1);
});

test("AC-APP-011F-06: keyboard Save restores focus after a successful save", async ({
  page,
}) => {
  const hold = gate();
  const fake = newFake({ signedIn: member, beforePut: () => hold.promise });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const save = main(page).locator("form").first().getByRole("button");
  await expect(save).toBeEnabled();
  await save.focus();
  await expect(save).toBeFocused();
  await page.keyboard.press("Enter");
  try {
    await expect.poll(() => fake.puts.length).toBe(1);
    await expect(save).toBeDisabled();
    expect(fake.puts[0]).toMatchObject({
      locale: "en-CA",
      time_zone: "UTC",
      reporting_currency: "CAD",
      expected_revision: 0,
    });
  } finally {
    hold.resolve();
  }
  await expect(main(page).locator(".v2-settings-status")).toHaveText(
    catalogs["en-CA"]["wlP0011f.preferences.saved"],
  );
  await expect(save).toBeFocused();
  expect(fake.puts).toHaveLength(1);
});

test("AC-APP-011F-06: keyboard Save failure keeps focus and Try again moves to the heading", async ({
  page,
}) => {
  const fake = newFake({
    signedIn: member,
    putFailures: [{ status: 500, code: "internal_error" }],
  });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const save = main(page).locator("form").first().getByRole("button");
  await save.focus();
  await page.keyboard.press("Enter");
  await expect(main(page).getByRole("alert")).toHaveText(
    catalogs["en-CA"]["wlP0011f.preferences.saveFailed"],
  );
  await expect(save).toBeFocused();
  const retry = main(page).getByRole("button", { name: "Try again" });
  await retry.focus();
  await page.keyboard.press("Enter");
  await expect(main(page).locator(".v2-settings-status")).toHaveText(
    catalogs["en-CA"]["wlP0011f.preferences.saved"],
  );
  await expect(page.locator("#profile-preferences-heading")).toBeFocused();
  expect(fake.puts).toHaveLength(2);
});

test("AC-APP-011F-06: keyboard Save conflict restores focus to Save", async ({
  page,
}) => {
  const fake = newFake({ signedIn: member });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const save = main(page).locator("form").first().getByRole("button");
  await expect(save).toBeEnabled();
  fake.preferences = {
    locale: "zh-CN",
    time_zone: "Asia/Tokyo",
    reporting_currency: "JPY",
    revision: 3,
  };
  await save.focus();
  await page.keyboard.press("Enter");
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-CN");
  await expect(main(page).getByRole("alert")).toHaveText(
    catalogs["zh-CN"]["wlP0011f.preferences.conflict"],
  );
  await expect(save).toBeFocused();
  expect(fake.puts).toHaveLength(1);
});

test("AC-APP-011F-06: keyboard Retry moves focus to the section heading on recovery", async ({
  page,
}) => {
  for (const [path, headingId] of [
    ["/app/profile", "profile-preferences-heading"],
    ["/app/settings", "settings-reporting-heading"],
  ] as const) {
    const fake = newFake({
      signedIn: member,
      preferencesReadFailure: { status: 500, code: "internal_error" },
    });
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await mockV2(page, fake);
    await page.goto(path);
    const retry = main(page).getByRole("button", { name: "Try again" });
    await expect(retry).toBeVisible();
    fake.preferencesReadFailure = undefined;
    await retry.focus();
    await page.keyboard.press("Enter");
    await expect(page.locator(`#${headingId}`)).toBeFocused();
    await expect(main(page).getByRole("alert")).toHaveCount(0);
  }
});

test("AC-APP-011F-01: a sidebar language choice made before the first read finishes is kept", async ({
  page,
}) => {
  const hold = gate();
  let readStarted = false;
  const fake = newFake({
    signedIn: member,
    beforePreferencesRead: () => {
      readStarted = true;
      return hold.promise;
    },
  });
  await mockV2(page, fake);
  const response = page.waitForResponse((result) =>
    result.url().endsWith("/api/v2/me/preferences"),
  );
  await page.goto("/app");
  await expect.poll(() => readStarted).toBe(true);
  const sidebar = page.getByRole("complementary");
  await sidebar.getByRole("combobox").selectOption("zh-TW");
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
  await expect(sidebar.getByRole("status")).toHaveText(
    catalogs["zh-TW"]["wlP0011f.language.localOnly"],
  );
  hold.resolve();
  await response;
  await page.waitForTimeout(100);
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
  await expect(sidebar.getByRole("combobox")).toHaveValue("zh-TW");
  expect(fake.puts).toHaveLength(0);
});

test("AC-APP-011F-02: differing new passwords block submit on the repeat field", async ({
  page,
}) => {
  const fake = newFake({ signedIn: member });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const current = main(page).getByLabel("Current password", { exact: true });
  const next = main(page).getByLabel("New password", { exact: true });
  const repeat = main(page).getByLabel("Repeat new password", { exact: true });
  await current.fill("x");
  await next.fill("a".repeat(15));
  await repeat.fill("b".repeat(15));
  await main(page).getByRole("button", { name: "Update password" }).click();
  await expect(repeat).toHaveAttribute("aria-invalid", "true");
  const described = await repeat.getAttribute("aria-describedby");
  expect(described).toContain("profile-repeat-password-error");
  await expect(page.locator("#profile-repeat-password-error")).toHaveText(
    catalogs["en-CA"]["wlP0011b.password.mismatch"],
  );
  await expect(repeat).toBeFocused();
  await expect(next).not.toHaveAttribute("aria-invalid");
  expect(fake.bodies.filter((item) => item.path === "/auth/password")).toEqual(
    [],
  );
});

test("AC-APP-011F-02: a 14-character new password is blocked on the new field", async ({
  page,
}) => {
  const fake = newFake({ signedIn: member });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const current = main(page).getByLabel("Current password", { exact: true });
  const next = main(page).getByLabel("New password", { exact: true });
  const repeat = main(page).getByLabel("Repeat new password", { exact: true });
  await current.fill("x");
  await next.fill("a".repeat(14));
  await repeat.fill("a".repeat(14));
  await main(page).getByRole("button", { name: "Update password" }).click();
  await expect(next).toHaveAttribute("aria-invalid", "true");
  const described = await next.getAttribute("aria-describedby");
  expect(described).toContain("profile-new-password-error");
  await expect(page.locator("#profile-new-password-error")).toHaveText(
    catalogs["en-CA"]["wlP0011b.password.short"],
  );
  await expect(next).toBeFocused();
  await expect(repeat).not.toHaveAttribute("aria-invalid");
  expect(fake.bodies.filter((item) => item.path === "/auth/password")).toEqual(
    [],
  );
});

test("AC-APP-011F-02: a wrong current password stays signed in on the Profile page", async ({
  page,
}) => {
  const fake = newFake({ signedIn: member });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const current = main(page).getByLabel("Current password", { exact: true });
  await current.fill("wrong synthetic current");
  await main(page)
    .getByLabel("New password", { exact: true })
    .fill(NEW_PASSWORD);
  await main(page)
    .getByLabel("Repeat new password", { exact: true })
    .fill(NEW_PASSWORD);
  await main(page).getByRole("button", { name: "Update password" }).click();
  await expect(page).toHaveURL(/\/app\/profile$/);
  await expect(page.getByText("Signed in as example-member")).toBeVisible();
  await expect(current).toHaveAttribute("aria-invalid", "true");
  expect(await current.getAttribute("aria-describedby")).toContain(
    "profile-current-password-error",
  );
  await expect(page.locator("#profile-current-password-error")).toHaveText(
    catalogs["en-CA"]["wlP0011f.password.current.wrong"],
  );
  await expect(current).toBeFocused();
  expect(fake.signedIn).toEqual(member);
});

test("AC-APP-011F-06: a wrong current password focuses the current field on every 401 after the fields re-enable", async ({
  page,
}) => {
  // A requestAnimationFrame callback can fire before React re-enables the
  // disabled password fields. Run rAF callbacks in a microtask so a competing
  // focus attempt would always happen before the fields are enabled.
  await page.addInitScript(() => {
    Object.defineProperty(window, "requestAnimationFrame", {
      value: (callback: FrameRequestCallback) => {
        queueMicrotask(() => callback(performance.now()));
        return 0;
      },
    });
  });
  const fake = newFake({ signedIn: member });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const current = main(page).getByLabel("Current password", { exact: true });
  await current.fill("wrong synthetic current");
  await main(page)
    .getByLabel("New password", { exact: true })
    .fill(NEW_PASSWORD);
  await main(page)
    .getByLabel("Repeat new password", { exact: true })
    .fill(NEW_PASSWORD);
  const submit = main(page).getByRole("button", { name: "Update password" });
  const attempts = () =>
    fake.bodies.filter((item) => item.path === "/auth/password").length;
  for (let attempt = 1; attempt <= 5; attempt++) {
    await submit.focus();
    await expect(submit).toBeFocused();
    await page.keyboard.press("Enter");
    await expect.poll(attempts).toBe(attempt);
    await expect(page.locator("#profile-current-password-error")).toHaveText(
      catalogs["en-CA"]["wlP0011f.password.current.wrong"],
    );
    await expect(submit).toBeEnabled();
    await expect(current).toBeFocused();
  }
});

test("AC-APP-011F-06: a 401 password answer keeps focus on a control the user moved to", async ({
  page,
}) => {
  const hold = gate();
  const fake = newFake({
    signedIn: member,
    beforePassword: () => hold.promise,
  });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  await main(page)
    .getByLabel("Current password", { exact: true })
    .fill("wrong synthetic current");
  await main(page)
    .getByLabel("New password", { exact: true })
    .fill(NEW_PASSWORD);
  await main(page)
    .getByLabel("Repeat new password", { exact: true })
    .fill(NEW_PASSWORD);
  const submit = main(page).getByRole("button", { name: "Update password" });
  const appearance = main(page).locator("#profile-theme");
  await submit.focus();
  await page.keyboard.press("Enter");
  await expect
    .poll(() => fake.requests.includes("POST /auth/password"))
    .toBe(true);
  await appearance.focus();
  await expect(appearance).toBeFocused();
  hold.resolve();
  await expect(page.locator("#profile-current-password-error")).toHaveText(
    catalogs["en-CA"]["wlP0011f.password.current.wrong"],
  );
  await expect(submit).toBeEnabled();
  await page.waitForTimeout(150);
  await expect(appearance).toBeFocused();
  await expect(
    main(page).getByLabel("Current password", { exact: true }),
  ).not.toBeFocused();
});

test("AC-APP-011F-06: a failed password submit keeps keyboard focus on the submit button", async ({
  page,
}) => {
  for (const failure of [
    { status: 500, code: "internal_error", message: "wlP0011b.failed" },
    { status: 429, code: "rate_limited", message: "wlP0011b.rateLimited" },
  ] as const) {
    const fake = newFake({
      signedIn: member,
      passwordFailures: [{ status: failure.status, code: failure.code }],
    });
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await mockV2(page, fake);
    await page.goto("/app/profile");
    await main(page)
      .getByLabel("Current password", { exact: true })
      .fill(EXAMPLE_PASSWORD);
    await main(page)
      .getByLabel("New password", { exact: true })
      .fill(NEW_PASSWORD);
    await main(page)
      .getByLabel("Repeat new password", { exact: true })
      .fill(NEW_PASSWORD);
    const submit = main(page).getByRole("button", {
      name: "Update password",
    });
    await submit.focus();
    await page.keyboard.press("Enter");
    await expect(main(page).getByRole("alert")).toHaveText(
      catalogs["en-CA"][failure.message],
    );
    await expect(submit).toBeEnabled();
    await expect(submit).toBeFocused();
    await expect(page).toHaveURL(/\/app\/profile$/);
    expect(fake.signedIn).toEqual(member);
  }
});

test("AC-APP-011F-03: a successful password change ends every session and explains it", async ({
  page,
}) => {
  const fake = newFake({ signedIn: member });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  await main(page)
    .getByLabel("Current password", { exact: true })
    .fill(EXAMPLE_PASSWORD);
  await main(page)
    .getByLabel("New password", { exact: true })
    .fill(NEW_PASSWORD);
  await main(page)
    .getByLabel("Repeat new password", { exact: true })
    .fill(NEW_PASSWORD);
  await main(page).getByRole("button", { name: "Update password" }).click();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByRole("status")).toHaveText(
    catalogs["en-CA"]["wlP0011f.notice.passwordChanged"],
  );
  expect(
    fake.bodies.filter((item) => item.path === "/auth/password"),
  ).toMatchObject([
    {
      path: "/auth/password",
      current_password: EXAMPLE_PASSWORD,
      new_password: NEW_PASSWORD,
    },
  ]);
  expect(fake.requests).not.toContain("POST /auth/logout");
  expect(fake.signedIn).toBeNull();
  await expect(page.getByLabel("Password", { exact: true })).toHaveValue("");
  // The Profile form clears its three fields before leaving the page; no
  // password value remains in browser storage or the address.
  const stored = await page.evaluate(() =>
    JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href]),
  );
  expect(stored).not.toContain(NEW_PASSWORD);
  expect(stored).not.toContain(EXAMPLE_PASSWORD);
});

test("AC-APP-011F-04: App Settings hides the server administration block from a member", async ({
  page,
}) => {
  const fake = newFake({ signedIn: member });
  await mockV2(page, fake);
  await page.goto("/app/settings");
  await expect(
    page.getByRole("region", { name: "Server administration" }),
  ).toHaveCount(0);
  const reporting = page.getByRole("region", { name: "Reporting defaults" });
  await expect(reporting).toContainText("CAD");
  await expect(reporting).toContainText("UTC");
  await expect(
    reporting.getByRole("link", { name: "Edit in Profile" }),
  ).toHaveAttribute("href", "/app/profile");
  const data = page.getByRole("region", { name: "Your data" });
  await expect(
    data.getByRole("link", { name: "Parser Plugin Store" }),
  ).toHaveAttribute("href", "/app/sources");
  await expect(data.getByRole("link", { name: "Import Data" })).toHaveAttribute(
    "href",
    "/app/import",
  );
  await expect(data).toContainText(
    "Upload statements and follow their import.",
  );
});

test("AC-APP-011F-04: the instance admin sees a link-only server administration block", async ({
  page,
}) => {
  const fake = newFake({ signedIn: admin });
  await mockV2(page, fake);
  await page.goto("/app/settings");
  const region = page.getByRole("region", { name: "Server administration" });
  await expect(region).toBeVisible();
  await expect(region).toContainText(
    "These tasks run on the server, not in the browser.",
  );
  const links = region.getByRole("link");
  await expect(links).toHaveCount(3);
  const base = "https://github.com/gh-slee/kurafolio/blob/main/docs/";
  for (const [index, href] of [
    `${base}web-v2-identity.md#operator-setup`,
    `${base}web-v2-identity.md#backups-restore-and-rollback`,
    `${base}web-v2-imports.md#explicit-0004-installation`,
  ].entries()) {
    await expect(links.nth(index)).toHaveAttribute("href", href);
    await expect(links.nth(index)).toHaveAttribute("target", "_blank");
    await expect(links.nth(index)).toHaveAttribute("rel", "noreferrer");
  }
  await expect(
    region.locator("button, input, select, textarea, form"),
  ).toHaveCount(0);
});

test("AC-APP-011F-05: a failed save keeps entered values and Try again sends the same body", async ({
  page,
}) => {
  const fake = newFake({
    signedIn: member,
    putFailures: [{ status: 500, code: "internal_error" }],
  });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const zone = main(page).locator("#profile-time-zone");
  const currency = main(page).locator("#profile-currency");
  await zone.selectOption("America/Toronto");
  await currency.selectOption("EUR");
  await main(page).getByRole("button", { name: "Save preferences" }).click();
  await expect(main(page).getByRole("alert")).toHaveText(
    catalogs["en-CA"]["wlP0011f.preferences.saveFailed"],
  );
  await expect(zone).toHaveValue("America/Toronto");
  await expect(currency).toHaveValue("EUR");
  await main(page).getByRole("button", { name: "Try again" }).click();
  await expect(main(page).locator(".v2-settings-status")).toHaveText(
    catalogs["en-CA"]["wlP0011f.preferences.saved"],
  );
  await expect(main(page).getByRole("alert")).toHaveCount(0);
  expect(fake.puts).toHaveLength(2);
  expect(fake.puts[1]).toEqual(fake.puts[0]);
  expect(fake.puts[0]).toMatchObject({
    locale: "en-CA",
    time_zone: "America/Toronto",
    reporting_currency: "EUR",
    expected_revision: 0,
  });
});

test("AC-APP-011F-05: editing the time zone or currency after a failed save withdraws Try again and Save sends the edit", async ({
  page,
}) => {
  for (const [editedField, editedValue, otherField, otherValue] of [
    ["time zone", "Asia/Tokyo", "currency", "EUR"],
    ["currency", "JPY", "time zone", "America/Toronto"],
  ] as const) {
    const fake = newFake({
      signedIn: member,
      putFailures: [{ status: 500, code: "internal_error" }],
    });
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await mockV2(page, fake);
    await page.goto("/app/profile");
    const zone = main(page).locator("#profile-time-zone");
    const currency = main(page).locator("#profile-currency");
    await zone.selectOption("America/Toronto");
    await currency.selectOption("EUR");
    await main(page).getByRole("button", { name: "Save preferences" }).click();
    const alert = main(page).getByRole("alert");
    await expect(alert).toHaveText(
      catalogs["en-CA"]["wlP0011f.preferences.saveFailed"],
    );
    const retry = main(page).getByRole("button", { name: "Try again" });
    await expect(retry).toBeVisible();
    expect(fake.puts).toHaveLength(1);

    const edited = editedField === "time zone" ? zone : currency;
    const other = editedField === "time zone" ? currency : zone;
    await edited.selectOption(editedValue);
    await expect(retry).toHaveCount(0);
    await expect(alert).toHaveText(
      catalogs["en-CA"]["wlP0011f.preferences.saveFailed"],
    );
    expect(fake.puts).toHaveLength(1);
    await expect(edited).toHaveValue(editedValue);
    await expect(other).toHaveValue(otherValue);

    await main(page).getByRole("button", { name: "Save preferences" }).click();
    await expect.poll(() => fake.puts.length).toBe(2);
    expect(fake.puts[1]).toMatchObject({
      locale: "en-CA",
      time_zone: editedField === "time zone" ? editedValue : otherValue,
      reporting_currency: editedField === "currency" ? editedValue : otherValue,
      expected_revision: 0,
    });
    await expect(main(page).locator(".v2-settings-status")).toHaveText(
      catalogs["en-CA"]["wlP0011f.preferences.saved"],
    );
    await expect(alert).toHaveCount(0);
    await expect(edited).toHaveValue(editedValue);
    await expect(other).toHaveValue(otherValue);
  }
});

test("AC-APP-011F-05: editing the time zone after a failed language save withdraws Try again and Save sends the language", async ({
  page,
}) => {
  const fake = newFake({
    signedIn: member,
    putFailures: [{ status: 500, code: "internal_error" }],
  });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const zone = main(page).locator("#profile-time-zone");
  await main(page).locator("#profile-language").selectOption("zh-TW");
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
  const alert = main(page).getByRole("alert");
  await expect(alert).toHaveText(
    catalogs["zh-TW"]["wlP0011f.preferences.saveFailed"],
  );
  const retry = main(page).getByRole("button", { name: "重試" });
  await expect(retry).toBeVisible();
  expect(fake.puts).toHaveLength(1);

  await zone.selectOption("America/Toronto");
  await expect(retry).toHaveCount(0);
  await expect(alert).toHaveText(
    catalogs["zh-TW"]["wlP0011f.preferences.saveFailed"],
  );
  expect(fake.puts).toHaveLength(1);
  // Choosing the old value again does not bring Try again back.
  await zone.selectOption("UTC");
  await expect(retry).toHaveCount(0);
  await expect(alert).toBeVisible();
  await zone.selectOption("America/Toronto");
  expect(fake.puts).toHaveLength(1);

  await main(page)
    .getByRole("button", {
      name: catalogs["zh-TW"]["wlP0011f.preferences.save"],
    })
    .click();
  await expect.poll(() => fake.puts.length).toBe(2);
  expect(fake.puts[1]).toMatchObject({
    locale: "zh-TW",
    time_zone: "America/Toronto",
    reporting_currency: "CAD",
    expected_revision: 0,
  });
  await expect(main(page).locator(".v2-settings-status")).toHaveText(
    catalogs["zh-TW"]["wlP0011f.preferences.saved"],
  );
  await expect(alert).toHaveCount(0);
  await expect(zone).toHaveValue("America/Toronto");
});

test("a stale revision shows the latest values and does not resend", async ({
  page,
}) => {
  const fake = newFake({ signedIn: member });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  await expect(
    main(page).getByRole("button", { name: "Save preferences" }),
  ).toBeVisible();
  fake.preferences = {
    locale: "zh-CN",
    time_zone: "Asia/Tokyo",
    reporting_currency: "JPY",
    revision: 3,
  };
  await main(page).getByRole("button", { name: "Save preferences" }).click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-CN");
  await expect(main(page).getByRole("alert")).toHaveText(
    catalogs["zh-CN"]["wlP0011f.preferences.conflict"],
  );
  await expect(main(page).locator("#profile-language")).toHaveValue("zh-CN");
  await expect(main(page).locator("#profile-time-zone")).toHaveValue(
    "Asia/Tokyo",
  );
  await expect(main(page).locator("#profile-currency")).toHaveValue("JPY");
  expect(fake.puts).toHaveLength(1);
});

function containsExactZeroText(locator: Locator) {
  return locator.evaluate((root) =>
    [...root.querySelectorAll("*")].some(
      (node) => node.children.length === 0 && node.textContent?.trim() === "0",
    ),
  );
}

test("loading keeps page structure and shows no zero on either page", async ({
  page,
}) => {
  for (const [path, h1, sections] of [
    [
      "/app/profile",
      "Profile",
      ["Account", "Preferences", "Appearance", "Change password"],
    ],
    ["/app/settings", "App Settings", ["Reporting defaults", "Your data"]],
  ] as const) {
    const hold = gate();
    const fake = newFake({
      signedIn: member,
      beforePreferencesRead: () => hold.promise,
    });
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await mockV2(page, fake);
    try {
      await page.goto(path);
      const content = main(page);
      await expect(content.getByRole("heading", { level: 1 })).toHaveText(h1);
      for (const name of sections) {
        await expect(
          content.getByRole("heading", { level: 2, name, exact: true }),
        ).toBeVisible();
      }
      await expect(content.getByRole("status")).toContainText(
        catalogs["en-CA"]["wlP0011f.preferences.loading"],
      );
      expect(await containsExactZeroText(content)).toBe(false);
    } finally {
      hold.resolve();
    }
    await expect.poll(() => main(page).getByRole("status").count()).toBe(0);
  }
});

test("AC-APP-011F-05: unavailable preferences keep the password form usable and Retry recovers", async ({
  page,
}) => {
  const fake = newFake({
    signedIn: member,
    preferencesReadFailure: { status: 404, code: "not_found" },
  });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  const preferences = page.getByRole("region", { name: "Preferences" });
  await expect(preferences.getByRole("alert")).toHaveText(
    catalogs["en-CA"]["wlP0011f.preferences.unavailable"],
  );
  await expect(
    preferences.getByRole("button", { name: "Try again" }),
  ).toBeVisible();
  const current = main(page).getByLabel("Current password", { exact: true });
  await current.fill("wrong synthetic current");
  await main(page)
    .getByLabel("New password", { exact: true })
    .fill(NEW_PASSWORD);
  await main(page)
    .getByLabel("Repeat new password", { exact: true })
    .fill(NEW_PASSWORD);
  await main(page).getByRole("button", { name: "Update password" }).click();
  await expect(page.locator("#profile-current-password-error")).toHaveText(
    catalogs["en-CA"]["wlP0011f.password.current.wrong"],
  );
  expect(fake.bodies.some((item) => item.path === "/auth/password")).toBe(true);

  fake.preferencesReadFailure = undefined;
  await preferences.getByRole("button", { name: "Try again" }).click();
  await expect(main(page).locator("#profile-language")).toBeEnabled();
  await expect(main(page).locator("#profile-language")).toHaveValue("en-CA");
  await expect(main(page).locator("#profile-time-zone")).toHaveValue("UTC");
  await expect(main(page).locator("#profile-currency")).toHaveValue("CAD");
});

test("AC-APP-011F-06: both pages and roles work in every locale, theme and viewport", async ({
  page,
}) => {
  test.setTimeout(240000);
  const fake = newFake();
  await mockV2(page, fake);
  for (const [path, headingKey, account] of [
    ["/app/profile", "wlP0011a.profile", member],
    ["/app/settings", "wlP0011a.settings", member],
    ["/app/profile", "wlP0011a.profile", admin],
    ["/app/settings", "wlP0011a.settings", admin],
  ] as const) {
    fake.signedIn = account;
    for (const locale of ["en-CA", "zh-TW", "zh-CN"] as const) {
      fake.preferences = {
        locale,
        time_zone: "UTC",
        reporting_currency: "CAD",
        revision: 0,
      };
      for (const colorScheme of ["light", "dark"] as const) {
        for (const width of [375, 1024] as const) {
          await page.setViewportSize({
            width,
            height: width === 375 ? 812 : 900,
          });
          await page.emulateMedia({ colorScheme });
          await page.goto(path);
          await expect(page.locator("html")).toHaveAttribute("lang", locale);
          await expect(page.locator("html")).toHaveAttribute(
            "data-theme",
            colorScheme,
          );
          const content = main(page);
          await expect(content.getByRole("heading", { level: 1 })).toHaveText(
            catalogs[locale][headingKey],
          );
          if (account === admin && path === "/app/settings") {
            await expect(
              content.locator(".v2-settings-operator"),
            ).toBeVisible();
          }
          if (account === admin && path === "/app/profile") {
            await expect(
              content.getByRole("heading", {
                level: 2,
                name: catalogs[locale]["wlP0011b.invite.title"],
              }),
            ).toBeVisible();
          }
          await expect.poll(() => content.getByRole("status").count()).toBe(0);
          await expectAccessible(page);
        }
      }
    }
  }
});

test("AC-APP-011F-06: error states remain accessible on both pages", async ({
  page,
}) => {
  const fake = newFake({
    signedIn: member,
    preferencesReadFailure: { status: 500, code: "internal_error" },
  });
  await mockV2(page, fake);
  for (const [path, heading] of [
    ["/app/profile", "Profile"],
    ["/app/settings", "App Settings"],
  ] as const) {
    await page.goto(path);
    const content = main(page);
    await expect(content.getByRole("heading", { level: 1 })).toHaveText(
      heading,
    );
    await expect(content.getByRole("alert")).toHaveText(
      catalogs["en-CA"]["wlP0011f.preferences.loadFailed"],
    );
    await expect(
      content.getByRole("button", { name: "Try again" }),
    ).toBeVisible();
    await expectAccessible(page);
  }
});

test("AC-APP-011F-06: both pages and roles are keyboard reachable at 1024 and 375 px", async ({
  page,
}) => {
  test.setTimeout(120000);
  await page.emulateMedia({ colorScheme: "light" });
  const fake = newFake();
  await mockV2(page, fake);
  const memberProfile = () => [
    main(page).locator("#profile-language"),
    main(page).locator("#profile-time-zone"),
    main(page).locator("#profile-currency"),
    main(page).locator("form").first().getByRole("button"),
    main(page).locator("#profile-theme"),
    main(page).locator("#profile-current-password"),
    main(page).locator("#profile-new-password"),
    main(page).locator("#profile-repeat-password"),
    main(page).getByRole("button", { name: "Update password" }),
  ];
  const memberSettings = () => [
    main(page).getByRole("link", { name: "Edit in Profile" }),
    main(page).getByRole("link", { name: "Parser Plugin Store" }),
    main(page).getByRole("link", { name: "Import Data" }),
  ];
  for (const width of [1024, 375] as const) {
    await page.setViewportSize({
      width,
      height: width === 375 ? 812 : 900,
    });
    for (const [path, account, controls] of [
      ["/app/profile", member, memberProfile],
      [
        "/app/profile",
        admin,
        () => [
          ...memberProfile(),
          main(page).getByRole("button", { name: "Create invitation" }),
        ],
      ],
      ["/app/settings", member, memberSettings],
      [
        "/app/settings",
        admin,
        () => [
          ...memberSettings(),
          main(page).getByRole("link", {
            name: /Installation and operator setup/,
          }),
          main(page).getByRole("link", {
            name: /Backup, restore and rollback/,
          }),
          main(page).getByRole("link", {
            name: /Data service upgrades and backups/,
          }),
        ],
      ],
    ] as const) {
      fake.signedIn = account;
      await page.goto(path);
      const content = main(page);
      await expect.poll(() => content.getByRole("status").count()).toBe(0);
      const list = controls();
      await expect(
        content.locator("select, input, button, a[href], textarea"),
      ).toHaveCount(list.length);
      const heading = content.getByRole("heading", { level: 1 });
      await heading.focus();
      for (const control of list) {
        await page.keyboard.press("Tab");
        await expect(control).toBeFocused();
        const visible = await control.evaluate((item) => {
          const style = getComputedStyle(item);
          return (
            style.outlineStyle !== "none" ||
            (style.boxShadow !== "" && style.boxShadow !== "none")
          );
        });
        expect(visible).toBe(true);
      }
    }
  }
});

test("appearance applies at once in this browser without a request", async ({
  page,
}) => {
  const fake = newFake({ signedIn: member });
  await mockV2(page, fake);
  await page.goto("/app/profile");
  await main(page).locator("#profile-theme").selectOption("dark");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  expect(
    await page.evaluate(() => localStorage.getItem("kurafolio-theme")),
  ).toBe("dark");
  expect(fake.puts).toHaveLength(0);
  expect(fake.bodies).toEqual([]);
  expect(fake.requests.filter((item) => !item.startsWith("GET "))).toEqual([]);
});

test("the signed-in sidebar language save falls back to this browser only on failure", async ({
  page,
}) => {
  const fake = newFake({
    signedIn: member,
    putFailures: [{ status: 500, code: "internal_error" }],
  });
  await mockV2(page, fake);
  await page.goto("/app");
  const sidebar = page.getByRole("complementary");
  await expect(
    sidebar.getByRole("combobox", { name: "Interface language" }),
  ).toBeVisible();
  await sidebar.getByRole("combobox").selectOption("zh-TW");
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
  await expect(sidebar.getByRole("status")).toHaveText(
    catalogs["zh-TW"]["wlP0011f.language.localOnly"],
  );
  expect(fake.puts).toEqual([
    {
      locale: "zh-TW",
      time_zone: "UTC",
      reporting_currency: "CAD",
      expected_revision: 0,
    },
  ]);
  await sidebar.getByRole("combobox").selectOption("en-CA");
  await expect(page.locator("html")).toHaveAttribute("lang", "en-CA");
  await expect(sidebar.getByRole("status")).toHaveCount(0);
});

test("AC-APP-011F-01: a signed-in local-only language survives reload when preferences answer 404", async ({
  page,
}) => {
  const fake = newFake({
    signedIn: member,
    preferencesReadFailure: { status: 404, code: "not_found" },
  });
  await mockV2(page, fake);
  await page.goto("/app");
  const sidebar = page.getByRole("complementary");
  await sidebar.getByRole("combobox").selectOption("zh-TW");
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    catalogs["zh-TW"]["wlP0011a.home"],
  );
  await expect(sidebar.getByRole("status")).toHaveText(
    catalogs["zh-TW"]["wlP0011f.language.localOnly"],
  );
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    catalogs["zh-TW"]["wlP0011a.home"],
  );
  await expect(sidebar.getByRole("combobox")).toHaveValue("zh-TW");
});
