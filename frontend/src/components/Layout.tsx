import type { ReactNode } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import type { Role } from "../api/types";
import { Brand } from "./ui";

const icon = (d: ReactNode) => (
  <svg width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
    {d}
  </svg>
);

const ICONS: Record<string, ReactNode> = {
  "/claims": icon(
    <>
      <path d="M5 2.75h7l3 3v11.5H5z" />
      <path d="M12 2.75v3h3M7.75 10h4.5M7.75 13h4.5" />
    </>,
  ),
  "/fields": icon(
    <>
      <path d="M3 5.5 8 3l4 2 5-2.25v11.75L12 16.75l-4-2-5 2.5z" />
      <path d="M8 3v11.75M12 5v11.75" />
    </>,
  ),
  "/jobs": icon(
    <>
      <circle cx="10" cy="10" r="2.25" />
      <path d="M10 2.5v2M10 15.5v2M2.5 10h2M15.5 10h2M4.7 4.7l1.4 1.4M13.9 13.9l1.4 1.4M4.7 15.3l1.4-1.4M13.9 6.1l1.4-1.4" />
    </>,
  ),
  "/registry": icon(
    <>
      <path d="M3.5 4.5h13v12h-13z" />
      <path d="M3.5 8h13M7 2.5v4M13 2.5v4" />
    </>,
  ),
  "/admin": icon(
    <>
      <path d="M10 2.5 16 5v4.5c0 3.75-2.6 6.6-6 8-3.4-1.4-6-4.25-6-8V5z" />
      <path d="m7.5 10 1.75 1.75L12.75 8" />
    </>,
  ),
};

const NAV: { to: string; label: string; roles?: Role[] }[] = [
  { to: "/claims", label: "Claims" },
  { to: "/fields", label: "Fields" },
  { to: "/jobs", label: "Jobs", roles: ["analyst", "reviewer", "admin"] },
  { to: "/registry", label: "Registry", roles: ["analyst", "reviewer", "admin"] },
  { to: "/admin", label: "Administration", roles: ["admin"] },
];

function roleText(roles: string[]) {
  const t = roles.join(", ");
  return t ? t[0].toUpperCase() + t.slice(1) : "";
}

function initials(name: string | null | undefined) {
  if (!name) return "?";
  const parts = name.trim().split(/\s+/);
  return ((parts[0]?.[0] ?? "") + (parts.length > 1 ? (parts[parts.length - 1]?.[0] ?? "") : "")).toUpperCase();
}

export function Layout() {
  const { me, membership, roles, hasRole, selectOrg, signOut } = useAuth();
  return (
    <div className="min-h-screen lg:grid lg:grid-cols-[260px_minmax(0,1fr)]">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-[1000] focus:rounded-lg focus:bg-white focus:p-2">
        Skip to content
      </a>
      <aside className="flex flex-col border-b border-sage-200 bg-white lg:sticky lg:top-0 lg:h-screen lg:border-b-0 lg:border-r">
        <div className="flex items-center justify-between px-5 py-4 lg:py-6">
          <Brand />
        </div>
        <nav aria-label="Main" className="flex gap-1 overflow-x-auto px-3 pb-3 lg:flex-col lg:overflow-visible lg:pb-0">
          {NAV.filter((n) => !n.roles || hasRole(...n.roles)).map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              className={({ isActive }) =>
                `group flex shrink-0 items-center gap-3 rounded-[10px] px-3 py-2 text-sm transition-colors ${
                  isActive ? "bg-paddy-50 font-semibold text-paddy-900" : "font-medium text-sage-600 hover:bg-sage-50 hover:text-sage-950"
                }`
              }
            >
              {({ isActive }) => (
                <>
                  <span className={isActive ? "text-paddy-700" : "text-sage-400 group-hover:text-sage-700"}>{ICONS[n.to]}</span>
                  {n.label}
                </>
              )}
            </NavLink>
          ))}
        </nav>
        <div className="mt-auto hidden border-t border-sage-200 p-4 lg:block">
          {me && me.memberships.length > 1 && (
            <label className="mb-3 block">
              <span className="text-xs font-medium text-sage-500">Organisation</span>
              <select
                className="mt-1 block w-full rounded-[10px] border border-sage-300 bg-white px-2.5 py-1.5 text-sm"
                value={membership?.org_id}
                onChange={(e) => selectOrg(e.target.value)}
              >
                {me.memberships.map((m) => (
                  <option key={m.org_id} value={m.org_id}>
                    {m.org_name}
                  </option>
                ))}
              </select>
            </label>
          )}
          <div className="flex items-center gap-3">
            <span aria-hidden className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-paddy-100 text-xs font-bold text-paddy-800">
              {initials(me?.display_name)}
            </span>
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-semibold text-sage-950">{me?.display_name ?? "Signed in"}</p>
              <p className="truncate text-xs text-sage-500" title={membership?.org_name}>
                {roleText(roles)}
                {membership && me && me.memberships.length === 1 ? ` at ${membership.org_name}` : ""}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => void signOut()}
            className="mt-3 w-full rounded-[10px] border border-sage-200 px-3 py-1.5 text-sm font-medium text-sage-700 hover:bg-sage-50 hover:text-sage-950"
          >
            Sign out
          </button>
        </div>
        <div className="flex items-center justify-between gap-3 border-t border-sage-200 px-5 py-2.5 text-sm lg:hidden">
          <span className="truncate text-sage-600">
            {me?.display_name ?? "Signed in"} <span className="text-sage-400">({roleText(roles)})</span>
          </span>
          <button type="button" onClick={() => void signOut()} className="font-medium text-sage-700 hover:text-sage-950">
            Sign out
          </button>
        </div>
      </aside>
      <main id="main" className="min-w-0 px-4 py-6 sm:px-6 lg:px-10 lg:py-9">
        <div className="mx-auto max-w-6xl space-y-6">
          <Outlet />
        </div>
      </main>
    </div>
  );
}
