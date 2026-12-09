import { useState, type FormEvent, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, UserError } from "../api/client";
import type { AccessRole, DevUser } from "../api/types";
import { supabaseConfigured, useAuth } from "../auth/AuthContext";
import { SatelliteHero } from "../components/SatelliteHero";
import { RolePicker } from "./AccessPendingPage";
import { Button, ErrorBanner, FieldLabel, inputCls, Loading } from "../components/ui";

interface AuthConfig { dev_login_enabled: boolean; oidc_issuer_configured: boolean }

/** The four demo roles, in the order the client asked for, with what each one does in the product. */
const ROLES: { role: string; label: string; does: string }[] = [
  { role: "admin", label: "Admin", does: "Manages people, roles and the audit log" },
  { role: "analyst", label: "Analyst", does: "Runs satellite assessments on claims" },
  { role: "farmer", label: "Farmer", does: "Registers fields and files claims" },
  { role: "reviewer", label: "Reviewer", does: "Reviews the evidence and decides" },
];

function Notice({ tone, children }: { tone: "ok" | "info"; children: ReactNode }) {
  const cls = tone === "ok" ? "border-paddy-200 bg-paddy-50 text-paddy-900" : "border-sage-200 bg-sage-50 text-sage-800";
  return (
    <p role="status" className={`rounded-xl border px-3.5 py-2.5 text-sm ${cls}`}>
      {children}
    </p>
  );
}

export function LoginPage() {
  const { signInDev, signInPassword, requestPasswordReset, signUp, resendConfirmation, error: authError } = useAuth();
  const cfg = useQuery({ queryKey: ["auth-config"], queryFn: () => api<AuthConfig>("/api/v1/auth/config", { auth: false }) });
  const devUsers = useQuery({
    queryKey: ["dev-users"],
    enabled: Boolean(cfg.data?.dev_login_enabled),
    queryFn: () => api<{ items: DevUser[] }>("/api/v1/dev/users", { auth: false }),
  });
  const [mode, setMode] = useState<"signin" | "forgot" | "signup">("signin");
  const [fullName, setFullName] = useState("");
  const [confirmPw, setConfirmPw] = useState("");
  const [role, setRole] = useState<AccessRole | null>(null);
  const [note, setNote] = useState("");
  const [signedUp, setSignedUp] = useState(false);
  const [resent, setResent] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPw, setShowPw] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const [resetSent, setResetSent] = useState(false);
  const justReset = new URLSearchParams(window.location.search).get("reset") === "done";
  // Supabase sends people back with #error_description=... when an email link is expired or already used.
  const [linkError] = useState(() => new URLSearchParams(window.location.hash.slice(1)).get("error_description"));

  const run = async (key: string, fn: () => Promise<void>) => {
    setBusy(key);
    setErr(null);
    try {
      await fn();
    } catch (x) {
      setErr(x);
    } finally {
      setBusy(null);
    }
  };

  const signIn = (e: FormEvent) => {
    e.preventDefault();
    void run("password", () => signInPassword(email, password));
  };
  const sendReset = (e: FormEvent) => {
    e.preventDefault();
    void run("reset", async () => {
      await requestPasswordReset(email);
      setResetSent(true);
    });
  };
  const createAccount = (e: FormEvent) => {
    e.preventDefault();
    if (!role) return;
    if (password.length < 8) return setErr(new UserError("Use at least 8 characters for the password."));
    if (password !== confirmPw) return setErr(new UserError("The two passwords do not match."));
    void run("signup", async () => {
      const outcome = await signUp({ fullName: fullName.trim(), email: email.trim(), password, role, message: note.trim() || undefined });
      if (outcome === "confirm_email") setSignedUp(true);
    });
  };
  const resend = () =>
    void run("resend", async () => {
      await resendConfirmation(email.trim());
      setResent(true);
    });
  const needsConfirm = err instanceof UserError && err.code === "email_not_confirmed";
  const switchMode = (m: "signin" | "forgot" | "signup") => {
    setResent(false);
    setMode(m);
    setErr(null);
    setResetSent(false);
    setSignedUp(false);
  };
  const devLogin = (profileId: string) =>
    void run(profileId, async () => {
      const t = await api<{ access_token: string }>("/api/v1/dev/login", { body: { profile_id: profileId }, auth: false });
      await signInDev(t.access_token);
    });

  const byRole = new Map<string, DevUser>();
  for (const u of devUsers.data?.items ?? []) for (const r of u.roles) if (!byRole.has(r)) byRole.set(r, u);

  return (
    <div className="min-h-screen bg-white lg:grid lg:grid-cols-[minmax(0,1.2fr)_minmax(440px,1fr)]">
      <SatelliteHero />

      <main className="flex items-center justify-center px-6 py-10 sm:px-10">
        <div className="w-full max-w-[25rem] space-y-7">
          {mode === "signin" ? (
            <>
              <div className="space-y-1.5">
                <h2 className="text-2xl font-semibold tracking-tight text-sage-950">Sign in</h2>
                <p className="text-sm text-sage-600">Use your work email, or open one of the demo roles below.</p>
              </div>
              {justReset && <Notice tone="ok">Your password was changed. Sign in with the new password.</Notice>}
              {linkError && !err && (
                <Notice tone="info">
                  That email link did not work ({linkError.replace(/\+/g, " ")}). Links work once and expire. Sign in to get a new confirmation
                  email, or use Forgot password.
                </Notice>
              )}
              {resent ? (
                <Notice tone="ok">
                  A new confirmation link is on its way to <span className="font-semibold">{email}</span>. Open it, then sign in here.
                </Notice>
              ) : (
                <ErrorBanner error={err ?? authError} />
              )}
              {needsConfirm && !resent && (
                <Button variant="secondary" disabled={busy !== null} onClick={resend} className="w-full">
                  {busy === "resend" ? "Sending…" : "Resend confirmation email"}
                </Button>
              )}

              <form onSubmit={signIn} className="space-y-4" aria-label="Sign in with email">
                <FieldLabel label="Email">
                  <input
                    type="email"
                    autoComplete="username"
                    required
                    placeholder="name@insurer.com"
                    disabled={!supabaseConfigured}
                    className={inputCls}
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                  />
                </FieldLabel>
                <div>
                  <div className="flex items-baseline justify-between">
                    <label htmlFor="password" className="text-[0.8125rem] font-medium text-sage-800">
                      Password
                    </label>
                    <button
                      type="button"
                      disabled={!supabaseConfigured}
                      onClick={() => switchMode("forgot")}
                      className="text-[0.8125rem] font-medium text-paddy-700 hover:text-paddy-900 hover:underline disabled:opacity-50"
                    >
                      Forgot password?
                    </button>
                  </div>
                  <div className="relative">
                    <input
                      id="password"
                      type={showPw ? "text" : "password"}
                      autoComplete="current-password"
                      required
                      disabled={!supabaseConfigured}
                      className={`${inputCls} pr-16`}
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                    />
                    <button
                      type="button"
                      onClick={() => setShowPw((v) => !v)}
                      aria-pressed={showPw}
                      aria-label={showPw ? "Hide password" : "Show password"}
                      className="absolute right-2 top-1/2 mt-[3px] -translate-y-1/2 rounded-md px-2 py-1 text-xs font-medium text-sage-600 hover:bg-sage-100"
                    >
                      {showPw ? "Hide" : "Show"}
                    </button>
                  </div>
                </div>
                <Button type="submit" disabled={busy !== null || !supabaseConfigured} className="w-full py-2.5">
                  {busy === "password" ? "Signing in…" : "Sign in"}
                </Button>
                {!supabaseConfigured && (
                  <p className="text-xs text-sage-500">Email sign-in is not configured on this server. Use a demo role.</p>
                )}
              </form>
              {supabaseConfigured && (
                <p className="text-sm text-sage-600">
                  New to AgriShield?{" "}
                  <button type="button" onClick={() => switchMode("signup")} className="font-medium text-paddy-700 hover:text-paddy-900 hover:underline">
                    Create an account
                  </button>
                </p>
              )}
            </>
          ) : mode === "signup" ? (
            <>
              <div className="space-y-1.5">
                <h2 className="text-2xl font-semibold tracking-tight text-sage-950">Create an account</h2>
                <p className="text-sm text-sage-600">Choose the role you need. An administrator approves it before you can see any data.</p>
              </div>
              <ErrorBanner error={err} />
              {signedUp ? (
                <>
                  <Notice tone="ok">
                    Check <span className="font-semibold">{email}</span> for a confirmation link. After you confirm and sign in, your request goes
                    to the administrator. The email can take a few minutes; look in spam too.
                  </Notice>
                  <Button variant="secondary" disabled={busy !== null || resent} onClick={resend} className="w-full">
                    {resent ? "Sent again" : busy === "resend" ? "Sending…" : "Resend confirmation email"}
                  </Button>
                </>
              ) : (
                <form onSubmit={createAccount} className="space-y-4" aria-label="Create an account">
                  <FieldLabel label="Full name">
                    <input autoComplete="name" required maxLength={120} className={inputCls} value={fullName} onChange={(e) => setFullName(e.target.value)} />
                  </FieldLabel>
                  <FieldLabel label="Email">
                    <input type="email" autoComplete="email" required placeholder="name@example.com" className={inputCls} value={email} onChange={(e) => setEmail(e.target.value)} />
                  </FieldLabel>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <FieldLabel label="Password">
                      <input type="password" autoComplete="new-password" required minLength={8} className={inputCls} value={password} onChange={(e) => setPassword(e.target.value)} />
                    </FieldLabel>
                    <FieldLabel label="Confirm password">
                      <input type="password" autoComplete="new-password" required minLength={8} className={inputCls} value={confirmPw} onChange={(e) => setConfirmPw(e.target.value)} />
                    </FieldLabel>
                  </div>
                  <RolePicker value={role} onChange={setRole} />
                  <FieldLabel label="Message for the administrator (optional)">
                    <textarea rows={2} maxLength={1000} className={inputCls} value={note} onChange={(e) => setNote(e.target.value)} placeholder="For example: your organisation or village" />
                  </FieldLabel>
                  <Button type="submit" disabled={busy !== null || !role} className="w-full py-2.5">
                    {busy === "signup" ? "Creating account…" : "Create account"}
                  </Button>
                </form>
              )}
              <button type="button" onClick={() => switchMode("signin")} className="text-sm font-medium text-paddy-700 hover:text-paddy-900 hover:underline">
                Already have an account? Sign in
              </button>
            </>
          ) : (
            <>
              <div className="space-y-1.5">
                <h2 className="text-2xl font-semibold tracking-tight text-sage-950">Reset your password</h2>
                <p className="text-sm text-sage-600">Enter your work email. We will send a link to choose a new password.</p>
              </div>
              <ErrorBanner error={err} />
              {resetSent ? (
                <Notice tone="ok">
                  If an account exists for <span className="font-semibold">{email}</span>, a reset link is on its way. The link
                  works once and expires after an hour.
                </Notice>
              ) : (
                <form onSubmit={sendReset} className="space-y-4" aria-label="Request a password reset">
                  <FieldLabel label="Email">
                    <input type="email" autoComplete="username" required placeholder="name@insurer.com" className={inputCls} value={email} onChange={(e) => setEmail(e.target.value)} />
                  </FieldLabel>
                  <Button type="submit" disabled={busy !== null} className="w-full py-2.5">
                    {busy === "reset" ? "Sending…" : "Send reset link"}
                  </Button>
                </form>
              )}
              <button
                type="button"
                onClick={() => switchMode("signin")}
                className="text-sm font-medium text-paddy-700 hover:text-paddy-900 hover:underline"
              >
                Back to sign in
              </button>
            </>
          )}

          {mode === "signin" && cfg.data?.dev_login_enabled && (
            <section aria-label="Demo roles" className="space-y-3">
              <div className="flex items-center gap-3 text-xs text-sage-500">
                <span className="h-px flex-1 bg-sage-200" />
                Or open a demo role
                <span className="h-px flex-1 bg-sage-200" />
              </div>
              {devUsers.isLoading && <Loading />}
              <ErrorBanner error={devUsers.error} onRetry={() => void devUsers.refetch()} />
              {devUsers.data && (
                <ul className="grid grid-cols-2 gap-2.5">
                  {ROLES.map((r) => {
                    const u = byRole.get(r.role);
                    const name = u?.display_name ?? r.label;
                    return (
                      <li key={r.role}>
                        <button
                          type="button"
                          disabled={!u || busy !== null}
                          onClick={() => u && devLogin(u.profile_id)}
                          aria-label={`Sign in as ${name}`}
                          className="group flex h-full w-full flex-col items-start rounded-xl border border-sage-200 px-3.5 py-3 text-left transition hover:border-paddy-300 hover:bg-paddy-50/60 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          <span className="flex w-full items-center justify-between">
                            <span className="text-sm font-semibold text-sage-950">{r.label}</span>
                            <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden fill="none" stroke="currentColor" strokeWidth="1.6" className="text-sage-300 transition group-hover:translate-x-0.5 group-hover:text-paddy-700">
                              <path d="m6 3.5 4.5 4.5L6 12.5" strokeLinecap="round" strokeLinejoin="round" />
                            </svg>
                          </span>
                          <span className="mt-0.5 text-xs text-sage-500">{busy === u?.profile_id ? "Signing in…" : u ? name : "Not seeded"}</span>
                          <span className="mt-1.5 text-xs leading-snug text-sage-600">{r.does}</span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
              <p className="text-xs text-sage-500">Demo roles use seeded test data and are switched off in production.</p>
            </section>
          )}

          {cfg.isLoading && <Loading />}
          <ErrorBanner error={cfg.error} onRetry={() => void cfg.refetch()} />
        </div>
      </main>
    </div>
  );
}
