import { useMemo, useState } from "react";
import { CircleMarker, GeoJSON, ImageOverlay, MapContainer, Polygon, TileLayer, useMapEvents } from "react-leaflet";
import { useQuery } from "@tanstack/react-query";
import type { LatLngBoundsExpression, LatLngTuple } from "leaflet";
import { api } from "../api/client";
import type { GeoJSONGeometry, Layer, SignedUrl } from "../api/types";
import { Button } from "./ui";

// Basemap tiles come from OpenStreetMap's public servers, which are for light development use only.
// Production must use a client-approved tile provider (docs/18_deployment_and_handoff.md).
const TILE_URL = (import.meta.env.VITE_MAP_TILE_URL as string | undefined) ?? "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
// The page sends no Referer (index.html), but the OSM tile policy rejects tile requests without one (403
// "Access blocked"). Tiles alone send the origin only (no path, so no claim IDs leave the app).
const TILE_REFERRER_POLICY = "strict-origin-when-cross-origin";

export function boundsOf(geom: GeoJSONGeometry): LatLngBoundsExpression | null {
  const pts: number[][] = [];
  const walk = (c: unknown) => {
    if (Array.isArray(c) && typeof c[0] === "number") pts.push(c as number[]);
    else if (Array.isArray(c)) c.forEach(walk);
  };
  walk(geom.coordinates);
  if (pts.length === 0) return null;
  const lats = pts.map((p) => p[1]);
  const lngs = pts.map((p) => p[0]);
  return [
    [Math.min(...lats), Math.min(...lngs)],
    [Math.max(...lats), Math.max(...lngs)],
  ];
}

/** Closed GeoJSON polygon ring ([lng, lat]) from clicked vertices ([lat, lng]). */
export function polygonFromVertices(vertices: LatLngTuple[]): GeoJSONGeometry | null {
  if (vertices.length < 3) return null;
  const ring = vertices.map(([lat, lng]) => [Number(lng.toFixed(7)), Number(lat.toFixed(7))]);
  ring.push(ring[0]);
  return { type: "Polygon", coordinates: [ring] };
}

function ClickCapture({ onClick }: { onClick: (p: LatLngTuple) => void }) {
  useMapEvents({ click: (e) => onClick([e.latlng.lat, e.latlng.lng]) });
  return null;
}

export function FieldDrawMap({ onChange, existing }: { onChange: (g: GeoJSONGeometry | null) => void; existing?: GeoJSONGeometry | null }) {
  const [vertices, setVertices] = useState<LatLngTuple[]>([]);
  const update = (v: LatLngTuple[]) => {
    setVertices(v);
    onChange(polygonFromVertices(v));
  };
  const initial = existing ? boundsOf(existing) : null;
  return (
    <div>
      <p id="draw-help" className="mb-1 text-sm text-sage-700">
        Click the map to add boundary corners in order (at least 3). Keyboard users can paste GeoJSON below instead.
      </p>
      <div className="h-96 overflow-hidden rounded-2xl border border-sage-200 shadow-soft" aria-describedby="draw-help">
        <MapContainer
          center={[20.5, 78.9]}
          zoom={5}
          bounds={initial ?? undefined}
          className="h-full w-full"
          scrollWheelZoom
        >
          <TileLayer url={TILE_URL} attribution={ATTRIBUTION} referrerPolicy={TILE_REFERRER_POLICY} />
          <ClickCapture onClick={(p) => update([...vertices, p])} />
          {existing && <GeoJSON data={existing as never} style={{ color: "#57534e", weight: 2, dashArray: "4" }} />}
          {vertices.length >= 3 && <Polygon positions={vertices} pathOptions={{ color: "#1c5c38" }} />}
          {vertices.map((v, i) => (
            <CircleMarker key={i} center={v} radius={4} pathOptions={{ color: "#1c5c38" }} />
          ))}
        </MapContainer>
      </div>
      <div className="mt-2 flex gap-2">
        <Button variant="secondary" disabled={vertices.length === 0} onClick={() => update(vertices.slice(0, -1))}>
          Undo point
        </Button>
        <Button variant="secondary" disabled={vertices.length === 0} onClick={() => update([])}>
          Clear
        </Button>
        <span className="self-center text-sm text-sage-600">{vertices.length} point(s)</span>
      </div>
    </div>
  );
}

const LEGEND: Record<string, { label: string; swatches: [string, string][] }> = {
  "damage_mask.png": {
    label: "Model damage mask (decision support, not a decision)",
    swatches: [
      ["#d01c8b", "Flagged as likely damaged"],
      ["repeating-linear-gradient(45deg,#505050 0 2px,transparent 2px 4px)", "Inside field, no valid observation (cloud/shadow/no data)"],
      ["transparent", "Observed, not flagged (no colour)"],
    ],
  },
  "ai_preview_mask.png": {
    label: "EXPERIMENTAL AI layer (unvalidated model, comparison only, not evidence)",
    swatches: [
      ["#e66101", "Flagged by the experimental AI model"],
      ["repeating-linear-gradient(45deg,#505050 0 2px,transparent 2px 4px)", "Inside field, no valid observation (cloud/shadow/no data)"],
      ["transparent", "Observed, not flagged (no colour)"],
    ],
  },
  "pre_ndvi.png": {
    label: "Vegetation index (NDVI) before the event",
    swatches: [["#8c510a", "Low (≤ -0.1)"], ["#f6e8c3", ""], ["#5ab4ac", ""], ["#01665e", "High (≥ 0.8)"]],
  },
  "post_ndvi.png": {
    label: "Vegetation index (NDVI) after the event",
    swatches: [["#8c510a", "Low (≤ -0.1)"], ["#f6e8c3", ""], ["#5ab4ac", ""], ["#01665e", "High (≥ 0.8)"]],
  },
};

function useLayerUrl(layer: Layer | null) {
  return useQuery({
    queryKey: ["layer-url", layer?.artifact_id],
    enabled: Boolean(layer),
    staleTime: 240_000, // signed URLs live 300 s; refetch before expiry
    queryFn: () => api<SignedUrl>(`/api/v1/artifacts/${layer!.artifact_id}/download-url`, { method: "POST" }),
  });
}

/** Damage zones traced with OpenCV (GeoJSON artifact), fetched through a short-lived signed URL. */
function useZones(artifactId: string | undefined, enabled: boolean) {
  return useQuery({
    queryKey: ["zones", artifactId],
    enabled: Boolean(artifactId) && enabled,
    staleTime: Infinity, // the artifact is immutable
    queryFn: async () => {
      const link = await api<SignedUrl>(`/api/v1/artifacts/${artifactId}/download-url`, { method: "POST" });
      const res = await fetch(link.url, { credentials: "omit" });
      if (!res.ok) throw new Error("zones unavailable");
      return (await res.json()) as { type: "FeatureCollection"; features: { properties: { zone: number; area_ha: number } }[] };
    },
  });
}

export function EvidenceMap({ boundary, layers, zonesArtifactId }: { boundary: GeoJSONGeometry; layers: Layer[]; zonesArtifactId?: string }) {
  const [showZones, setShowZones] = useState(false);
  const zones = useZones(zonesArtifactId, showZones);
  const [active, setActive] = useState<string>(layers.find((l) => l.name === "damage_mask.png")?.name ?? layers[0]?.name ?? "");
  const [opacity, setOpacity] = useState(0.7);
  const layer = layers.find((l) => l.name === active) ?? null;
  const url = useLayerUrl(layer);
  const fieldBounds = useMemo(() => boundsOf(boundary), [boundary]);
  const legend = layer ? LEGEND[layer.name] : undefined;
  return (
    <div>
      <fieldset className="mb-3 flex flex-wrap items-center gap-1.5 text-[0.8125rem]">
        <legend className="mb-2 text-xs font-medium text-sage-500">Map layer</legend>
        {layers.map((l) => (
          <label
            key={l.name}
            className="cursor-pointer rounded-full border border-sage-200 bg-white px-3 py-1 font-medium text-sage-700 transition-colors hover:border-sage-400 focus-within:ring-2 focus-within:ring-paddy-300 has-[:checked]:border-sage-950 has-[:checked]:bg-sage-950 has-[:checked]:text-white"
          >
            <input className="sr-only" type="radio" name="layer" value={l.name} checked={active === l.name} onChange={() => setActive(l.name)} />
            {l.description || l.name}
          </label>
        ))}
        {zonesArtifactId && (
          <label className="flex cursor-pointer items-center gap-1.5 rounded-full border border-yellow-300 bg-yellow-50 px-3 py-1 font-medium text-yellow-900 focus-within:ring-2 focus-within:ring-paddy-300">
            <input type="checkbox" className="accent-yellow-500" checked={showZones} onChange={(e) => setShowZones(e.target.checked)} />
            Damage zones (outlines)
          </label>
        )}
        <label className="ml-auto flex items-center gap-2 text-xs font-medium text-sage-600">
          Opacity
          <input
            type="range"
            min={0}
            max={1}
            step={0.1}
            value={opacity}
            onChange={(e) => setOpacity(Number(e.target.value))}
            aria-label="Layer opacity"
            className="accent-paddy-700"
          />
        </label>
      </fieldset>
      <div className="h-[28rem] overflow-hidden rounded-2xl border border-sage-200 shadow-soft">
        {fieldBounds && (
          <MapContainer bounds={fieldBounds} className="h-full w-full" scrollWheelZoom>
            <TileLayer url={TILE_URL} attribution={ATTRIBUTION} referrerPolicy={TILE_REFERRER_POLICY} />
            {layer && url.data && layer.bounds.length === 2 && (
              <ImageOverlay url={url.data.url} bounds={layer.bounds as LatLngBoundsExpression} opacity={opacity} />
            )}
            <GeoJSON data={boundary as never} style={{ color: "#14261c", weight: 2.5, fill: false }} />
            {showZones && zones.data && (
              <GeoJSON
                key={zonesArtifactId}
                data={zones.data as never}
                style={{ color: "#facc15", weight: 2, fillOpacity: 0.1 }}
                onEachFeature={(f, l) => {
                  const p = (f as { properties: { zone: number; area_ha: number } }).properties;
                  l.bindTooltip(`Zone ${p.zone}: ${p.area_ha.toFixed(2)} ha`);
                }}
              />
            )}
          </MapContainer>
        )}
      </div>
      {zones.isError && <p role="alert" className="text-sm text-red-800">Damage zones could not be loaded.</p>}
      {url.isError && <p role="alert" className="text-sm text-red-800">The layer could not be loaded. Try selecting it again.</p>}
      {legend && (
        <div className="mt-3 rounded-xl bg-sage-50 p-3.5 text-sm" aria-label="Map legend">
          <p className="font-medium">{legend.label}</p>
          <ul className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1.5 text-sage-700">
            {legend.swatches.map(([color, label], i) => (
              <li key={i} className="flex items-center gap-1">
                <span aria-hidden className="inline-block h-3 w-3 rounded-sm border border-sage-300" style={{ background: color }} />
                {label}
              </li>
            ))}
          </ul>
          <p className="mt-2 text-xs text-sage-500">Field boundary outlined in dark green. Pixels are 10 m; edges are approximate.</p>
        </div>
      )}
    </div>
  );
}
