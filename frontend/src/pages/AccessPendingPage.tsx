import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, fmtDate } from "../api/client";
import type { AccessRequest, AccessRole, MyAccessRequest } from "../api/types";
import { signUpIntent, useAuth } from "../auth/AuthContext";
import { Brand, Button, ErrorBanner, FieldLabel, inputCls, Loading } from "../components/ui";

export const ACCESS_ROLES: { role: AccessRole; label: string; does: string }[] = [
  { role: "farmer", label: "Farmer", does: "Register my fields and file crop-loss claims" },
  { role: "analyst", label: "Analyst", does: "Run satellite assessments on claims" },
  { role: "reviewer", label: "Reviewer", does: "Review the evidence and decide claims" },
];

export function RolePicker({ value, onChange }: { value: AccessRole | null; onChange: (r: AccessRole) => void }) {
  return (
    <fieldset>
      <legend className="text-[0.8125rem] font-medium text-sage-800">Role you are asking for</legend>
      <div className="mt-1.5 grid gap-2">
        {ACCESS_ROLES.map((r) => (
          <label
            key={r.role}
            className="flex cursor-pointer items-start gap-3 rounded-xl border border-sage-200 px-3.5 py-2.5 transition has-[:checked]:border-paddy-600 has-[:checked]:bg-paddy-50/70 hover:border-paddy-300"
          >
            <input
              type="radio"
              name="requested-role"
              value={r.role}
              checked={value === r.role}
              onChange={() => onChange(r.role)}
              required
              className="mt-1 accent-paddy-700"
            />
            <span>
              <span className="block text-sm font-semibold text-sage-950">{r.label}</span>
              <span className="block text-xs text-sage-600">{r.does}</span>
            </span>
          </label>
        ))}
      </div>
      <p className="mt-1.5 text-xs text-sage-500">Administrator access is granted directly by an existing administrator.</p>
    </fieldset>
  );
}

const roleLabel = (r: AccessRole) => ACCESS_ROLES.find((x) => x.role === r)?.label ?? r;

/** Shown to a signed-in person who has no role yet: their access request, or the form to send one. */
export function AccessPendingPage() {
  const { me, refresh, signOut } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["my-access-request"], queryFn: () => api<MyAccessRequest>("/api/v1/me/access-request") });
  const [role, setRole] = useState<AccessRole | null>(null);
  const [message, setMessage] = useState("");
  const send = useMutation({
    mutationFn: (body: { role: AccessRole; message?: string }) => api<AccessRequest>("/api/v1/me/access-request", { body }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["my-access-request"] }),
  });
  const auto = useRef(false);

  // File the request chosen at sign-up automatically, once, the first time the person arrives here.
  useEffect(() => {
    if (auto.current || !q.data || !q.data.signup_open || q.data.request) return;
    auto.current = true;
    void signUpIntent().then((intent) => {
      if (intent.role) send.mutate({ role: intent.role, message: intent.message || undefined });
      else setRole(null);
    });
  }, [q.data, send]);

  const req = q.data?.request ?? null;
  // Approved while this page was open: reload the profile so the app opens with the new role.
  useEffect(() => {
    if (req?.status === "approved") void refresh();
  }, [req?.status, refresh]);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (role) send.mutate({ role, message: message.trim() || undefined });
  };
  const checkAgain = async () => {
    await refresh();
    void q.refetch();
  };

  return (
    <div className="min-h-screen bg-sage-50 px-4 py-10">
      <div className="mx-auto max-w-lg space-y-6">
        <Brand />
        <section className="space-y-5 rounded-2xl border border-sage-200 bg-white p-6 shadow-soft">
          {me?.status === "disabled" ? (
            <>
              <h1 className="text-xl font-semibold text-sage-950">Your account is disabled</h1>
              <p className="text-sm text-sage-600">Contact your administrator if you think this is a mistake.</p>
            </>
          ) : q.isLoading || send.isPending || req?.status === "approved" ? (
            <Loading label={send.isPending ? "Sending your request…" : req?.status === "approved" ? "Approved. Opening AgriShield…" : "Loading…"} />
          ) : !q.data?.signup_open ? (
            <>
              <h1 className="text-xl font-semibold text-sage-950">Waiting for access</h1>
              <p className="text-sm text-sage-600">
                You are signed in, but no organisation is open for sign-up requests. Ask your administrator to grant you a role.
              </p>
            </>
          ) : req?.status === "pending" ? (
            <>
              <span className="inline-flex items-center gap-1.5 rounded-full bg-wheat-50 px-2.5 py-1 text-xs font-semibold text-wheat-800 ring-1 ring-inset ring-wheat-200">
                <span aria-hidden className="h-1.5 w-1.5 animate-pulse rounded-full bg-wheat-500" />
                Waiting for approval
              </span>
              <h1 className="text-xl font-semibold text-sage-950">Your request has been sent</h1>
              <dl className="grid grid-cols-[8rem_1fr] gap-y-2 text-sm">
                <dt className="text-sage-500">Role</dt>
                <dd className="font-medium text-sage-950">{roleLabel(req.requested_role)}</dd>
                <dt className="text-sage-500">Organisation</dt>
                <dd className="text-sage-950">{q.data.org_name}</dd>
                <dt className="text-sage-500">Sent</dt>
                <dd className="text-sage-950">{fmtDate(req.created_at)}</dd>
                {req.message && (
                  <>
                    <dt className="text-sage-500">Your message</dt>
                    <dd className="text-sage-950">{req.message}</dd>
                  </>
                )}
              </dl>
              <p className="text-sm text-sage-600">An administrator will approve or reject it. Come back and check again later.</p>
            </>
          ) : (
            <form onSubmit={submit} className="space-y-4" aria-label="Request access">
              {req?.status === "rejected" ? (
                <div className="space-y-1 rounded-xl border border-red-200 bg-red-50 px-3.5 py-3 text-sm text-red-900">
                  <p className="font-semibold">Your request to join as {roleLabel(req.requested_role)} was not approved.</p>
                  {req.decision_note && <p>Reason: {req.decision_note}</p>}
                  <p>You can send a new request.</p>
                </div>
              ) : (
                <>
                  <h1 className="text-xl font-semibold text-sage-950">Request access</h1>
                  <p className="text-sm text-sage-600">
                    Choose the role you need at {q.data.org_name}. An administrator approves every request before you can see any data.
                  </p>
                </>
              )}
              <ErrorBanner error={send.error} />
              <RolePicker value={role} onChange={setRole} />
              <FieldLabel label="Message for the administrator (optional)">
                <textarea rows={2} maxLength={1000} className={inputCls} value={message} onChange={(e) => setMessage(e.target.value)} placeholder="For example: your organisation or village" />
              </FieldLabel>
              <Button type="submit" disabled={!role} className="w-full py-2.5">
                Send request
              </Button>
            </form>
          )}
          <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />
          <div className="flex gap-2 border-t border-sage-200 pt-4">
            <Button variant="secondary" onClick={() => void checkAgain()}>
              Check again
            </Button>
            <Button variant="ghost" onClick={() => void signOut()}>
              Sign out
            </Button>
          </div>
        </section>
      </div>
    </div>
  );
}
