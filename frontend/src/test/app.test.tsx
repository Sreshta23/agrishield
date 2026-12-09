import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { AuthProvider } from "../auth/AuthContext";

const me = (status: string, roles: string[]) => ({
  id: "p1",
  display_name: "Test User",
  status,
  memberships: roles.length ? [{ org_id: "o1", org_name: "Org", org_slug: "org", roles }] : [],
});

function setup(body: unknown, accessRequest: unknown = { signup_open: false, org_name: null, request: null }) {
  sessionStorage.setItem("agrishield.devToken", "dev-token");
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.endsWith("/api/v1/me")) return new Response(JSON.stringify(body), { status: 200 });
      if (url.endsWith("/api/v1/me/access-request")) return new Response(JSON.stringify(accessRequest), { status: 200 });
      return new Response(JSON.stringify({ items: [], page: 1, page_size: 25, total: 0 }), { status: 200 });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/claims"]}>
        <AuthProvider>
          <App />
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

describe("role-aware shell", () => {
  it("pending users without a request can ask for a non-admin role", async () => {
    setup(me("pending", []), { signup_open: true, org_name: "Demo Co-op", request: null });
    expect(await screen.findByRole("heading", { name: "Request access" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Farmer/ })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Reviewer/ })).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: /Admin/ })).toBeNull();
  });

  it("pending users with a request see that it is waiting", async () => {
    setup(me("pending", []), {
      signup_open: true,
      org_name: "Demo Co-op",
      request: {
        id: "r1", profile_id: "p1", org_id: "o1", requested_role: "analyst", full_name: "Test User", contact_email: null,
        message: null, status: "pending", decision_note: null, decided_at: null, created_at: "2026-12-08T10:00:00Z",
      },
    });
    expect(await screen.findByText("Your request has been sent")).toBeInTheDocument();
    expect(screen.getByText("Analyst")).toBeInTheDocument();
  });

  it("farmers do not see staff navigation", async () => {
    setup(me("active", ["farmer"]));
    expect(await screen.findByRole("link", { name: "Claims" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Administration" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Jobs" })).toBeNull();
  });

  it("admins see administration", async () => {
    setup(me("active", ["admin"]));
    expect(await screen.findByRole("link", { name: "Administration" })).toBeInTheDocument();
  });
});

describe("create actions follow API roles", () => {
  it("reviewers cannot start a new claim", async () => {
    setup(me("active", ["reviewer"]));
    expect(await screen.findByRole("heading", { name: "Claims" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New claim" })).toBeNull();
  });

  it("farmers see New claim", async () => {
    setup(me("active", ["farmer"]));
    expect(await screen.findByRole("button", { name: "New claim" })).toBeInTheDocument();
  });
});
