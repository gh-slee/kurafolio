// Same-origin transport for the V2 identity API. The CSRF token is kept only
// in memory. Clearing the transport aborts every request that is still in
// flight, so a response from an earlier session can never be rendered.

export type Role = "instance_admin" | "member";
export type Me = {
  authenticated: true;
  user: { id: string; username: string; role: Role };
  portfolio: { id: string };
};
export type InvitationStatus = "usable" | "expired" | "revoked" | "consumed";
export type InvitationState = "issued" | "expired" | "revoked" | "consumed";
export type Invitation = {
  id: string;
  issue_request_id: string | null;
  created_at: string;
  expires_at: string;
  status: InvitationState;
  revocation_reason: "manual" | "restore" | null;
};
export type Invitations = { items: Invitation[]; next_after: string | null };
export type InvitationIssued = {
  id: string;
  issue_request_id: string;
  invite_token: string;
  expires_at: string;
};

export const UNAUTHORIZED_EVENT = "kurafolio-v2:unauthorized";

export class V2Error extends Error {
  constructor(
    public status: number,
    public code: string,
  ) {
    super(code);
  }
}

// These requests run without a signed-in session, so a 401 from them is an
// answer to the form, not a sign that a session ended.
const anonymous = new Set([
  "/auth/csrf",
  "/auth/login",
  "/auth/setup",
  "/auth/register",
  "/auth/invitation-status",
]);
// The server clears the session cookie after these succeed, which also
// invalidates the CSRF token bound to it.
const cookieResets = new Set([
  "/auth/setup",
  "/auth/register",
  "/auth/logout",
  "/auth/password",
]);
// A wrong current password is a form answer, not a lost session: the server
// answers 401 without ending the session (auth.py:195-196). Keep the token.
const sessionKept401 = "/auth/password:invalid_credentials";

let csrf: string | null = null;
let generation = 0;
const controllers = new Set<AbortController>();

export function clearTransport() {
  generation++;
  csrf = null;
  for (const controller of controllers) controller.abort();
  controllers.clear();
}

function changed(started: number) {
  if (started !== generation)
    throw new DOMException("Request context changed", "AbortError");
}

async function transport<T>(
  path: string,
  init: RequestInit = {},
  signal?: AbortSignal,
): Promise<T> {
  const controller = new AbortController();
  controllers.add(controller);
  const abort = () => controller.abort();
  signal?.addEventListener("abort", abort, { once: true });
  if (signal?.aborted) controller.abort();
  const started = generation;
  try {
    const response = await fetch("/api/v2" + path, {
      ...init,
      headers: { Accept: "application/json", ...init.headers },
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
      signal: controller.signal,
    });
    changed(started);
    if (!response.ok) {
      const value = await response.json().catch(() => null);
      changed(started);
      const code =
        typeof value?.error?.code === "string"
          ? value.error.code
          : "request_failed";
      if (response.status === 401) {
        const pathname = path.split("?")[0];
        if (anonymous.has(pathname)) csrf = null;
        else if (`${pathname}:${code}` !== sessionKept401) {
          clearTransport();
          window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
        }
      }
      throw new V2Error(response.status, code);
    }
    const value = response.status === 204 ? undefined : await response.json();
    changed(started);
    return value as T;
  } finally {
    controllers.delete(controller);
    signal?.removeEventListener("abort", abort);
  }
}

export function read<T>(path: string, signal?: AbortSignal): Promise<T> {
  return transport<T>(path, {}, signal);
}

async function csrfToken() {
  if (csrf) return csrf;
  const started = generation;
  const value = await transport<{ csrf_token: string }>("/auth/csrf");
  changed(started);
  csrf = value.csrf_token;
  return csrf;
}

function endSignedInSession() {
  clearTransport();
  window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
}

export async function mutate<T>(
  path: string,
  body: unknown = {},
  method: "POST" | "PUT" = "POST",
): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    const started = generation;
    const token = await csrfToken();
    changed(started);
    try {
      const value = await transport<T>(path, {
        method,
        headers: { "Content-Type": "application/json", "X-CSRF-Token": token },
        body: JSON.stringify(body),
      });
      const replacement = (value as { csrf_token?: unknown } | undefined)
        ?.csrf_token;
      if (typeof replacement === "string") csrf = replacement;
      else if (cookieResets.has(path)) csrf = null;
      return value;
    } catch (error) {
      if (!(error instanceof V2Error)) throw error;
      if (anonymous.has(path)) {
        // An anonymous session lasts ten minutes. When it has lapsed, or the
        // token no longer matches, the server refuses before running the
        // handler, so one retry with a fresh session is safe.
        if (
          attempt === 0 &&
          [
            "csrf_rejected",
            "authentication_required",
            "session_changed",
          ].includes(error.code)
        ) {
          csrf = null;
          continue;
        }
      } else if (error.code === "csrf_rejected") {
        // A signed-in token stops matching when another tab signs out or
        // signs in as someone else. Never resend as that other user: end
        // this session instead.
        endSignedInSession();
      }
      throw error;
    }
  }
}

export async function upload<T>(path: string, file: Blob): Promise<T> {
  const token = await csrfToken();
  try {
    return await transport<T>(path, {
      method: "PUT",
      headers: {
        "Content-Type": "application/octet-stream",
        "X-CSRF-Token": token,
      },
      body: file,
    });
  } catch (error) {
    if (error instanceof V2Error && error.code === "csrf_rejected")
      endSignedInSession();
    throw error;
  }
}
