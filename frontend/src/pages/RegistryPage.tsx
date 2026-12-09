import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { DisasterEvent, Farmer, Page } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { Button, Card, ErrorBanner, FieldLabel, inputCls, PageHeader } from "../components/ui";

// Staff registry: disaster events (created by analysts) and farmer records (analysts/admins).
// Buttons are hidden for other roles for clarity only; the API enforces these permissions.
export function RegistryPage() {
  return (
    <>
      <PageHeader title="Registry" description="Disaster events that claims refer to, and the farmers they belong to." />
      <Events />
      <Farmers />
    </>
  );
}

function Events() {
  const { hasRole } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["events"], queryFn: () => api<Page<DisasterEvent>>("/api/v1/events?page_size=100") });
  const [f, setF] = useState({ event_type: "flood", name: "", started_on: "", ended_on: "", region_description: "", source: "" });
  const create = useMutation({
    mutationFn: () =>
      api<DisasterEvent>("/api/v1/events", {
        body: { ...f, ended_on: f.ended_on || null, region_description: f.region_description || null, source: f.source || null },
      }),
    onSuccess: () => {
      setF({ event_type: "flood", name: "", started_on: "", ended_on: "", region_description: "", source: "" });
      void qc.invalidateQueries({ queryKey: ["events"] });
    },
  });
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    create.mutate();
  };
  return (
    <Card title="Disaster events">
      <ErrorBanner error={q.error} />
      <ul className="mb-4 divide-y text-sm">
        {q.data?.items.map((ev) => (
          <li key={ev.id} className="py-1">
            <span className="font-medium">{ev.name}</span> · {ev.event_type} · {ev.started_on} – {ev.ended_on ?? "ongoing"} · {ev.status}
          </li>
        ))}
      </ul>
      {!hasRole("analyst") && <p className="text-sm text-sage-600">Events are registered by analysts.</p>}
      {hasRole("analyst") && (
      <form onSubmit={submit} className="grid gap-2 md:grid-cols-3" aria-label="Register event">
        <FieldLabel label="Type">
          <select className={inputCls} value={f.event_type} onChange={set("event_type")}>
            {["flood", "drought", "hail", "storm", "cyclone", "pest", "fire", "frost", "other"].map((t) => <option key={t}>{t}</option>)}
          </select>
        </FieldLabel>
        <FieldLabel label="Name"><input required maxLength={160} className={inputCls} value={f.name} onChange={set("name")} /></FieldLabel>
        <FieldLabel label="Source (optional)"><input maxLength={160} className={inputCls} value={f.source} onChange={set("source")} /></FieldLabel>
        <FieldLabel label="Started"><input type="date" required className={inputCls} value={f.started_on} onChange={set("started_on")} /></FieldLabel>
        <FieldLabel label="Ended (optional)"><input type="date" className={inputCls} value={f.ended_on} onChange={set("ended_on")} /></FieldLabel>
        <FieldLabel label="Region (optional)"><input maxLength={240} className={inputCls} value={f.region_description} onChange={set("region_description")} /></FieldLabel>
        <div className="md:col-span-3"><ErrorBanner error={create.error} /></div>
        <div><Button type="submit" disabled={create.isPending}>Register event</Button></div>
      </form>
      )}
    </Card>
  );
}

function Farmers() {
  const { hasRole } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["farmers"], queryFn: () => api<Page<Farmer>>("/api/v1/farmers?page_size=100") });
  const [f, setF] = useState({ external_ref: "", display_name: "", profile_id: "" });
  const create = useMutation({
    mutationFn: () =>
      api<Farmer>("/api/v1/farmers", {
        body: { external_ref: f.external_ref, display_name: f.display_name || null, profile_id: f.profile_id || null },
      }),
    onSuccess: () => {
      setF({ external_ref: "", display_name: "", profile_id: "" });
      void qc.invalidateQueries({ queryKey: ["farmers"] });
    },
  });
  return (
    <Card title="Farmers">
      <ErrorBanner error={q.error} />
      <ul className="mb-4 divide-y text-sm">
        {q.data?.items.map((x) => (
          <li key={x.id} className="py-1">
            <span className="font-medium">{x.external_ref}</span> {x.display_name && `– ${x.display_name}`} ·{" "}
            {x.profile_linked ? "linked to a login" : "no login"}
          </li>
        ))}
      </ul>
      {hasRole("analyst", "admin") && (
      <form
        className="grid gap-2 md:grid-cols-3"
        aria-label="Register farmer"
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate();
        }}
      >
        <FieldLabel label="External reference" hint="Insurer's farmer/policy-holder ID (letters, digits, . _ / -).">
          <input required maxLength={64} pattern="[A-Za-z0-9][A-Za-z0-9._/\-]*" className={inputCls} value={f.external_ref} onChange={(e) => setF({ ...f, external_ref: e.target.value })} />
        </FieldLabel>
        <FieldLabel label="Display name (optional)">
          <input maxLength={120} className={inputCls} value={f.display_name} onChange={(e) => setF({ ...f, display_name: e.target.value })} />
        </FieldLabel>
        <FieldLabel label="Login profile ID (optional)">
          <input className={inputCls} value={f.profile_id} onChange={(e) => setF({ ...f, profile_id: e.target.value })} />
        </FieldLabel>
        <div className="md:col-span-3"><ErrorBanner error={create.error} /></div>
        <div><Button type="submit" disabled={create.isPending}>Register farmer</Button></div>
      </form>
      )}
    </Card>
  );
}

