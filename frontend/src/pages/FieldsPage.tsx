import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, fmtHa } from "../api/client";
import type { Farmer, Field, GeoJSONGeometry, GeometryCheck, Page } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { FieldDrawMap } from "../components/maps";
import { BoundaryFileImport } from "./BoundaryFileImport";
import { Button, Card, Empty, ErrorBanner, FieldLabel, inputCls, Loading, Pager, PageHeader } from "../components/ui";

export function parseBoundary(text: string): { geometry: GeoJSONGeometry | null; error: string | null } {
  if (!text.trim()) return { geometry: null, error: null };
  try {
    const v = JSON.parse(text);
    if (v?.type === "FeatureCollection" && v.features?.length !== 1)
      return { geometry: null, error: "Paste one field at a time (the collection has more or fewer than one feature)." };
    const g = v?.type === "Feature" ? v.geometry : v?.type === "FeatureCollection" ? v.features[0]?.geometry : v;
    if (!g || (g.type !== "Polygon" && g.type !== "MultiPolygon")) return { geometry: null, error: "Expected a GeoJSON Polygon or MultiPolygon." };
    return { geometry: g as GeoJSONGeometry, error: null };
  } catch {
    return { geometry: null, error: "Not valid JSON." };
  }
}

export function FieldsPage() {
  const [page, setPage] = useState(1);
  const q = useQuery({ queryKey: ["fields", page], queryFn: () => api<Page<Field>>(`/api/v1/fields?page=${page}&page_size=25`) });
  const [adding, setAdding] = useState(false);
  const { hasRole } = useAuth();
  return (
    <>
      <PageHeader
        title="Fields"
        description="Field boundaries used for every satellite assessment. Draw them on the map or import a GIS file."
        actions={
          hasRole("farmer", "analyst") && (
            <Button onClick={() => setAdding((v) => !v)} aria-expanded={adding}>
              {adding ? "Close" : "Register field"}
            </Button>
          )
        }
      />
      {adding && <NewField onDone={() => setAdding(false)} />}
      <Card>
        {q.isLoading && <Loading />}
        <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />
        {q.data?.items.length === 0 && <Empty>No fields registered.</Empty>}
        <ul className="divide-y divide-sage-100 text-sm">
          {q.data?.items.map((f) => (
            <li key={f.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-3.5">
              <span aria-hidden className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-paddy-50 text-paddy-700">
                <svg width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round">
                  <path d="M3 6.5 9 3l8 3.5-3 9.5-9.5 1z" />
                </svg>
              </span>
              <span className="min-w-0 flex-1 font-semibold text-sage-950">{f.name}</span>
              <span className="num font-medium text-sage-700">{fmtHa(f.area_m2)}</span>
              <span className={`rounded-full px-2.5 py-0.5 text-xs font-medium ${f.validation_status === "valid" ? "bg-paddy-50 text-paddy-800" : "bg-wheat-100 text-wheat-900"}`}>
                {f.validation_status}
              </span>
              {f.validation_notes.length > 0 && <span className="w-full pl-[52px] text-xs text-sage-500">{f.validation_notes.join("; ")}</span>}
            </li>
          ))}
        </ul>
        {q.data && <Pager page={page} pageSize={q.data.page_size} total={q.data.total} onPage={setPage} />}
      </Card>
    </>
  );
}

function NewField({ onDone }: { onDone: () => void }) {
  const { hasRole } = useAuth();
  const qc = useQueryClient();
  const isStaff = hasRole("analyst"); // analysts register fields on behalf of a selected farmer
  const farmers = useQuery({
    queryKey: ["farmers"],
    queryFn: () => api<Page<Farmer>>("/api/v1/farmers?page_size=100"),
  });
  const [farmerId, setFarmerId] = useState("");
  const [name, setName] = useState("");
  const [drawn, setDrawn] = useState<GeoJSONGeometry | null>(null);
  const [text, setText] = useState("");
  const parsed = parseBoundary(text);
  const boundary = parsed.geometry ?? drawn;
  const effectiveFarmer = farmerId || (!isStaff ? farmers.data?.items[0]?.id ?? "" : "");

  const check = useMutation({ mutationFn: (g: GeoJSONGeometry) => api<GeometryCheck>("/api/v1/fields/validate", { body: { boundary: g } }) });
  const create = useMutation({
    mutationFn: () => api<Field>("/api/v1/fields", { body: { farmer_id: effectiveFarmer, name, boundary } }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["fields"] });
      onDone();
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    create.mutate();
  };
  return (
    <Card title="Register field">
      <ErrorBanner error={farmers.error} />
      <form onSubmit={submit} className="space-y-3">
        {isStaff && (
          <FieldLabel label="Farmer">
            <select required className={inputCls} value={farmerId} onChange={(e) => setFarmerId(e.target.value)}>
              <option value="">Select…</option>
              {farmers.data?.items.map((f) => (
                <option key={f.id} value={f.id}>
                  {f.external_ref} {f.display_name ? `– ${f.display_name}` : ""}
                </option>
              ))}
            </select>
          </FieldLabel>
        )}
        {!isStaff && farmers.data?.items.length === 0 && (
          <p role="alert">Your account is not linked to a farmer record yet. Contact your insurer.</p>
        )}
        <FieldLabel label="Field name">
          <input required maxLength={120} className={inputCls} value={name} onChange={(e) => setName(e.target.value)} />
        </FieldLabel>
        <FieldDrawMap onChange={setDrawn} />
        <BoundaryFileImport onPick={(g) => setText(JSON.stringify(g))} />
        <FieldLabel label="Or paste GeoJSON (WGS84 longitude, latitude)" hint="Pasted GeoJSON takes precedence over the drawn shape.">
          <textarea rows={4} className={`${inputCls} font-mono text-xs`} value={text} onChange={(e) => setText(e.target.value)} aria-invalid={Boolean(parsed.error)} />
        </FieldLabel>
        {parsed.error && <p role="alert" className="text-sm text-red-800">{parsed.error}</p>}
        <div className="flex gap-2">
          <Button variant="secondary" disabled={!boundary || check.isPending} onClick={() => boundary && check.mutate(boundary)}>
            Check boundary
          </Button>
          <Button type="submit" disabled={!boundary || !effectiveFarmer || create.isPending}>
            {create.isPending ? "Saving…" : "Save field"}
          </Button>
        </div>
        {check.data && (
          <div role="status" className={`text-sm ${check.data.valid ? "text-paddy-800" : "text-red-800"}`}>
            {check.data.valid ? `Valid boundary · ${check.data.area_ha?.toFixed(2)} ha (${check.data.area_method})` : "Boundary is not valid."}
            <ul className="ml-5 list-disc">
              {[...check.data.errors, ...check.data.notes].map((n) => <li key={n}>{n}</li>)}
            </ul>
          </div>
        )}
        <ErrorBanner error={check.error ?? create.error} />
      </form>
    </Card>
  );
}
