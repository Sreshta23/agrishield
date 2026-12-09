import { lazy, Suspense, type ReactNode } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { ApiError } from "./api/client";
import type { Role } from "./api/types";
import { useAuth } from "./auth/AuthContext";
import { Layout } from "./components/Layout";
import { Button, ErrorBanner, Loading } from "./components/ui";
import { ClaimsPage } from "./pages/ClaimsPage";
import { LoginPage } from "./pages/LoginPage";
import { ResetPasswordPage } from "./pages/ResetPasswordPage";
import { AccessPendingPage } from "./pages/AccessPendingPage";

// Map-heavy and staff-only pages load on demand (keeps Leaflet out of the initial bundle).
const ClaimDetailPage = lazy(() => import("./pages/ClaimDetailPage").then((m) => ({ default: m.ClaimDetailPage })));
const FieldsPage = lazy(() => import("./pages/FieldsPage").then((m) => ({ default: m.FieldsPage })));
const JobsPage = lazy(() => import("./pages/JobsPage").then((m) => ({ default: m.JobsPage })));
const RegistryPage = lazy(() => import("./pages/RegistryPage").then((m) => ({ default: m.RegistryPage })));
const AdminPage = lazy(() => import("./pages/AdminPage").then((m) => ({ default: m.AdminPage })));

function RequireRole({ roles, children }: { roles: Role[]; children: ReactNode }) {
  const { hasRole } = useAuth();
  // UX only: the API enforces every permission regardless of what the UI shows.
  if (!hasRole(...roles)) return <p role="alert">You do not have access to this page.</p>;
  return <>{children}</>;
}

export function App() {
  const { me, loading, error, membership, signOut, refresh } = useAuth();
  // The emailed recovery link lands here; it must work whether or not someone is signed in.
  if (window.location.pathname === "/reset-password") return <ResetPasswordPage />;
  if (loading) return <Loading label="Signing in…" />;
  if (!me) {
    if (error instanceof ApiError && error.status !== 401)
      return (
        <main className="mx-auto mt-12 max-w-lg p-4">
          <ErrorBanner error={error} onRetry={() => void refresh()} />
          <Button variant="secondary" onClick={() => void signOut()}>Sign out</Button>
        </main>
      );
    return <LoginPage />;
  }
  if (me.status !== "active" || !membership) return <AccessPendingPage />;
  return (
    <Suspense fallback={<Loading />}>
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Navigate to="/claims" replace />} />
        <Route path="/login" element={<Navigate to="/claims" replace />} />
        <Route path="/claims" element={<ClaimsPage />} />
        <Route path="/claims/:claimId" element={<ClaimDetailPage />} />
        <Route path="/fields" element={<FieldsPage />} />
        <Route path="/jobs" element={<RequireRole roles={["analyst", "reviewer", "admin"]}><JobsPage /></RequireRole>} />
        <Route path="/registry" element={<RequireRole roles={["analyst", "reviewer", "admin"]}><RegistryPage /></RequireRole>} />
        <Route path="/admin" element={<RequireRole roles={["admin"]}><AdminPage /></RequireRole>} />
        <Route path="*" element={<p>Page not found.</p>} />
      </Route>
    </Routes>
    </Suspense>
  );
}
