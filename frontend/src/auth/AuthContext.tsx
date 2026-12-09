import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { SupabaseClient } from "@supabase/supabase-js";
import { api, configureClient, setActiveOrg, UserError } from "../api/client";
import type { AccessRole, Me, Membership, Role } from "../api/types";

// Two sign-in modes:
//  * Supabase Auth (VITE_SUPABASE_URL + VITE_SUPABASE_ANON_KEY): the publishable key only; the API verifies the JWT.
//  * Local development login (API exposes /dev/login only when AUTH_DEV_LOGIN_ENABLED=true outside production).
// Dev tokens are kept in sessionStorage (cleared when the tab closes), never localStorage.

const SUPABASE_URL = (import.meta.env.VITE_SUPABASE_URL as string | undefined)?.trim() || undefined;
const SUPABASE_KEY = (import.meta.env.VITE_SUPABASE_ANON_KEY as string | undefined)?.trim() || undefined; // dashboard pastes may end in a newline
export const supabaseConfigured = Boolean(SUPABASE_URL && SUPABASE_KEY);
const DEV_TOKEN_KEY = "agrishield.devToken";
const ORG_KEY = "agrishield.org";

let supabasePromise: Promise<SupabaseClient> | null = null;
function supabase(): Promise<SupabaseClient> {
  supabasePromise ??= import("@supabase/supabase-js").then(({ createClient }) =>
    createClient(SUPABASE_URL!, SUPABASE_KEY!, { auth: { persistSession: true, autoRefreshToken: true } }),
  );
  return supabasePromise;
}

export interface SignUpInput {
  fullName: string;
  email: string;
  password: string;
  role: AccessRole;
  message?: string;
}

interface AuthState {
  me: Me | null;
  loading: boolean;
  error: unknown;
  membership: Membership | null;
  roles: Role[];
  hasRole: (...r: Role[]) => boolean;
  isStaff: boolean;
  selectOrg: (orgId: string) => void;
  signInDev: (token: string) => Promise<void>;
  signInPassword: (email: string, password: string) => Promise<void>;
  requestPasswordReset: (email: string) => Promise<void>;
  /** Returns "signed_in" when the project does not require email confirmation, else "confirm_email". */
  signUp: (input: SignUpInput) => Promise<"signed_in" | "confirm_email">;
  resendConfirmation: (email: string) => Promise<void>;
  signOut: () => Promise<void>;
  refresh: () => Promise<void>;
}

const Ctx = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [orgId, setOrgId] = useState<string | null>(() => sessionStorage.getItem(ORG_KEY));
  const signingOut = useRef(false);

  const getToken = useCallback(async (): Promise<string | null> => {
    const dev = sessionStorage.getItem(DEV_TOKEN_KEY);
    if (dev) return dev;
    if (!supabaseConfigured) return null;
    const { data } = await (await supabase()).auth.getSession();
    return data.session?.access_token ?? null;
  }, []);

  const clear = useCallback(() => {
    sessionStorage.removeItem(DEV_TOKEN_KEY);
    sessionStorage.removeItem(ORG_KEY);
    setActiveOrg(null);
    setOrgId(null);
    setMe(null);
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      if (!(await getToken())) {
        setMe(null);
        return;
      }
      setMe(await api<Me>("/api/v1/me"));
    } catch (e) {
      setError(e);
      setMe(null);
    } finally {
      setLoading(false);
    }
  }, [getToken]);

  useEffect(() => {
    configureClient({
      getToken,
      onUnauthorized: () => {
        if (!signingOut.current) clear();
      },
    });
    void refresh();
  }, [getToken, refresh, clear]);

  // Resolve the active organisation: the stored choice if still a membership, otherwise the first.
  const membership = useMemo(() => {
    if (!me || me.memberships.length === 0) return null;
    return me.memberships.find((m) => m.org_id === orgId) ?? me.memberships[0];
  }, [me, orgId]);

  useEffect(() => {
    setActiveOrg(membership?.org_id ?? null);
  }, [membership]);

  const value = useMemo<AuthState>(() => {
    const roles = membership?.roles ?? [];
    const hasRole = (...r: Role[]) => r.some((x) => roles.includes(x));
    return {
      me,
      loading,
      error,
      membership,
      roles,
      hasRole,
      isStaff: hasRole("analyst", "reviewer", "admin"),
      selectOrg: (id) => {
        sessionStorage.setItem(ORG_KEY, id);
        setActiveOrg(id);
        setOrgId(id);
      },
      signInDev: async (token) => {
        sessionStorage.setItem(DEV_TOKEN_KEY, token);
        await refresh();
      },
      signInPassword: async (email, password) => {
        const { error: e } = await (await supabase()).auth.signInWithPassword({ email, password });
        if (e) {
          if (e.code === "email_not_confirmed")
            throw new UserError("Confirm your email first: open the link we sent you, then sign in. No email? Resend it below.", "email_not_confirmed");
          if (e.status === 429) throw new UserError("Too many sign-in attempts. Wait a few minutes and try again.");
          throw new UserError("Sign-in failed. Check your email and password.");
        }
        await refresh();
      },
      requestPasswordReset: async (email) => {
        const { error: e } = await (await supabase()).auth.resetPasswordForEmail(email, {
          redirectTo: `${window.location.origin}/reset-password`,
        });
        // Rate limits are the only error worth surfacing; never reveal whether the address has an account.
        if (e && e.status === 429) throw new UserError("Too many emails were sent recently. Wait up to an hour and try again.");
      },
      signUp: async ({ fullName, email, password, role, message }) => {
        const { data, error: e } = await (await supabase()).auth.signUp({
          email,
          password,
          // The requested role travels in user metadata; after the first sign-in it becomes an access request
          // that an administrator approves. Metadata grants nothing by itself: roles live in the database.
          options: {
            data: { full_name: fullName, requested_role: role, request_message: message ?? "" },
            emailRedirectTo: `${window.location.origin}/login`,
          },
        });
        if (e) {
          if (e.status === 429)
            throw new UserError(
              "Too many emails were sent in the last hour. If a confirmation email already arrived, use its link; otherwise wait and try again.",
            );
          if (e.code === "user_already_exists") throw new UserError("An account with this email already exists. Sign in instead.");
          if (e.code === "weak_password") throw new UserError("Choose a stronger password (at least 8 characters).");
          throw new UserError(e.message || "The account could not be created.");
        }
        // With email confirmation on, Supabase answers a sign-up for an existing confirmed address with an
        // empty identity list instead of an error.
        if (data.user && data.user.identities?.length === 0)
          throw new UserError("An account with this email already exists. Sign in, or use Forgot password.");
        if (data.session) {
          await refresh();
          return "signed_in";
        }
        return "confirm_email";
      },
      resendConfirmation: async (email) => {
        const { error: e } = await (await supabase()).auth.resend({
          type: "signup",
          email,
          options: { emailRedirectTo: `${window.location.origin}/login` },
        });
        if (e) {
          if (e.status === 429) throw new UserError("An email was sent very recently. Wait a few minutes (up to an hour) before asking again.");
          throw new UserError(e.message || "The confirmation email could not be sent.");
        }
      },
      signOut: async () => {
        signingOut.current = true;
        try {
          if (supabaseConfigured) await (await supabase()).auth.signOut();
        } finally {
          clear();
          signingOut.current = false;
        }
      },
      refresh,
    };
  }, [me, loading, error, membership, refresh, clear]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth(): AuthState {
  const v = useContext(Ctx);
  if (!v) throw new Error("useAuth outside AuthProvider");
  return v;
}

/** Supabase client for pages that need the session itself (password recovery, sign-up metadata). */
export async function recoveryClient(): Promise<SupabaseClient> {
  return supabase();
}

/** What the person asked for at sign-up (Supabase user metadata), used to file their access request. */
export async function signUpIntent(): Promise<{ role: AccessRole | null; message: string }> {
  if (!supabaseConfigured) return { role: null, message: "" };
  const { data } = await (await supabase()).auth.getSession();
  const meta = (data.session?.user.user_metadata ?? {}) as Record<string, unknown>;
  const role = meta.requested_role;
  return {
    role: role === "farmer" || role === "analyst" || role === "reviewer" ? role : null,
    message: typeof meta.request_message === "string" ? meta.request_message : "",
  };
}
