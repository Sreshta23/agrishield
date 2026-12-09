import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, fmtDate } from "../api/client";
import type { AccessRequest, AdminProfile, AuditEntry, JobHealth, Page, Role } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { Button, Card, Empty, ErrorBanner, FieldLabel, inputCls, Loading, Pager, PageHeader } from "../components/ui";

const ROLES: Role[] = ["farmer", "analyst", "reviewer", "admin"];

export function AdminPage() {
  const [tab, setTab] = useState<"requests" | "users" | "audit" | "health">("requests");
  const pending = useQuery({
    queryKey: ["access-requests", "pending", 1],
    queryFn: () => api<Page<AccessRequest>>("/api/v1/admin/access-requests?status=pending&page=1&page_size=25"),
  });
  const waiting = pending.data?.total ?? 0;
  const tabs = [
    ["requests", waiting ? `Access requests (${waiting})` : "Access requests"],
    ["users", "Users & roles"],
    ["audit", "Audit log"],
    ["health", "Job health"],
  ] as const;
  return (
    <>
      <PageHeader title="Administration" description="People, access, the audit log and the health of background jobs." />
      <div role="tablist" aria-label="Administration sections" className="inline-flex flex-wrap gap-1 rounded-xl bg-sage-100 p-1">
        {tabs.map(([k, label]) => (
          <button
            key={k}
            role="tab"
            type="button"
            aria-selected={tab === k}
            onClick={() => setTab(k)}
            className={`rounded-[9px] px-3.5 py-1.5 text-sm font-medium transition-colors ${tab === k ? "bg-white text-sage-950 shadow-soft" : "text-sage-600 hover:text-sage-950"}`}
          >
            {label}
          </button>
        ))}
      </div>
      <div role="tabpanel">
        {tab === "requests" && <Requests />}
        {tab === "users" && <Users />}
        {tab === "audit" && <Audit />}
        {tab === "health" && <Health />}
      </div>
    </>
  );
}

const ROLE_LABEL: Record<string, string> = { farmer: "Farmer", analyst: "Analyst", reviewer: "Reviewer" };

function Requests() {
  const qc = useQueryClient();
  const [status, setStatus] = useState<"pending" | "approved" | "rejected">("pending");
  const [page, setPage] = useState(1);
  const [rejecting, setRejecting] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const q = useQuery({
    queryKey: ["access-requests", status, page],
    queryFn: () => api<Page<AccessRequest>>(`/api/v1/admin/access-requests?status=${status}&page=${page}&page_size=25`),
  });
  const done = () => {
    setRejecting(null);
    setNote("");
    void qc.invalidateQueries({ queryKey: ["access-requests"] });
    void qc.invalidateQueries({ queryKey: ["admin-profiles"] });
  };
  const approve = useMutation({ mutationFn: (id: string) => api(`/api/v1/admin/access-requests/${id}/approve`, { body: {} }), onSuccess: done });
  const reject = useMutation({
    mutationFn: ([id, n]: [string, string]) => api(`/api/v1/admin/access-requests/${id}/reject`, { body: { note: n } }),
    onSuccess: done,
  });
  return (
    <Card title="Access requests">
      <p className="mb-3 text-sm text-sage-600">
        People who created an account and asked for a role. Approving grants the role and opens the app for them; a farmer approval also
        creates their farmer record.
      </p>
      <label className="mb-3 block text-sm">
        Show{" "}
        <select
          className="ml-2 rounded-[10px] border border-sage-300 bg-white px-2.5 py-1.5 text-sm"
          value={status}
          onChange={(e) => {
            setStatus(e.target.value as typeof status);
            setPage(1);
          }}
        >
          <option value="pending">Waiting</option>
          <option value="approved">Approved</option>
          <option value="rejected">Rejected</option>
        </select>
      </label>
      {q.isLoading && <Loading />}
      <ErrorBanner error={q.error ?? approve.error ?? reject.error} />
      {q.data?.items.length === 0 && <Empty>{status === "pending" ? "No one is waiting for access." : `No ${status} requests.`}</Empty>}
      <ul className="divide-y divide-sage-200">
        {q.data?.items.map((r) => (
          <li key={r.id} className="py-3.5">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0 space-y-0.5">
                <p className="text-sm font-semibold text-sage-950">
                  {r.full_name ?? "Name not given"}{" "}
                  <span className="ml-1 rounded-full bg-paddy-50 px-2 py-0.5 text-xs font-medium text-paddy-800 ring-1 ring-inset ring-paddy-200">
                    {ROLE_LABEL[r.requested_role] ?? r.requested_role}
                  </span>
                </p>
                <p className="text-sm text-sage-600">{r.contact_email ?? "Email not shared"}</p>
                <p className="text-xs text-sage-500">Asked {fmtDate(r.created_at)}{r.decided_at ? `, decided ${fmtDate(r.decided_at)}` : ""}</p>
                {r.message && <p className="mt-1 text-sm text-sage-800">“{r.message}”</p>}
                {r.decision_note && <p className="mt-1 text-sm text-sage-600">Note: {r.decision_note}</p>}
              </div>
              {r.status === "pending" && rejecting !== r.id && (
                <div className="flex shrink-0 gap-2">
                  <Button disabled={approve.isPending || reject.isPending} onClick={() => approve.mutate(r.id)}>
                    {approve.isPending && approve.variables === r.id ? "Approving…" : "Approve"}
                  </Button>
                  <Button variant="secondary" disabled={approve.isPending || reject.isPending} onClick={() => { setRejecting(r.id); setNote(""); }}>
                    Reject
                  </Button>
                </div>
              )}
            </div>
            {rejecting === r.id && (
              <form
                className="mt-3 space-y-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  if (note.trim()) reject.mutate([r.id, note.trim()]);
                }}
              >
                <FieldLabel label="Reason (the person sees this)">
                  <textarea rows={2} required maxLength={2000} className={inputCls} value={note} onChange={(e) => setNote(e.target.value)} />
                </FieldLabel>
                <div className="flex gap-2">
                  <Button type="submit" variant="danger" disabled={reject.isPending || !note.trim()}>
                    {reject.isPending ? "Rejecting…" : "Reject request"}
                  </Button>
                  <Button variant="ghost" onClick={() => setRejecting(null)}>Cancel</Button>
                </div>
              </form>
            )}
          </li>
        ))}
      </ul>
      {q.data && <Pager page={page} pageSize={q.data.page_size} total={q.data.total} onPage={setPage} />}
    </Card>
  );
}

function Users() {
  const { me } = useAuth();
  const qc = useQueryClient();
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const q = useQuery({
    queryKey: ["admin-profiles", status, page],
    queryFn: () => api<Page<AdminProfile>>(`/api/v1/admin/profiles?page=${page}&page_size=25${status ? `&status=${status}` : ""}`),
  });
  const done = () => void qc.invalidateQueries({ queryKey: ["admin-profiles"] });
  const grant = useMutation({ mutationFn: ([id, role]: [string, Role]) => api(`/api/v1/admin/profiles/${id}/roles`, { body: { role } }), onSuccess: done });
  const revoke = useMutation({ mutationFn: ([id, role]: [string, Role]) => api(`/api/v1/admin/profiles/${id}/roles/${role}`, { method: "DELETE" }), onSuccess: done });
  const setSt = useMutation({ mutationFn: ([id, s]: [string, string]) => api(`/api/v1/admin/profiles/${id}/status`, { body: { status: s } }), onSuccess: done });
  return (
    <Card title="Users">
      <label className="mb-2 block text-sm">
        Status{" "}
        <select className="ml-2 rounded-[10px] border border-sage-300 bg-white px-2.5 py-1.5 text-sm" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
          <option value="">All</option>
          <option value="pending">Pending approval</option>
          <option value="active">Active</option>
          <option value="disabled">Disabled</option>
        </select>
      </label>
      {q.isLoading && <Loading />}
      <ErrorBanner error={q.error ?? grant.error ?? revoke.error ?? setSt.error} />
      {q.data?.items.length === 0 && <Empty>No users.</Empty>}
      <ul className="divide-y text-sm">
        {q.data?.items.map((p) => {
          const self = p.id === me?.id;
          return (
            <li key={p.id} className="py-2">
              <p>
                <span className="font-medium">{p.display_name ?? p.id}</span> · {p.status} · since {fmtDate(p.created_at)}
                {self && <span className="text-sage-600"> (you — changes to your own access need another admin)</span>}
              </p>
              <div className="mt-1 flex flex-wrap gap-2">
                {ROLES.map((r) =>
                  p.roles.includes(r) ? (
                    <Button key={r} variant="secondary" disabled={self} onClick={() => revoke.mutate([p.id, r])}>
                      Revoke {r}
                    </Button>
                  ) : (
                    <Button key={r} variant="secondary" disabled={self} onClick={() => grant.mutate([p.id, r])}>
                      Grant {r}
                    </Button>
                  ),
                )}
                {p.status !== "disabled" ? (
                  <Button variant="danger" disabled={self} onClick={() => setSt.mutate([p.id, "disabled"])}>Disable</Button>
                ) : (
                  <Button variant="secondary" disabled={self} onClick={() => setSt.mutate([p.id, "active"])}>Re-enable</Button>
                )}
              </div>
            </li>
          );
        })}
      </ul>
      {q.data && <Pager page={page} pageSize={q.data.page_size} total={q.data.total} onPage={setPage} />}
    </Card>
  );
}

function Audit() {
  const [page, setPage] = useState(1);
  const [filters, setFilters] = useState({ action: "", target_id: "" });
  const [applied, setApplied] = useState(filters);
  const qs = new URLSearchParams({ page: String(page), page_size: "50" });
  if (applied.action) qs.set("action", applied.action);
  if (applied.target_id) qs.set("target_id", applied.target_id);
  const q = useQuery({ queryKey: ["audit", qs.toString()], queryFn: () => api<Page<AuditEntry>>(`/api/v1/audit-logs?${qs}`) });
  return (
    <Card title="Audit log">
      <form
        className="mb-3 flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          setPage(1);
          setApplied(filters);
        }}
      >
        <FieldLabel label="Action"><input className={inputCls} value={filters.action} onChange={(e) => setFilters({ ...filters, action: e.target.value })} /></FieldLabel>
        <FieldLabel label="Target ID"><input className={inputCls} value={filters.target_id} onChange={(e) => setFilters({ ...filters, target_id: e.target.value })} /></FieldLabel>
        <Button type="submit">Filter</Button>
      </form>
      {q.isLoading && <Loading />}
      <ErrorBanner error={q.error} />
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <caption className="sr-only">Audit entries</caption>
          <thead>
            <tr className="border-b border-sage-200 text-xs text-sage-500">
              <th scope="col" className="py-2.5 pr-3 font-medium">Time</th><th scope="col" className="py-2.5 pr-3 font-medium">Action</th><th scope="col" className="py-2.5 pr-3 font-medium">Outcome</th>
              <th scope="col" className="py-2.5 pr-3 font-medium">Target</th><th scope="col" className="py-2.5 pr-3 font-medium">Actor</th><th scope="col" className="py-2.5 pr-3 font-medium">Request</th>
            </tr>
          </thead>
          <tbody>
            {q.data?.items.map((a) => (
              <tr key={a.id} className="border-b border-sage-100 last:border-0 hover:bg-sage-50/70">
                <td className="py-1">{fmtDate(a.occurred_at)}</td>
                <td>{a.action}</td>
                <td>{a.outcome}</td>
                <td>{a.target_type} {a.target_id?.slice(0, 8)}</td>
                <td>{a.actor_type} {a.actor_id?.slice(0, 8)}</td>
                <td className="num text-xs font-semibold">{a.correlation_id?.slice(0, 12)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {q.data && <Pager page={page} pageSize={q.data.page_size} total={q.data.total} onPage={setPage} />}
    </Card>
  );
}

function Health() {
  const q = useQuery({ queryKey: ["job-health"], queryFn: () => api<JobHealth>("/api/v1/ops/job-health"), refetchInterval: 15_000 });
  return (
    <Card title="Job health">
      {q.isLoading && <Loading />}
      <ErrorBanner error={q.error} />
      {q.data && (
        <dl className="grid gap-3 text-sm md:grid-cols-4">
          {Object.entries(q.data.counts_by_status).map(([k, v]) => (
            <div key={k}><dt className="text-sage-600">{k}</dt><dd className="text-xl font-semibold">{v}</dd></div>
          ))}
          <div><dt className="text-sage-600">Oldest queued</dt><dd className="text-xl font-semibold">{q.data.oldest_queued_age_seconds == null ? "—" : `${Math.round(q.data.oldest_queued_age_seconds)} s`}</dd></div>
          <div><dt className="text-sage-600">Retrying</dt><dd className="text-xl font-semibold">{q.data.retrying}</dd></div>
          <div><dt className="text-sage-600">Stale leases</dt><dd className="text-xl font-semibold">{q.data.stale_leases}</dd></div>
          <div><dt className="text-sage-600">Succeeded / failed (24 h)</dt><dd className="text-xl font-semibold">{q.data.succeeded_last_24h} / {q.data.failed_last_24h}</dd></div>
          <div className="md:col-span-4">
            <dt className="text-sage-600">Failures by code (24 h)</dt>
            <dd>{Object.entries(q.data.failures_by_code_24h).map(([k, v]) => `${k}: ${v}`).join(", ") || "none"}</dd>
          </div>
        </dl>
      )}
    </Card>
  );
}
