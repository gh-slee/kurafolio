import { describe, expect, it, vi } from "vitest";
import { catalogs } from "../src/lib/i18n";
import { V2Error } from "../src/v2/api";
import {
  changePasswordProblems,
  currentPasswordProblem,
} from "../src/v2/identity";
import {
  DISPLAY_CURRENCIES,
  timeZoneOptions,
  writePreferences,
  type Preferences,
} from "../src/v2/preferences";

const preferences: Preferences = {
  locale: "en-CA",
  time_zone: "UTC",
  reporting_currency: "CAD",
  revision: 0,
};

describe("AC-APP-011F-01 preference options", () => {
  it("lists the twelve display currencies in the server's order", () => {
    expect(DISPLAY_CURRENCIES).toEqual([
      "CAD",
      "USD",
      "TWD",
      "EUR",
      "GBP",
      "JPY",
      "AUD",
      "CHF",
      "HKD",
      "SGD",
      "CNY",
      "KRW",
    ]);
  });

  it("puts UTC first and includes a saved zone without duplicates", () => {
    const zones = timeZoneOptions("Etc/GMT+5");
    expect(zones[0]).toBe("UTC");
    expect(zones).toContain("Etc/GMT+5");
    expect(new Set(zones).size).toBe(zones.length);
    expect(zones).toEqual(["UTC", ...zones.slice(1).sort()]);
  });
});

describe("AC-APP-011F-02 password validation", () => {
  it("reports a mismatch only when the new password is valid", () => {
    expect(changePasswordProblems("x", "a".repeat(15), "b".repeat(15))).toEqual(
      { repeat: "mismatch" },
    );
    expect(changePasswordProblems("x", "a".repeat(14), "a".repeat(14))).toEqual(
      { next: "short" },
    );
    expect(changePasswordProblems("", "a".repeat(15), "a".repeat(15))).toEqual({
      current: "required",
    });
  });

  it("matches the server's current-password rules", () => {
    expect(currentPasswordProblem("a".repeat(257))).toBe("long");
    expect(currentPasswordProblem("a\0")).toBe("invalid");
    expect(currentPasswordProblem("a".repeat(256))).toBeNull();
  });
});

describe("AC-APP-011F-05 preference save outcomes", () => {
  it("rethrows a failed save without reading again", async () => {
    const read = vi.fn();
    const put = vi.fn().mockRejectedValue(new V2Error(500, "internal_error"));
    await expect(
      writePreferences(
        preferences,
        {
          locale: "zh-TW",
          time_zone: "America/Toronto",
          reporting_currency: "EUR",
        },
        { read, put },
      ),
    ).rejects.toMatchObject({ status: 500, code: "internal_error" });
    expect(read).not.toHaveBeenCalled();
    expect(put).toHaveBeenCalledTimes(1);
  });

  it("returns the latest values on a stale revision without resending", async () => {
    const latest = {
      locale: "zh-CN" as const,
      time_zone: "Asia/Tokyo",
      reporting_currency: "JPY",
      revision: 3,
    };
    const read = vi.fn().mockResolvedValue(latest);
    const put = vi
      .fn()
      .mockRejectedValue(new V2Error(409, "revision_conflict"));
    await expect(
      writePreferences(
        preferences,
        {
          locale: "zh-TW",
          time_zone: "America/Toronto",
          reporting_currency: "EUR",
        },
        { read, put },
      ),
    ).resolves.toEqual({ kind: "conflict", latest });
    expect(put).toHaveBeenCalledTimes(1);
    expect(put).toHaveBeenCalledWith({
      locale: "zh-TW",
      time_zone: "America/Toronto",
      reporting_currency: "EUR",
      expected_revision: 0,
    });
    expect(read).toHaveBeenCalledTimes(1);
  });
});

describe("APP-011F catalogs", () => {
  it("defines the same wlP0011f keys in every locale", () => {
    const keys = (locale: keyof typeof catalogs) =>
      Object.keys(catalogs[locale]).filter((key) =>
        key.startsWith("wlP0011f."),
      );
    expect(keys("zh-TW")).toEqual(keys("en-CA"));
    expect(keys("zh-CN")).toEqual(keys("en-CA"));
    for (const key of keys("en-CA")) {
      for (const catalog of Object.values(catalogs))
        expect(catalog[key]).toBeTruthy();
    }
  });
});
