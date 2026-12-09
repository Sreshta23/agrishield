import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, fmtDate } from "../api/client";
import type { Job, Page } from "../api/types";
import { Card, Empty, ErrorBanner, Loading, Pager, PageHeader } from "../components/ui";

export function JobsPage() {
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState("");
  const q = useQuery({
    queryKey: ["jobs-all", page, status],
    queryFn: () => api<Page<Job>>(`/api/v1/jobs?page=${page}&page_size=25${status ? `&status=${status}` : ""}`),
    refetchInterval: 10_000,
  });
  return (
    <>
      <PageHeader title="Processing jobs" description="Satellite assessments run in the background. This list refreshes every 10 seconds." />
      <Card>
        <label className="mb-3 block text-sm">
          Status{" "}
          <select className="ml-2 rounded-[10px] border border-sage-300 bg-white px-2.5 py-1.5 text-sm" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
            <option value="">All</option>
            {["queued", "running", "succeeded", "failed", "cancelled"].map((s) => <option key={s}>{s}</option>)}
          </select>
        </label>
        {q.isLoading && <Loading />}
        <ErrorBanner error={q.error} />
        {q.data?.items.length === 0 && <Empty>No jobs.</Empty>}
        {q.data && q.data.items.length > 0 && (
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Jobs</caption>
            <thead>
              <tr className="border-b border-sage-200 text-xs text-sage-500">
                <th scope="col" className="py-2.5 pr-3 font-medium">Status</th>
                <th scope="col" className="py-2.5 pr-3 font-medium">Stage</th>
                <th scope="col" className="py-2.5 pr-3 font-medium">Attempts</th>
                <th scope="col" className="py-2.5 pr-3 font-medium">Error</th>
                <th scope="col" className="py-2.5 pr-3 font-medium">Created</th>
                <th scope="col" className="py-2.5 pr-3 font-medium">Claim</th>
              </tr>
            </thead>
            <tbody>
              {q.data.items.map((j) => (
                <tr key={j.id} className="border-b border-sage-100 last:border-0 hover:bg-sage-50/70">
                  <td className="py-2 font-medium">{j.status}</td>
                  <td>{j.progress_stage ?? "—"}</td>
                  <td>{j.attempts}/{j.max_attempts}</td>
                  <td>{j.error_code ?? "—"}</td>
                  <td>{fmtDate(j.created_at)}</td>
                  <td>{j.claim_id && <Link className="underline" to={`/claims/${j.claim_id}`}>Open</Link>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {q.data && <Pager page={page} pageSize={q.data.page_size} total={q.data.total} onPage={setPage} />}
      </Card>
    </>
  );
}
