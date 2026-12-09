import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, fmtDate } from "../api/client";
import type { Claim, ClaimStatus, DisasterEvent, Field, Page } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { Button, Card, Empty, ErrorBanner, FieldLabel, inputCls, Loading, PageHeader, Pager, StatusBadge } from "../components/ui";

const STATUSES: ClaimStatus[] = ["draft", "submitted", "under_review", "returned", "approved", "rejected", "withdrawn"];

export function ClaimsPage() {
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState<string>("");
  const q = useQuery({
    queryKey: ["claims", page, status],
    queryFn: () => api<Page<Claim>>(`/api/v1/claims?page=${page}&page_size=25${status ? `&status=${status}` : ""}`),
  });
  const [creating, setCreating] = useState(false);
  const { hasRole } = useAuth();
  return (
    <>
      <PageHeader
        title="Claims"
        description="Every crop-loss claim, where it stands, and the satellite evidence behind it."
        actions={
          hasRole("farmer", "analyst") && (
            <Button onClick={() => setCreating((v) => !v)} aria-expanded={creating}>
              {creating ? (
                "Close"
              ) : (
                <>
                  <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden fill="none" stroke="currentColor" strokeWidth="1.8">
                    <path d="M8 3v10M3 8h10" strokeLinecap="round" />
                  </svg>
                  New claim
                </>
              )}
            </Button>
          )
        }
      />
      {creating && <NewClaim onDone={() => setCreating(false)} />}
      <section className="overflow-hidden rounded-2xl border border-sage-200 bg-white shadow-soft" aria-label="Claim list">
        <div className="flex flex-wrap gap-1.5 border-b border-sage-200 px-4 py-3" role="group" aria-label="Filter by status">
          {["", ...STATUSES].map((s) => (
            <button
              key={s || "all"}
              type="button"
              aria-pressed={status === s}
              onClick={() => {
                setStatus(s);
                setPage(1);
              }}
              className={`rounded-full px-3 py-1 text-[0.8125rem] font-medium transition-colors first-letter:uppercase ${
                status === s ? "bg-sage-950 text-white" : "text-sage-600 hover:bg-sage-100 hover:text-sage-950"
              }`}
            >
              {s ? s.replace("_", " ") : "All claims"}
            </button>
          ))}
        </div>
        <div className="px-4 md:px-5">
          {q.isLoading && <Loading />}
          <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />
          {q.data && q.data.items.length === 0 && (
            <div className="py-5">
              <Empty>{status ? `No ${status.replace("_", " ")} claims.` : "No claims yet. Register a field, then create the first claim."}</Empty>
            </div>
          )}
        </div>
        {q.data && q.data.items.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <caption className="sr-only">Claims</caption>
              <thead>
                <tr className="border-b border-sage-200 bg-sage-50/70 text-xs text-sage-500">
                  <th scope="col" className="px-5 py-2.5 font-medium">Claim</th>
                  <th scope="col" className="px-3 py-2.5 font-medium">Status</th>
                  <th scope="col" className="px-3 py-2.5 font-medium">Field</th>
                  <th scope="col" className="px-3 py-2.5 font-medium">Event</th>
                  <th scope="col" className="px-3 py-2.5 font-medium">Loss date</th>
                  <th scope="col" className="px-5 py-2.5 font-medium">Updated</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-sage-100">
                {q.data.items.map((c) => (
                  <tr key={c.id} className="transition-colors hover:bg-sage-50/70">
                    <td className="px-5 py-3.5">
                      <Link to={`/claims/${c.id}`} className="num whitespace-nowrap font-semibold text-paddy-800 hover:underline">
                        {c.claim_number}
                      </Link>
                    </td>
                    <td className="px-3 py-3.5"><StatusBadge status={c.status} /></td>
                    <td className="px-3 py-3.5 font-medium text-sage-900">{c.field_name}</td>
                    <td className="px-3 py-3.5 text-sage-700">{c.event_name}</td>
                    <td className="num whitespace-nowrap px-3 py-3.5 text-sage-700">{c.loss_date}</td>
                    <td className="num whitespace-nowrap px-5 py-3.5 text-sage-500">{fmtDate(c.updated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {q.data && (
          <div className="px-5 pb-4">
            <Pager page={page} pageSize={q.data.page_size} total={q.data.total} onPage={setPage} />
          </div>
        )}
      </section>
    </>
  );
}

function NewClaim({ onDone }: { onDone: () => void }) {
  const { hasRole } = useAuth();
  const nav = useNavigate();
  const qc = useQueryClient();
  const fields = useQuery({ queryKey: ["fields", "all"], queryFn: () => api<Page<Field>>("/api/v1/fields?page_size=100") });
  const events = useQuery({ queryKey: ["events"], queryFn: () => api<Page<DisasterEvent>>("/api/v1/events?page_size=100") });
  const [form, setForm] = useState({
    field_id: "",
    event_id: "",
    loss_date: "",
    policy_reference: "",
    description: "",
    claimed_affected_area_ha: "",
    claimed_severity: "",
  });
  const create = useMutation({
    mutationFn: () =>
      api<Claim>("/api/v1/claims", {
        body: {
          field_id: form.field_id,
          event_id: form.event_id,
          loss_date: form.loss_date,
          policy_reference: form.policy_reference || null,
          description: form.description || null,
          claimed_affected_area_ha: form.claimed_affected_area_ha === "" ? null : Number(form.claimed_affected_area_ha),
          claimed_severity: form.claimed_severity || null,
        },
      }),
    onSuccess: (c) => {
      void qc.invalidateQueries({ queryKey: ["claims"] });
      onDone();
      nav(`/claims/${c.id}`);
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    create.mutate();
  };
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  return (
    <Card title="New claim" description="Saved as a draft. Submit it from the claim page when it is ready.">
      {(fields.isLoading || events.isLoading) && <Loading />}
      <ErrorBanner error={fields.error ?? events.error} />
      {fields.data?.items.length === 0 && (
        <p className="mb-2">
          No fields registered. <Link className="underline" to="/fields">Register a field</Link> first.
        </p>
      )}
      <form onSubmit={submit} className="grid gap-3 md:grid-cols-2">
        <FieldLabel label="Field">
          <select required className={inputCls} value={form.field_id} onChange={set("field_id")}>
            <option value="">Select…</option>
            {fields.data?.items.map((f) => (
              <option key={f.id} value={f.id}>
                {f.name}
              </option>
            ))}
          </select>
        </FieldLabel>
        <FieldLabel label="Disaster event" hint={hasRole("analyst", "admin") ? undefined : "Events are registered by the insurer."}>
          <select required className={inputCls} value={form.event_id} onChange={set("event_id")}>
            <option value="">Select…</option>
            {events.data?.items.map((ev) => (
              <option key={ev.id} value={ev.id}>
                {ev.name} ({ev.event_type}, from {ev.started_on})
              </option>
            ))}
          </select>
        </FieldLabel>
        <FieldLabel label="Date of loss">
          <input type="date" required className={inputCls} value={form.loss_date} onChange={set("loss_date")} />
        </FieldLabel>
        <FieldLabel label="Policy reference (optional)">
          <input className={inputCls} maxLength={64} value={form.policy_reference} onChange={set("policy_reference")} />
        </FieldLabel>
        <FieldLabel label="Damaged area you are claiming (hectares)" hint="Compared automatically with the satellite estimate.">
          <input
            type="number"
            min={0}
            max={10000}
            step="0.01"
            className={inputCls}
            value={form.claimed_affected_area_ha}
            onChange={set("claimed_affected_area_ha")}
          />
        </FieldLabel>
        <FieldLabel label="How bad is the damage?">
          <select className={inputCls} value={form.claimed_severity} onChange={set("claimed_severity")}>
            <option value="">Not stated</option>
            <option value="low">Low (under 20% of the field)</option>
            <option value="moderate">Moderate (20–40%)</option>
            <option value="high">High (40–70%)</option>
            <option value="severe">Severe (70% or more)</option>
          </select>
        </FieldLabel>
        <div className="md:col-span-2">
          <FieldLabel label="Description (optional)">
            <textarea className={inputCls} rows={3} maxLength={4000} value={form.description} onChange={set("description")} />
          </FieldLabel>
        </div>
        <ErrorBanner error={create.error} />
        <div className="md:col-span-2">
          <Button type="submit" disabled={create.isPending}>
            {create.isPending ? "Saving…" : "Save draft"}
          </Button>
        </div>
      </form>
    </Card>
  );
}
