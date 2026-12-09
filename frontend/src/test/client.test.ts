import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, configureClient, friendlyMessage, setActiveOrg, UserError } from "../api/client";

function mockFetch(status: number, body: unknown, headers: Record<string, string> = {}) {
  const fn = vi.fn(async () => new Response(body === undefined ? null : JSON.stringify(body), { status, headers }));
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => {
  vi.unstubAllGlobals();
  setActiveOrg(null);
});

describe("api client", () => {
  it("sends bearer token, org header, request id and idempotency key", async () => {
    const fetch = mockFetch(200, { ok: true });
    configureClient({ getToken: async () => "tok", onUnauthorized: () => {} });
    setActiveOrg("org-1");
    await api("/api/v1/claims/1/transitions", { body: { a: 1 }, idempotencyKey: "tr-12345678" });
    const [, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    const h = init.headers as Record<string, string>;
    expect(h.Authorization).toBe("Bearer tok");
    expect(h["X-Org-Id"]).toBe("org-1");
    expect(h["Idempotency-Key"]).toBe("tr-12345678");
    expect(h["X-Request-ID"]).toMatch(/^[A-Za-z0-9-]+$/);
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("omit");
  });

  it("omits credentials for unauthenticated calls", async () => {
    const fetch = mockFetch(200, {});
    configureClient({ getToken: async () => "tok", onUnauthorized: () => {} });
    await api("/api/v1/auth/config", { auth: false });
    const [, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect((init.headers as Record<string, string>).Authorization).toBeUndefined();
  });

  it("parses the error envelope and signals 401", async () => {
    mockFetch(401, { error: { code: "invalid_token", message: "Authentication required.", request_id: "rid-1" } });
    const onUnauthorized = vi.fn();
    configureClient({ getToken: async () => "tok", onUnauthorized });
    const err = (await api("/api/v1/me").catch((e: unknown) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err.code).toBe("invalid_token");
    expect(err.requestId).toBe("rid-1");
    expect(onUnauthorized).toHaveBeenCalledOnce();
  });

  it("maps network failures and non-JSON errors safely", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    const err = (await api("/api/v1/me").catch((e: unknown) => e)) as ApiError;
    expect(err.code).toBe("network_error");
    mockFetch(502, undefined);
    const e2 = (await api("/api/v1/me").catch((e: unknown) => e)) as ApiError;
    expect(e2.status).toBe(502);
    expect(e2.message).toBe("Request failed (502)");
  });

  it("gives friendly messages for conflicts and pending accounts", () => {
    expect(friendlyMessage(new ApiError(409, "version_conflict", "x", null))).toMatch(/changed this record/);
    expect(friendlyMessage(new ApiError(403, "account_pending", "x", null))).toMatch(/awaiting approval/);
    expect(friendlyMessage(new Error("boom"))).toBe("Something went wrong. Please retry.");
    expect(friendlyMessage(new UserError("Confirm your email first.", "email_not_confirmed"))).toBe("Confirm your email first.");
  });
});
