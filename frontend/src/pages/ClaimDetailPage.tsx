import { useRef, useState, type FormEvent } from "react";
import { useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, api, fmtDate } from "../api/client";
import type { Claim, Field, HistoryItem, Page } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { Button, Card, ErrorBanner, FieldLabel, inputCls, Loading, PageHeader, StatusBadge, newIdempotencyKey } from "../components/ui";
import { ArtifactsPanel, AssessmentsPanel, DiscrepanciesPanel, JobsPanel, ReportsPanel } from "./claimPanels";

const ACTION_LABEL: Record<string, string> = {
  create: "Claim created",
  submit: "Submit claim",
  withdraw: "Withdraw claim",
  start_review: "Start review",
  return: "Return to farmer",
  approve: "Approve",
  reject: "Reject",
};
const NEEDS_REASON = new Set(["return", "approve", "reject"]);

export function ClaimDetailPage() {
  const { claimId = "" } = useParams();
  const { isStaff, hasRole } = useAuth();
  const claim = useQuery({ queryKey: ["claim", claimId], queryFn: () => api<Claim>(`/api/v1/claims/${claimId}`) });
  const field = useQuery({
    queryKey: ["field", claim.data?.field_id],
    enabled: Boolean(claim.data),
    queryFn: () => api<Field>(`/api/v1/fields/${claim.data!.field_id}`),
  });
  if (claim.isLoading) return <Loading />;
  if (claim.error) return <ErrorBanner error={claim.error} onRetry={() => void claim.refetch()} />;
  const c = claim.data!;
  return (
    <>
      <PageHeader
        back={{ to: "/claims", label: "All claims" }}
        title={<span className="num">{c.claim_number}</span>}
        meta={
          <>
            <StatusBadge status={c.status} />
            <span className="num text-sm text-sage-500">version {c.version}</span>
          </>
        }
        description={`${c.field_name}, affected by ${c.event_name}`}
      />
      <Card title="Claim">
        <dl className="grid gap-x-8 gap-y-5 text-sm sm:grid-cols-2 lg:grid-cols-4">
          <Item k="Field" v={`${c.field_name}${field.data ? ` (${(field.data.area_m2 / 10_000).toFixed(2)} ha)` : ""}`} />
          <Item k="Event" v={c.event_name} />
          <Item k="Loss date" v={c.loss_date} />
          <Item k="Farmer reference" v={c.farmer_external_ref} />
          <Item k="Policy reference" v={c.policy_reference ?? "—"} />
          <Item
            k="Claimed damaged area"
            v={c.claimed_affected_area_ha != null ? `${c.claimed_affected_area_ha.toFixed(2)} ha` : "not stated"}
          />
          <Item k="Claimed damage level" v={c.claimed_severity ?? "not stated"} />
          <Item k="Submitted" v={fmtDate(c.submitted_at)} />
          {c.decided_at && <Item k="Decided" v={`${fmtDate(c.decided_at)}`} />}
          {c.decision_reason && <Item k="Decision reason" v={c.decision_reason} />}
        </dl>
        {c.description && <p className="mt-5 whitespace-pre-wrap border-t border-sage-100 pt-4 text-sm text-sage-700">{c.description}</p>}
      </Card>
      <TransitionPanel claim={c} />
      {isStaff && (
        <>
          <JobsPanel claim={c} />
          <AssessmentsPanel claim={c} field={field.data ?? null} />
          <DiscrepanciesPanel claim={c} />
          {hasRole("analyst", "reviewer", "admin") && <ArtifactsPanel claim={c} />}
          <ReportsPanel claim={c} />
        </>
      )}
      <HistoryPanel claimId={c.id} />
    </>
  );
}

function Item({ k, v }: { k: string; v: string }) {
  return (
    <div className={v.length > 60 ? "sm:col-span-2" : ""}>
      <dt className="text-xs font-medium text-sage-500">{k}</dt>
      <dd className={`mt-1 text-sage-950 ${v.length > 60 ? "leading-relaxed" : "font-semibold"}`}>{v}</dd>
    </div>
  );
}

function TransitionPanel({ claim }: { claim: Claim }) {
  const qc = useQueryClient();
  const [action, setAction] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  // One idempotency key per intended action: a retried click after a network error is a safe replay.
  const keyRef = useRef<string>("");
  const m = useMutation({
    mutationFn: () =>
      api<Claim>(`/api/v1/claims/${claim.id}/transitions`, {
        body: { action, expected_version: claim.version, ...(reason ? { reason } : {}) },
        idempotencyKey: keyRef.current,
      }),
    onSuccess: (c) => {
      qc.setQueryData(["claim", claim.id], c);
      void qc.invalidateQueries({ queryKey: ["claims"] });
      void qc.invalidateQueries({ queryKey: ["history", claim.id] });
      setAction(null);
      setReason("");
    },
    onError: (e) => {
      if (e instanceof ApiError && e.code === "version_conflict") void qc.invalidateQueries({ queryKey: ["claim", claim.id] });
    },
  });
  if (claim.allowed_actions.length === 0) return null;
  const choose = (a: string) => {
    keyRef.current = newIdempotencyKey("tr");
    m.reset();
    setReason("");
    setAction(a);
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    m.mutate();
  };
  const isDecision = action === "approve" || action === "reject";
  return (
    <Card title="Actions" description="Moves the claim to its next status. Every action is recorded in the audit trail.">
      <div className="flex flex-wrap gap-2">
        {claim.allowed_actions.map((a) => (
          <Button key={a} variant={a === "reject" || a === "withdraw" ? "danger" : a === action ? "primary" : "secondary"} onClick={() => choose(a)}>
            {ACTION_LABEL[a] ?? a}
          </Button>
        ))}
      </div>
      {action && (
        <form onSubmit={submit} className="mt-4 space-y-3 rounded-xl border border-sage-200 bg-sage-50/60 p-4" aria-label={`Confirm ${ACTION_LABEL[action]}`}>
          {isDecision && (
            <p className="rounded-lg border border-wheat-200 bg-wheat-50 p-3 text-sm text-wheat-900">
              You are recording a human decision. Satellite assessments are decision-support evidence only; your reason is stored in the
              audit trail and on the evidence report.
            </p>
          )}
          {NEEDS_REASON.has(action) && (
            <FieldLabel label="Reason (required)">
              <textarea required minLength={1} maxLength={2000} rows={3} className={inputCls} value={reason} onChange={(e) => setReason(e.target.value)} />
            </FieldLabel>
          )}
          <ErrorBanner error={m.error} />
          <div className="flex gap-2">
            <Button type="submit" disabled={m.isPending}>
              {m.isPending ? "Working…" : `Confirm: ${ACTION_LABEL[action]}`}
            </Button>
            <Button variant="secondary" onClick={() => setAction(null)}>
              Cancel
            </Button>
          </div>
        </form>
      )}
    </Card>
  );
}

function HistoryPanel({ claimId }: { claimId: string }) {
  const q = useQuery({ queryKey: ["history", claimId], queryFn: () => api<Page<HistoryItem>>(`/api/v1/claims/${claimId}/history?page_size=100`) });
  return (
    <Card title="Status history">
      {q.isLoading && <Loading />}
      <ErrorBanner error={q.error} />
      <ol className="relative space-y-4 border-l border-sage-200 pl-5 text-sm">
        {q.data?.items.map((h) => (
          <li key={h.id} className="relative">
            <span aria-hidden className="absolute -left-[25px] top-1 h-2.5 w-2.5 rounded-full border-2 border-white bg-paddy-600 ring-1 ring-sage-200" />
            <p className="font-medium text-sage-950">{ACTION_LABEL[h.action] ?? h.action.replace(/_/g, " ")}</p>
            <p className="text-sage-600">
              {(h.from_status ?? "new").replace("_", " ")} → {h.to_status.replace("_", " ")}
            </p>
            <p className="num text-xs text-sage-500">{fmtDate(h.created_at)}</p>
            {h.reason && <p className="mt-1 text-sage-700">“{h.reason}”</p>}
          </li>
        ))}
      </ol>
    </Card>
  );
}
