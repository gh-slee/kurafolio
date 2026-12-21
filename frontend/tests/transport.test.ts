import { afterEach, describe, expect, it, vi } from "vitest";
import { clearTransport, read, mutate, downloadFile } from "../src/lib/api";
import {
  clearTransport as clearV2Transport,
  mutate as mutateV2,
  UNAUTHORIZED_EVENT,
} from "../src/v2/api";
afterEach(() => {
  clearTransport();
  clearV2Transport();
  vi.unstubAllGlobals();
});
describe("in-flight context isolation", () => {
  it("rejects a response body that finishes after a portfolio switch", async () => {
    let finish!: (value: unknown) => void;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: () =>
          new Promise((resolve) => {
            finish = resolve;
          }),
      }),
    );
    const request = read("/synthetic");
    await vi.waitFor(() => expect(finish).toBeDefined());
    clearTransport();
    finish({ privateValue: "old portfolio" });
    await expect(request).rejects.toMatchObject({ name: "AbortError" });
  });
  it("does not let a late old 401 log out a newer context", async () => {
    const dispatch = vi.fn();
    vi.stubGlobal("window", { dispatchEvent: dispatch });
    let finish!: (value: unknown) => void;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        json: () =>
          new Promise((resolve) => {
            finish = resolve;
          }),
      }),
    );
    const request = read("/synthetic");
    await vi.waitFor(() => expect(finish).toBeDefined());
    clearTransport();
    finish({ error: { code: "authentication_required" } });
    await expect(request).rejects.toMatchObject({ name: "AbortError" });
    expect(dispatch).not.toHaveBeenCalled();
  });
  it("cannot submit after a switch while waiting for CSRF bootstrap", async () => {
    let finish!: (value: unknown) => void;
    const fetch = vi.fn().mockResolvedValue({
      ok: true,
      json: () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    });
    vi.stubGlobal("fetch", fetch);
    const request = mutate("/synthetic", { name: "old context" });
    await vi.waitFor(() => expect(finish).toBeDefined());
    clearTransport();
    finish({ csrf_token: "example-placeholder" });
    await expect(request).rejects.toMatchObject({ name: "AbortError" });
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("does not download a financial blob after its portfolio context changes", async () => {
    let finish!: (value: Blob) => void;
    const createElement = vi.fn();
    vi.stubGlobal("document", { createElement });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        blob: () =>
          new Promise((resolve) => {
            finish = resolve;
          }),
      }),
    );
    const request = downloadFile("/synthetic/export", "synthetic.csv");
    await vi.waitFor(() => expect(finish).toBeDefined());
    clearTransport();
    finish(new Blob(["old portfolio"]));
    await expect(request).rejects.toMatchObject({ name: "AbortError" });
    expect(createElement).not.toHaveBeenCalled();
  });
});

describe("AC-APP-011F-02 V2 password transport", () => {
  const csrf = "c".repeat(64);
  function jsonResponse(status: number, body?: unknown) {
    return {
      ok: status >= 200 && status < 300,
      status,
      json: async () => body,
    };
  }

  it("keeps the session and CSRF token when the current password is wrong", async () => {
    const dispatch = vi.fn();
    vi.stubGlobal("window", { dispatchEvent: dispatch });
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, { csrf_token: csrf }))
      .mockResolvedValueOnce(
        jsonResponse(401, { error: { code: "invalid_credentials" } }),
      )
      .mockResolvedValueOnce(jsonResponse(204));
    vi.stubGlobal("fetch", fetch);
    await expect(
      mutateV2("/auth/password", {
        current_password: "synthetic current",
        new_password: "synthetic new password",
      }),
    ).rejects.toMatchObject({ status: 401, code: "invalid_credentials" });
    expect(dispatch).not.toHaveBeenCalled();
    await mutateV2("/synthetic", {});
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(fetch.mock.calls[1][0]).toBe("/api/v2/auth/password");
    expect(fetch.mock.calls[2][0]).toBe("/api/v2/synthetic");
    expect(fetch.mock.calls[2][1].headers["X-CSRF-Token"]).toBe(csrf);
    expect(
      fetch.mock.calls.filter((call) => call[0] === "/api/v2/auth/csrf"),
    ).toHaveLength(1);
  });

  it("still ends the session when authentication_required answers 401", async () => {
    const dispatch = vi.fn();
    vi.stubGlobal("window", { dispatchEvent: dispatch });
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, { csrf_token: csrf }))
      .mockResolvedValueOnce(
        jsonResponse(401, { error: { code: "authentication_required" } }),
      );
    vi.stubGlobal("fetch", fetch);
    await expect(
      mutateV2("/auth/password", {
        current_password: "synthetic current",
        new_password: "synthetic new password",
      }),
    ).rejects.toMatchObject({ status: 401, code: "authentication_required" });
    expect(dispatch).toHaveBeenCalledTimes(1);
    expect(dispatch.mock.calls[0][0]).toMatchObject({
      type: UNAUTHORIZED_EVENT,
    });
  });
});
