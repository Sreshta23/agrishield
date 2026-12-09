import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import type { BoundaryImport, GeoJSONGeometry } from "../api/types";
import { Button, ErrorBanner, FieldLabel, inputCls } from "../components/ui";

const ACCEPT = ".zip,.geojson,.json,.kml,.gpkg";

/** Read parcel outlines from a GIS file (server-side GeoPandas) and let the user pick one. Nothing is saved here. */
export function BoundaryFileImport({ onPick }: { onPick: (g: GeoJSONGeometry) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [picked, setPicked] = useState<number | null>(null);
  const read = useMutation({
    mutationFn: (f: File) => {
      const form = new FormData();
      form.append("file", f);
      return api<BoundaryImport>("/api/v1/fields/import-boundary", { method: "POST", form });
    },
    onSuccess: () => setPicked(null),
  });
  const data = read.data;
  return (
    <div className="rounded-xl border border-sage-200 p-3">
      <FieldLabel
        label="Or import from a GIS file"
        hint="Zipped Shapefile (with .prj), KML, GeoPackage or GeoJSON, up to 20 MB. Any coordinate system; it is converted to WGS84."
      >
        <input type="file" accept={ACCEPT} className={inputCls} onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
      </FieldLabel>
      <Button variant="secondary" disabled={!file || read.isPending} onClick={() => file && read.mutate(file)}>
        {read.isPending ? "Reading…" : "Read file"}
      </Button>
      <ErrorBanner error={read.error} />
      {data && (
        <div className="mt-2 text-sm" role="status">
          <p>
            {data.source_format} in {data.source_crs}: {data.polygon_count} polygon(s) of {data.feature_count} feature(s)
            {data.truncated && " (first 50 shown)"} · read with {data.reader}
          </p>
          <ul className="mt-1 max-h-56 space-y-1 overflow-auto">
            {data.candidates.map((c) => {
              const props = Object.entries(c.properties)
                .map(([k, v]) => `${k}: ${v}`)
                .join(", ");
              return (
                <li key={c.index} className="flex flex-wrap items-center gap-2">
                  <Button
                    variant="secondary"
                    disabled={!c.valid}
                    onClick={() => {
                      setPicked(c.index);
                      onPick(c.boundary);
                    }}
                  >
                    {picked === c.index ? "Selected" : "Use"}
                  </Button>
                  <span>
                    #{c.index + 1} {c.valid ? `· ${c.area_ha?.toFixed(2)} ha` : "· invalid"} {props && `· ${props}`}
                  </span>
                  {!c.valid && <span className="text-red-800">{c.errors.join("; ")}</span>}
                </li>
              );
            })}
          </ul>
          {picked !== null && <p className="mt-1 text-paddy-800">Boundary copied into the GeoJSON box below. Check it, then save.</p>}
        </div>
      )}
    </div>
  );
}
