import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, fmtDate, fmtHa } from "../api/client";
import type { Artifact, Assessment, Claim, Discrepancy, Field, Job, Page, Report, ReportVerify, Review, Severity, SignedUrl } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { EvidenceMap } from "../components/maps";
import { Button, Card, Empty, ErrorBanner, FieldLabel, inputCls, Loading, SeverityBadge, newIdempotencyKey } from "../components/ui";
import { ClaimVerificationBox, RfSeverityBox } from "./assessmentInsights";

const ACTIVE = new Set(["queued", "running"]);
const JOB_STYLE: Record<string, string> = {
  queued: "bg-wheat-100 text-wheat-900",
  running: "bg-paddy-50 text-paddy-800",
  succeeded: "bg-paddy-700 text-white",
  failed: "bg-red-50 text-red-800",
  cancelled: "bg-sage-100 text-sage-600",
};
const SCENARIOS = ["damage", "no_damage", "partial", "cloudy", "no_imagery", "transient_error", "crs_mismatch"];
const addDays = (iso: string, d: number) => new Date(Date.parse(iso) + d * 86_400_000).toISOString().slice(0, 10);

export function JobsPanel({ claim }: { claim: Claim }) {
  const { hasRole } = useAuth();
  const qc = useQueryClient();
  const jobs = useQuery({
    queryKey: ["jobs", claim.id],
    queryFn: () => api<Page<Job>>(`/api/v1/jobs?claim_id=${claim.id}&page_size=20`),
    refetchInterval: (q) => (q.state.data?.items.some((j) => ACTIVE.has(j.status)) ? 3000 : false),
  });
  const running = jobs.data?.items.some((j) => ACTIVE.has(j.status));
  const prevRunning = useRef(running);
  useEffect(() => {
    // A job just finished: refresh the evidence list.
    if (prevRunning.current && !running) void qc.invalidateQueries({ queryKey: ["assessments", claim.id] });
    prevRunning.current = running;
  }, [running, qc, claim.id]);

  const [form, setForm] = useState({
    pre_start: addDays(claim.loss_date, -45),
    pre_end: addDays(claim.loss_date, -1),
    post_start: addDays(claim.loss_date, 3),
    post_end: addDays(claim.loss_date, 35),
    max_cloud_pct: 40,
    scenario: "",
  });
  const keyRef = useRef(newIdempotencyKey("job"));
  const request = useMutation({
    mutationFn: () =>
      api<Job>(`/api/v1/claims/${claim.id}/assessment-jobs`, {
        idempotencyKey: keyRef.current,
        body: {
          pre_window: { start: form.pre_start, end: form.pre_end },
          post_window: { start: form.post_start, end: form.post_end },
          max_cloud_pct: form.max_cloud_pct,
          ...(form.scenario ? { fixture_scenario: form.scenario } : {}),
        },
      }),
    onSuccess: () => {
      keyRef.current = newIdempotencyKey("job");
      void qc.invalidateQueries({ queryKey: ["jobs", claim.id] });
    },
  });
  const cancel = useMutation({
    mutationFn: (id: string) => api<Job>(`/api/v1/jobs/${id}/cancel`, { method: "POST" }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["jobs", claim.id] }),
  });
  const canRequest = hasRole("analyst", "reviewer") && ["submitted", "under_review", "returned"].includes(claim.status);
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) =>
    setForm({ ...form, [k]: k === "max_cloud_pct" ? Number(e.target.value) : e.target.value });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    request.mutate();
  };
  return (
    <Card title="Satellite assessment jobs" description="Choose image windows before and after the loss date. The worker fetches Sentinel-2 and Sentinel-1 scenes for the field.">
      {canRequest && (
        <form onSubmit={submit} className="mb-5 grid gap-3 rounded-xl border border-sage-200 bg-sage-50/60 p-4 md:grid-cols-4" aria-label="Request assessment">
          <FieldLabel label="Before: from"><input type="date" required className={inputCls} value={form.pre_start} onChange={set("pre_start")} /></FieldLabel>
          <FieldLabel label="Before: to"><input type="date" required className={inputCls} value={form.pre_end} onChange={set("pre_end")} /></FieldLabel>
          <FieldLabel label="After: from"><input type="date" required className={inputCls} value={form.post_start} onChange={set("post_start")} /></FieldLabel>
          <FieldLabel label="After: to"><input type="date" required className={inputCls} value={form.post_end} onChange={set("post_end")} /></FieldLabel>
          <FieldLabel label="Max scene cloud %">
            <input type="number" min={0} max={100} className={inputCls} value={form.max_cloud_pct} onChange={set("max_cloud_pct")} />
          </FieldLabel>
          <FieldLabel label="Synthetic scenario (development)" hint="Ignored unless the fixture provider is configured.">
            <select className={inputCls} value={form.scenario} onChange={set("scenario")}>
              <option value="">Default</option>
              {SCENARIOS.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
          </FieldLabel>
          <div className="self-end">
            <Button type="submit" disabled={request.isPending || running}>
              {request.isPending ? "Requesting…" : "Request assessment"}
            </Button>
          </div>
          <div className="md:col-span-4"><ErrorBanner error={request.error} /></div>
        </form>
      )}
      {jobs.isLoading && <Loading />}
      <ErrorBanner error={jobs.error ?? cancel.error} />
      {jobs.data?.items.length === 0 && <Empty>No assessments requested yet.</Empty>}
      <ul className="space-y-2.5 text-sm" aria-live="polite">
        {jobs.data?.items.map((j) => (
          <li key={j.id} className="rounded-xl border border-sage-200 p-3.5 text-sage-600">
            <span className={`mr-2 inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-semibold ${JOB_STYLE[j.status] ?? "bg-sage-100 text-sage-700"}`}>
              {ACTIVE.has(j.status) && <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-current motion-safe:animate-pulse" />}
              {j.status}
            </span>
            {j.progress_stage && ACTIVE.has(j.status) && <> · stage: {j.progress_stage}</>}
            {" "}· attempt {j.attempts}/{j.max_attempts} · requested {fmtDate(j.created_at)}
            {j.status === "queued" && j.attempts > 0 && <> · retry after {fmtDate(j.run_after)}</>}
            {j.error_code && (
              <p className="text-red-800">
                {j.error_code}: {j.error_message}
              </p>
            )}
            {j.status === "queued" && hasRole("analyst", "reviewer") && (
              <Button variant="secondary" className="ml-2" onClick={() => cancel.mutate(j.id)}>
                Cancel
              </Button>
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}

export function AssessmentsPanel({ claim, field }: { claim: Claim; field: Field | null }) {
  const q = useQuery({
    queryKey: ["assessments", claim.id],
    queryFn: () => api<Page<Assessment>>(`/api/v1/claims/${claim.id}/assessments?page_size=20`),
  });
  return (
    <Card title="Assessment evidence" description="What the satellite measured, how it compares with the claim, and the map layers behind it.">
      {q.isLoading && <Loading />}
      <ErrorBanner error={q.error} />
      {q.data?.items.length === 0 && <Empty>No completed assessments.</Empty>}
      <div className="space-y-6">
        {q.data?.items.map((a, i) => (
          <AssessmentView key={a.id} a={a} claim={claim} field={field} latest={i === 0} />
        ))}
      </div>
    </Card>
  );
}

function AssessmentView({ a, claim, field, latest }: { a: Assessment; claim: Claim; field: Field | null; latest: boolean }) {
  const { hasRole } = useAuth();
  const canSeeLayers = hasRole("analyst", "reviewer");
  return (
    <article aria-label={`Assessment version ${a.version}`} className="border-t border-sage-200 pt-6 first:border-0 first:pt-0">
      <div className="flex flex-wrap items-center gap-2.5">
        <h3 className="text-base font-semibold text-sage-950">Version {a.version}</h3>
        {latest && <span className="rounded-full bg-paddy-50 px-2 py-0.5 text-xs font-semibold text-paddy-800">Latest</span>}
        <span className="num text-sm text-sage-500">{fmtDate(a.created_at)}</span>
        <span className="ml-auto rounded-full bg-sage-100 px-2.5 py-0.5 text-xs font-medium capitalize text-sage-700">
          {a.review_status.replace(/_/g, " ")}
        </span>
      </div>
      {a.synthetic_data && (
        <p role="note" className="my-3 rounded-xl border border-wheat-300 bg-wheat-50 p-3 text-sm font-medium text-wheat-900">
          SYNTHETIC DATA — produced by the development fixture provider. Not real imagery; not valid evidence.
        </p>
      )}
      <div className="mt-4 grid gap-6 rounded-2xl border border-sage-200 p-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)]">
        <div>
          <p className="text-xs font-medium text-sage-500">Estimated affected area</p>
          <p className="num mt-1.5 text-[2.25rem] font-semibold leading-none tracking-tight text-sage-950">{fmtHa(a.affected_area_m2)}</p>
          <p className="num mt-2 text-sm text-sage-600">
            Plausible range {fmtHa(a.affected_area_low_m2)} – {fmtHa(a.affected_area_high_m2)}
          </p>
          <FieldBar field={a.field_area_m2} observed={a.observed_area_m2} affected={a.affected_area_m2} />
        </div>
        <dl className="grid grid-cols-2 content-start gap-x-6 gap-y-4 text-sm sm:grid-cols-3">
          <div><dt className="text-xs font-medium text-sage-500">Severity (model)</dt><dd className="mt-1"><SeverityBadge severity={a.severity} /></dd></div>
          <div>
            <dt className="text-xs font-medium text-sage-500">Confidence (uncalibrated)</dt>
            <dd className="num mt-1 font-semibold">{(a.confidence * 100).toFixed(0)}%</dd>
          </div>
          <div><dt className="text-xs font-medium text-sage-500">Field area</dt><dd className="num mt-1 font-semibold">{fmtHa(a.field_area_m2)}</dd></div>
          <div><dt className="text-xs font-medium text-sage-500">Observed (cloud-free) area</dt><dd className="num mt-1 font-semibold">{fmtHa(a.observed_area_m2)}</dd></div>
          <div className="col-span-2"><dt className="text-xs font-medium text-sage-500">Method</dt><dd className="mt-1 font-semibold">{a.model_name} {a.model_version}</dd></div>
        </dl>
      </div>
      <p className="mt-3 flex gap-2 text-xs text-sage-500">
        <svg width="14" height="14" viewBox="0 0 20 20" aria-hidden className="mt-px shrink-0" fill="currentColor">
          <path d="M10 2a8 8 0 1 0 0 16 8 8 0 0 0 0-16Zm-.75 7h1.5v5h-1.5V9Zm.75-3.25a1 1 0 1 1 0 2 1 1 0 0 1 0-2Z" />
        </svg>
        {a.decision_support_notice}
      </p>
      <p className="mt-4 text-sm leading-relaxed text-sage-800">{a.summary}</p>
      <ClaimVerificationBox assessment={a} />
      <RfSeverityBox assessment={a} />
      <ExperimentalAiBox assessment={a} />
      <details className="mt-2 text-sm">
        <summary className="cursor-pointer font-medium">Imagery provenance and limitations</summary>
        <ul className="ml-5 list-disc">
          {[a.pre_acquisition, a.post_acquisition].map((acq) => (
            <li key={acq.id}>
              {acq.role === "pre" ? "Before" : "After"}: {acq.platform} {acq.source_id} acquired {fmtDate(acq.acquired_at)}; scene cloud{" "}
              {acq.cloud_cover_pct ?? "?"}%; valid coverage over field {acq.valid_coverage_pct.toFixed(1)}%
            </li>
          ))}
        </ul>
        <p className="mt-1 font-medium">Limitations</p>
        <ul className="ml-5 list-disc">{a.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
        <p className="mt-1 text-xs text-sage-600">
          Dataset {a.dataset_version} · code {a.code_version} · job {a.job_id}
        </p>
      </details>
      {canSeeLayers && field && a.layers.length > 0 && (
        <div className="mt-3">
          <EvidenceMap
            boundary={field.boundary}
            layers={a.layers}
            zonesArtifactId={a.damage_zones_artifact_id ?? undefined}
          />
        </div>
      )}
      <Reviews assessment={a} claim={claim} latest={latest} />
    </article>
  );
}

/** The field as one bar: damaged, observed and healthy, and not observed (cloud or no data). */
function FieldBar({ field, observed, affected }: { field: number; observed: number; affected: number }) {
  if (!field) return null;
  const frac = (v: number) => Math.max(0, Math.min(100, (v / field) * 100));
  const pct = (v: number) => `${frac(v)}%`;
  const share = (v: number) => `${Math.round(frac(v))}%`;
  const seen = Math.min(observed, field); // 10 m pixels on the boundary can push observed slightly above field area
  const healthy = Math.max(0, seen - affected);
  const unseen = Math.max(0, field - seen);
  return (
    <div className="mt-5">
      <div className="flex h-2.5 overflow-hidden rounded-full bg-sage-100" aria-hidden>
        <span className="bg-red-600" style={{ width: pct(affected) }} />
        <span className="bg-paddy-500" style={{ width: pct(healthy) }} />
        <span className="bg-[repeating-linear-gradient(45deg,var(--color-sage-300)_0_3px,transparent_3px_6px)]" style={{ width: pct(unseen) }} />
      </div>
      <ul className="num mt-2.5 flex flex-wrap gap-x-4 gap-y-1 text-xs text-sage-600">
        <li className="flex items-center gap-1.5"><span aria-hidden className="h-2 w-2 rounded-full bg-red-600" />Damaged {share(affected)}</li>
        <li className="flex items-center gap-1.5"><span aria-hidden className="h-2 w-2 rounded-full bg-paddy-500" />Healthy {share(healthy)}</li>
        <li className="flex items-center gap-1.5"><span aria-hidden className="h-2 w-2 rounded-full bg-sage-300" />Not observed {share(unseen)}</li>
      </ul>
    </div>
  );
}

function Reviews({ assessment, claim, latest }: { assessment: Assessment; claim: Claim; latest: boolean }) {
  const { hasRole } = useAuth();
  const qc = useQueryClient();
  const reviews = useQuery({
    queryKey: ["reviews", assessment.id],
    queryFn: () => api<Page<Review>>(`/api/v1/assessments/${assessment.id}/reviews?page_size=50`),
  });
  const [form, setForm] = useState<{ action: Review["action"]; notes: string; area_ha: string; severity: string }>({
    action: "accept",
    notes: "",
    area_ha: "",
    severity: "",
  });
  const m = useMutation({
    mutationFn: () =>
      api<Review>(`/api/v1/assessments/${assessment.id}/reviews`, {
        body: {
          action: form.action,
          notes: form.notes,
          ...(form.action === "correct" && form.area_ha ? { corrected_affected_area_m2: Number(form.area_ha) * 10_000 } : {}),
          ...(form.action === "correct" && form.severity ? { corrected_severity: form.severity as Severity } : {}),
        },
      }),
    onSuccess: () => {
      setForm({ action: "accept", notes: "", area_ha: "", severity: "" });
      void qc.invalidateQueries({ queryKey: ["reviews", assessment.id] });
      void qc.invalidateQueries({ queryKey: ["assessments", claim.id] });
      void qc.invalidateQueries({ queryKey: ["claim", claim.id] });
    },
  });
  const canReview = hasRole("reviewer") && latest && claim.status === "under_review";
  const submit = (e: FormEvent) => {
    e.preventDefault();
    m.mutate();
  };
  return (
    <div className="mt-6 border-t border-sage-100 pt-5">
      <h4 className="text-sm font-semibold text-sage-950">Human reviews</h4>
      <ErrorBanner error={reviews.error} />
      {reviews.data?.items.length === 0 && <p className="text-sm text-sage-600">Not yet reviewed.</p>}
      <ol className="mt-2 space-y-3 text-sm">
        {reviews.data?.items.map((r) => (
          <li key={r.id}>
            #{r.review_version} {r.action.replace("_", " ")} · {fmtDate(r.created_at)}
            {r.corrected_affected_area_m2 != null && <> · corrected area {fmtHa(r.corrected_affected_area_m2)}</>}
            {r.corrected_severity && <> · corrected severity {r.corrected_severity}</>}
            <p className="whitespace-pre-wrap text-sage-700">{r.notes}</p>
          </li>
        ))}
      </ol>
      {canReview && (
        <form onSubmit={submit} className="mt-3 grid gap-3 rounded-xl border border-sage-200 bg-sage-50/60 p-4 md:grid-cols-3" aria-label="Review assessment">
          <FieldLabel label="Outcome">
            <select className={inputCls} value={form.action} onChange={(e) => setForm({ ...form, action: e.target.value as Review["action"] })}>
              <option value="accept">Accept as evidence</option>
              <option value="correct">Correct the estimate</option>
              <option value="reject_evidence">Reject this evidence</option>
            </select>
          </FieldLabel>
          {form.action === "correct" && (
            <>
              <FieldLabel label="Corrected affected area (ha)">
                <input type="number" min={0} step="0.01" className={inputCls} value={form.area_ha} onChange={(e) => setForm({ ...form, area_ha: e.target.value })} />
              </FieldLabel>
              <FieldLabel label="Corrected severity">
                <select className={inputCls} value={form.severity} onChange={(e) => setForm({ ...form, severity: e.target.value })}>
                  <option value="">Unchanged</option>
                  {["none", "low", "moderate", "high", "severe"].map((s) => <option key={s} value={s}>{s}</option>)}
                </select>
              </FieldLabel>
            </>
          )}
          <div className="md:col-span-3">
            <FieldLabel label="Notes (required)">
              <textarea required maxLength={4000} rows={3} className={inputCls} value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} />
            </FieldLabel>
          </div>
          <div className="md:col-span-3"><ErrorBanner error={m.error} /></div>
          <div><Button type="submit" disabled={m.isPending}>Record review</Button></div>
        </form>
      )}
    </div>
  );
}

const CATEGORIES = ["boundary_mismatch", "date_mismatch", "coverage_gap", "severity_mismatch", "area_mismatch", "data_quality", "other"];

export function DiscrepanciesPanel({ claim }: { claim: Claim }) {
  const { hasRole } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["discrepancies", claim.id], queryFn: () => api<Page<Discrepancy>>(`/api/v1/claims/${claim.id}/discrepancies?page_size=100`) });
  const [form, setForm] = useState({ category: "other", severity: "medium", description: "" });
  const [resolving, setResolving] = useState<{ id: string; status: "resolved" | "dismissed"; note: string } | null>(null);
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ["discrepancies", claim.id] });
    void qc.invalidateQueries({ queryKey: ["claim", claim.id] });
  };
  const create = useMutation({
    mutationFn: () => api<Discrepancy>(`/api/v1/claims/${claim.id}/discrepancies`, { body: form }),
    onSuccess: () => {
      setForm({ category: "other", severity: "medium", description: "" });
      refresh();
    },
  });
  const resolve = useMutation({
    mutationFn: () => api<Discrepancy>(`/api/v1/discrepancies/${resolving!.id}/resolve`, { body: { status: resolving!.status, resolution_note: resolving!.note } }),
    onSuccess: () => {
      setResolving(null);
      refresh();
    },
  });
  const open = claim.status !== "approved" && claim.status !== "rejected" && claim.status !== "withdrawn";
  return (
    <Card title="Discrepancies">
      <p className="-mt-2 mb-4 text-sm text-sage-600">Open discrepancies block approval or rejection until a reviewer resolves or dismisses them.</p>
      {q.isLoading && <Loading />}
      <ErrorBanner error={q.error ?? resolve.error} />
      {q.data?.items.length === 0 && <Empty>None recorded.</Empty>}
      <ul className="space-y-2 text-sm">
        {q.data?.items.map((d) => (
          <li key={d.id} className="rounded-xl border border-sage-200 p-3.5">
            <span className="font-medium">{d.category.replace(/_/g, " ")}</span> · {d.severity} · <span className="font-medium">{d.status}</span>
            <p className="whitespace-pre-wrap">{d.description}</p>
            {d.resolution_note && <p className="text-sage-700">Resolution: {d.resolution_note}</p>}
            {d.status === "open" && hasRole("reviewer") && resolving?.id !== d.id && (
              <div className="mt-1 flex gap-2">
                <Button variant="secondary" onClick={() => setResolving({ id: d.id, status: "resolved", note: "" })}>Resolve</Button>
                <Button variant="secondary" onClick={() => setResolving({ id: d.id, status: "dismissed", note: "" })}>Dismiss</Button>
              </div>
            )}
            {resolving?.id === d.id && (
              <form
                className="mt-2 space-y-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  resolve.mutate();
                }}
              >
                <FieldLabel label={`Note (${resolving.status})`}>
                  <textarea required maxLength={4000} className={inputCls} value={resolving.note} onChange={(e) => setResolving({ ...resolving, note: e.target.value })} />
                </FieldLabel>
                <div className="flex gap-2">
                  <Button type="submit" disabled={resolve.isPending}>Save</Button>
                  <Button variant="secondary" onClick={() => setResolving(null)}>Cancel</Button>
                </div>
              </form>
            )}
          </li>
        ))}
      </ul>
      {open && hasRole("analyst", "reviewer") && (
        <form
          className="mt-3 grid gap-2 md:grid-cols-3"
          aria-label="Record discrepancy"
          onSubmit={(e) => {
            e.preventDefault();
            create.mutate();
          }}
        >
          <FieldLabel label="Category">
            <select className={inputCls} value={form.category} onChange={(e) => setForm({ ...form, category: e.target.value })}>
              {CATEGORIES.map((c) => <option key={c} value={c}>{c.replace(/_/g, " ")}</option>)}
            </select>
          </FieldLabel>
          <FieldLabel label="Severity">
            <select className={inputCls} value={form.severity} onChange={(e) => setForm({ ...form, severity: e.target.value })}>
              {["low", "medium", "high"].map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
          </FieldLabel>
          <div className="md:col-span-3">
            <FieldLabel label="Description">
              <textarea required maxLength={4000} className={inputCls} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
            </FieldLabel>
          </div>
          <div className="md:col-span-3"><ErrorBanner error={create.error} /></div>
          <div><Button type="submit" disabled={create.isPending}>Record discrepancy</Button></div>
        </form>
      )}
    </Card>
  );
}

async function openSigned(path: string) {
  const link = await api<SignedUrl>(path, { method: "POST" });
  // Signed URLs are short-lived and never stored; open directly without a referrer.
  window.open(link.url, "_blank", "noopener,noreferrer");
}

export function ArtifactsPanel({ claim }: { claim: Claim }) {
  const { hasRole } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["artifacts", claim.id], queryFn: () => api<Page<Artifact>>(`/api/v1/claims/${claim.id}/artifacts?page_size=100`) });
  const fileRef = useRef<HTMLInputElement>(null);
  const [err, setErr] = useState<unknown>(null);
  const upload = useMutation({
    mutationFn: (file: File) => {
      const form = new FormData();
      form.append("file", file);
      return api<Artifact>(`/api/v1/claims/${claim.id}/artifacts`, { form });
    },
    onSuccess: () => {
      if (fileRef.current) fileRef.current.value = "";
      void qc.invalidateQueries({ queryKey: ["artifacts", claim.id] });
    },
  });
  const canDownload = hasRole("analyst", "reviewer");
  return (
    <Card title="Evidence files">
      {q.isLoading && <Loading />}
      <ErrorBanner error={q.error ?? upload.error ?? err} />
      {q.data?.items.length === 0 && <Empty>No files.</Empty>}
      <ul className="space-y-1 text-sm">
        {q.data?.items.map((f) => (
          <li key={f.id} className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{f.original_filename ?? f.kind}</span>
            <span className="text-sage-600">
              {f.kind} · {(f.size_bytes / 1024).toFixed(1)} KiB · sha256 {f.sha256.slice(0, 12)}… · {f.retention_state}
            </span>
            {canDownload && f.retention_state !== "deleted" && (
              <Button variant="secondary" onClick={() => openSigned(`/api/v1/artifacts/${f.id}/download-url`).catch(setErr)}>
                Download
              </Button>
            )}
          </li>
        ))}
      </ul>
      {hasRole("analyst", "reviewer") && (
        <div className="mt-3 text-sm">
          <label className="font-medium" htmlFor="upload">Upload evidence (GeoTIFF, PDF, GeoJSON, PNG, JPEG)</label>
          <input
            id="upload"
            ref={fileRef}
            type="file"
            accept=".tif,.tiff,.pdf,.geojson,.json,.png,.jpg,.jpeg"
            className="mt-2 block text-sm text-sage-600 file:mr-3 file:cursor-pointer file:rounded-[10px] file:border file:border-sage-300 file:bg-white file:px-3.5 file:py-2 file:text-sm file:font-medium file:text-sage-900 hover:file:bg-sage-50"
            disabled={upload.isPending}
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) upload.mutate(f);
            }}
          />
          {upload.isPending && <Loading label="Uploading and validating…" />}
        </div>
      )}
    </Card>
  );
}

export function ReportsPanel({ claim }: { claim: Claim }) {
  const { hasRole } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["reports", claim.id], queryFn: () => api<Page<Report>>(`/api/v1/claims/${claim.id}/reports?page_size=50`) });
  const [verify, setVerify] = useState<Record<string, ReportVerify>>({});
  const [err, setErr] = useState<unknown>(null);
  const gen = useMutation({
    mutationFn: () => api<Report>(`/api/v1/claims/${claim.id}/reports`, { method: "POST" }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["reports", claim.id] }),
  });
  const doVerify = async (id: string) => {
    try {
      const v = await api<ReportVerify>(`/api/v1/reports/${id}/verify`);
      setVerify((s) => ({ ...s, [id]: v }));
    } catch (e) {
      setErr(e);
    }
  };
  return (
    <Card
      title="Evidence reports"
      actions={
        hasRole("analyst", "reviewer") && (
          <Button onClick={() => gen.mutate()} disabled={gen.isPending}>
            {gen.isPending ? "Generating…" : "Generate report"}
          </Button>
        )
      }
    >
      {q.isLoading && <Loading />}
      <ErrorBanner error={q.error ?? gen.error ?? err} />
      {q.data?.items.length === 0 && <Empty>No reports generated.</Empty>}
      <ul className="space-y-2 text-sm">
        {q.data?.items.map((r) => {
          const v = verify[r.id];
          return (
            <li key={r.id} className="rounded-xl border border-sage-200 p-3.5">
              <span className="font-medium">Report v{r.report_version}</span> · {fmtDate(r.generated_at)} · claim v{r.claim_version}
              {r.assessment_version != null && <> · assessment v{r.assessment_version}</>} · template {r.template_version}
              <div className="mt-1 flex gap-2">
                <Button variant="secondary" onClick={() => openSigned(`/api/v1/reports/${r.id}/download-url`).catch(setErr)}>
                  Download PDF
                </Button>
                <Button variant="secondary" onClick={() => void doVerify(r.id)}>
                  Verify integrity
                </Button>
              </div>
              {v && (
                <p role="status" className={v.pdf_matches && v.manifest_matches ? "text-paddy-800" : "font-semibold text-red-800"}>
                  {v.pdf_matches && v.manifest_matches ? "Stored PDF and manifest match their recorded hashes." : "INTEGRITY CHECK FAILED: stored content differs from the recorded hash."}
                  {!v.source_versions_current && " Newer claim/assessment data exists since this report was generated."}
                </p>
              )}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}

type ExperimentalAi = {
  status: "ok" | "failed";
  model: string;
  approval_status: string;
  notice: string;
  affected_area_m2?: number;
  affected_fraction?: number | null;
  test_samples?: number;
  test_metrics?: Record<string, number | null>;
  error_type?: string;
};

/** Development-only comparison layer from an UNAPPROVED model. Never presented as the assessment. */
export function ExperimentalAiBox({ assessment }: { assessment: Assessment }) {
  const params = (assessment.metrics?.parameters ?? {}) as Record<string, unknown>;
  const ai = params.experimental_ai as ExperimentalAi | undefined;
  if (!ai) return null;
  const f1 = ai.test_metrics?.f1;
  return (
    <section
      aria-label="Experimental AI comparison"
      className="mt-3 rounded-xl border border-dashed border-orange-400 bg-orange-50 p-3 text-sm text-orange-950"
    >
      <p className="font-semibold">EXPERIMENTAL AI comparison — not evidence, not validated</p>
      <p className="mt-1">{ai.notice} The figures above come from the standard method and are unchanged.</p>
      {ai.status === "ok" ? (
        <dl className="mt-2 grid gap-x-6 gap-y-1 md:grid-cols-3">
          <div><dt className="text-orange-900/80">AI-flagged area</dt><dd className="font-medium">{fmtHa(ai.affected_area_m2 ?? 0)}</dd></div>
          <div>
            <dt className="text-orange-900/80">Share of field</dt>
            <dd className="font-medium">{ai.affected_fraction != null ? `${(ai.affected_fraction * 100).toFixed(0)}%` : "—"}</dd>
          </div>
          <div><dt className="text-orange-900/80">Approval</dt><dd className="font-medium">{ai.approval_status.replace(/_/g, " ")}</dd></div>
        </dl>
      ) : (
        <p className="mt-2 font-medium">The AI layer could not be produced ({ai.error_type ?? "error"}). The assessment is unaffected.</p>
      )}
      <p className="mt-2 text-xs text-orange-900/80">
        Model {ai.model}
        {f1 != null && ai.test_samples != null && (
          <> · pilot test F1 {f1.toFixed(2)} on only {ai.test_samples} tiles (not statistically reliable)</>
        )}
        . Select the orange “EXPERIMENTAL AI” layer on the map to compare.
      </p>
    </section>
  );
}
