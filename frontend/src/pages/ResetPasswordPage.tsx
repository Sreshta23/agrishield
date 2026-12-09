import { useEffect, useState, type FormEvent } from "react";
import { UserError } from "../api/client";
import { recoveryClient, supabaseConfigured } from "../auth/AuthContext";
import { SatelliteHero } from "../components/SatelliteHero";
import { Button, ErrorBanner, FieldLabel, inputCls, Loading } from "../components/ui";

const MIN_LENGTH = 8;

/** Landing page of the emailed recovery link: Supabase reads the one-time token from the URL, then the user sets a new password. */
export function ResetPasswordPage() {
  const [state, setState] = useState<"checking" | "ready" | "invalid">("checking");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);

  useEffect(() => {
    if (!supabaseConfigured || /error=/.test(window.location.hash + window.location.search)) {
      setState("invalid");
      return;
    }
    let alive = true;
    void (async () => {
      const sb = await recoveryClient();
      const { data } = await sb.auth.getSession();
      if (alive) setState(data.session ? "ready" : "invalid");
    })();
    return () => {
      alive = false;
    };
  }, []);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setErr(null);
    if (password.length < MIN_LENGTH) return setErr(new UserError(`Use at least ${MIN_LENGTH} characters.`));
    if (password !== confirm) return setErr(new UserError("The two passwords do not match."));
    setBusy(true);
    try {
      const sb = await recoveryClient();
      const { error } = await sb.auth.updateUser({ password });
      if (error) throw new UserError(error.message || "The password could not be changed.");
      await sb.auth.signOut();
      window.location.replace("/login?reset=done");
    } catch (x) {
      setErr(x);
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen bg-white lg:grid lg:grid-cols-[minmax(0,1.2fr)_minmax(440px,1fr)]">
      <SatelliteHero />
      <main className="flex items-center justify-center px-6 py-10 sm:px-10">
        <div className="w-full max-w-[25rem] space-y-6">
          <div className="space-y-1.5">
            <h2 className="text-2xl font-semibold tracking-tight text-sage-950">Choose a new password</h2>
            <p className="text-sm text-sage-600">After saving, sign in again with the new password.</p>
          </div>
          {state === "checking" && <Loading label="Checking the reset link…" />}
          {state === "invalid" && (
            <p role="alert" className="rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-900">
              This reset link is invalid or has expired. Request a new one from the sign-in page.
            </p>
          )}
          {state === "ready" && (
            <form onSubmit={submit} className="space-y-4" aria-label="Set a new password">
              <ErrorBanner error={err} />
              <FieldLabel label="New password" hint={`At least ${MIN_LENGTH} characters.`}>
                <input type="password" autoComplete="new-password" required className={inputCls} value={password} onChange={(e) => setPassword(e.target.value)} />
              </FieldLabel>
              <FieldLabel label="Repeat new password">
                <input type="password" autoComplete="new-password" required className={inputCls} value={confirm} onChange={(e) => setConfirm(e.target.value)} />
              </FieldLabel>
              <Button type="submit" disabled={busy} className="w-full py-2.5">
                {busy ? "Saving…" : "Save new password"}
              </Button>
            </form>
          )}
          <a href="/login" className="inline-block text-sm font-medium text-paddy-700 hover:text-paddy-900 hover:underline">
            Back to sign in
          </a>
        </div>
      </main>
    </div>
  );
}
