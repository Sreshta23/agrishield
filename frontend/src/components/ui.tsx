import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { ApiError, friendlyMessage } from "../api/client";
import type { ClaimStatus, Severity } from "../api/types";

/** The AgriShield mark: a 3×3 patch of fields seen from orbit, one parcel damaged. */
export function BrandMark({ size = 28 }: { size?: number }) {
  const cells = ["#1c5c38", "#2e8d53", "#4ca96f", "#2e8d53", "#c08a2c", "#1c5c38", "#4ca96f", "#1c5c38", "#c0392b"];
  return (
    <svg width={size} height={size} viewBox="0 0 28 28" aria-hidden className="shrink-0">
      {cells.map((c, i) => (
        <rect key={i} x={(i % 3) * 9.5} y={Math.floor(i / 3) * 9.5} width="8.5" height="8.5" rx="2" fill={c} />
      ))}
    </svg>
  );
}

export function Brand({ tone = "dark" }: { tone?: "dark" | "light" }) {
  return (
    <span className="flex items-center gap-2.5">
      <BrandMark />
      <span className={`text-[1.05rem] font-bold tracking-tight ${tone === "dark" ? "text-sage-950" : "text-white"}`}>
        AgriShield <span className={tone === "dark" ? "text-paddy-600" : "text-paddy-200"}>AI</span>
      </span>
    </span>
  );
}

export function PageHeader({
  title,
  description,
  actions,
  back,
  meta,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  back?: { to: string; label: string };
  meta?: ReactNode;
}) {
  return (
    <header className="space-y-3">
      {back && (
        <Link to={back.to} className="inline-flex items-center gap-1.5 text-sm font-medium text-sage-600 hover:text-sage-950">
          <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden fill="none" stroke="currentColor" strokeWidth="1.6">
            <path d="M10 3.5 5.5 8l4.5 4.5" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          {back.label}
        </Link>
      )}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0 space-y-1.5">
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-[1.75rem] font-semibold leading-tight tracking-tight text-sage-950">{title}</h1>
            {meta}
          </div>
          {description && <p className="max-w-2xl text-[0.95rem] text-sage-600">{description}</p>}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
    </header>
  );
}

export function Card({
  title,
  description,
  children,
  actions,
}: {
  title?: string;
  description?: ReactNode;
  children: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <section className="rounded-2xl border border-sage-200 bg-white p-5 shadow-soft md:p-6" aria-label={title}>
      {(title || actions) && (
        <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-0.5">
            {title && <h2 className="text-[1.05rem] font-semibold tracking-tight text-sage-950">{title}</h2>}
            {description && <p className="text-sm text-sage-600">{description}</p>}
          </div>
          {actions}
        </div>
      )}
      {children}
    </section>
  );
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <p role="status" aria-live="polite" className="flex items-center gap-2.5 py-4 text-sm text-sage-600">
      <span aria-hidden className="h-4 w-4 rounded-full border-2 border-sage-200 border-t-paddy-600 motion-safe:animate-spin" />
      {label}
    </p>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return (
    <p className="rounded-xl border border-dashed border-sage-300 bg-sage-50/60 px-4 py-6 text-center text-sm text-sage-600">
      {children}
    </p>
  );
}

export function ErrorBanner({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  if (!error) return null;
  const requestId = error instanceof ApiError ? error.requestId : null;
  return (
    <div role="alert" className="my-2 flex gap-3 rounded-xl border border-red-200 bg-red-50 p-3.5 text-sm text-red-900">
      <svg width="18" height="18" viewBox="0 0 20 20" aria-hidden className="mt-0.5 shrink-0 text-red-600" fill="currentColor">
        <path d="M10 2a8 8 0 1 0 0 16 8 8 0 0 0 0-16Zm-.75 4h1.5v5.5h-1.5V6Zm.75 9a1 1 0 1 1 0-2 1 1 0 0 1 0 2Z" />
      </svg>
      <div>
        <p className="font-medium">{friendlyMessage(error)}</p>
        {requestId && <p className="mt-1 text-xs text-red-800">Reference: {requestId}</p>}
        {onRetry && (
          <button
            type="button"
            onClick={onRetry}
            className="mt-2 rounded-lg border border-red-300 bg-white px-2.5 py-1 text-xs font-medium hover:bg-red-100"
          >
            Retry
          </button>
        )}
      </div>
    </div>
  );
}

const STATUS_STYLE: Record<ClaimStatus, { pill: string; dot: string }> = {
  draft: { pill: "bg-sage-100 text-sage-700", dot: "bg-sage-400" },
  submitted: { pill: "bg-white text-sage-900 ring-1 ring-inset ring-sage-300", dot: "bg-paddy-500" },
  under_review: { pill: "bg-wheat-100 text-wheat-900", dot: "bg-wheat-500" },
  returned: { pill: "bg-orange-50 text-orange-900", dot: "bg-orange-500" },
  approved: { pill: "bg-paddy-700 text-white", dot: "bg-paddy-200" },
  rejected: { pill: "bg-red-50 text-red-800", dot: "bg-red-600" },
  withdrawn: { pill: "bg-sage-100 text-sage-500", dot: "bg-sage-300" },
};

export function StatusBadge({ status }: { status: ClaimStatus }) {
  const s = STATUS_STYLE[status];
  return (
    <span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-medium ${s.pill}`}>
      <span aria-hidden className={`h-1.5 w-1.5 rounded-full ${s.dot}`} />
      {status.replace("_", " ")}
    </span>
  );
}

export function SeverityBadge({ severity }: { severity: Severity }) {
  const style: Record<Severity, string> = {
    none: "bg-paddy-50 text-paddy-800",
    low: "bg-wheat-100 text-wheat-900",
    moderate: "bg-orange-100 text-orange-900",
    high: "bg-red-100 text-red-800",
    severe: "bg-red-700 text-white",
  };
  return <span className={`inline-flex rounded-full px-2.5 py-0.5 text-xs font-semibold ${style[severity]}`}>{severity}</span>;
}

export function Button({
  children,
  variant = "primary",
  ...rest
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "danger" | "ghost" }) {
  const styles = {
    primary: "bg-paddy-700 text-white shadow-soft hover:bg-paddy-800 disabled:bg-sage-300 disabled:text-white",
    secondary: "border border-sage-300 bg-white text-sage-900 shadow-soft hover:border-sage-400 hover:bg-sage-50 disabled:text-sage-400",
    danger: "bg-red-700 text-white shadow-soft hover:bg-red-800 disabled:bg-sage-300",
    ghost: "text-sage-700 hover:bg-sage-100 hover:text-sage-950 disabled:text-sage-400",
  };
  return (
    <button
      type="button"
      {...rest}
      className={`inline-flex items-center justify-center gap-1.5 rounded-[10px] px-3.5 py-2 text-sm font-medium transition-colors disabled:cursor-not-allowed ${styles[variant]} ${rest.className ?? ""}`}
    >
      {children}
    </button>
  );
}

export function FieldLabel({ label, children, hint }: { label: string; children: ReactNode; hint?: string }) {
  return (
    <label className="block text-sm">
      <span className="text-[0.8125rem] font-medium text-sage-800">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-xs text-sage-500">{hint}</span>}
    </label>
  );
}

export const inputCls =
  "mt-1.5 block w-full rounded-[10px] border border-sage-300 bg-white px-3 py-2 text-sm text-sage-950 shadow-soft placeholder:text-sage-400 transition focus:border-paddy-600 focus:ring-4 focus:ring-paddy-100 focus:outline-none disabled:bg-sage-50";

export function Pager({ page, pageSize, total, onPage }: { page: number; pageSize: number; total: number; onPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  if (pages <= 1) return null;
  return (
    <nav aria-label="Pagination" className="mt-4 flex items-center justify-between gap-2 border-t border-sage-200 pt-4 text-sm">
      <span className="num text-sage-600">
        Page {page} of {pages}
      </span>
      <div className="flex gap-2">
        <Button variant="secondary" disabled={page <= 1} onClick={() => onPage(page - 1)}>
          Previous
        </Button>
        <Button variant="secondary" disabled={page >= pages} onClick={() => onPage(page + 1)}>
          Next
        </Button>
      </div>
    </nav>
  );
}

export function newIdempotencyKey(prefix: string): string {
  return `${prefix}-${crypto.randomUUID()}`;
}
