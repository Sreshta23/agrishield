import { describe, expect, it } from "vitest";
import { boundsOf, polygonFromVertices } from "../components/maps";
import { parseBoundary } from "../pages/FieldsPage";

describe("field geometry helpers", () => {
  it("builds a closed lng/lat ring from lat/lng clicks", () => {
    const g = polygonFromVertices([[10, 20], [10, 21], [11, 21]]);
    expect(g).toEqual({ type: "Polygon", coordinates: [[[20, 10], [21, 10], [21, 11], [20, 10]]] });
    expect(polygonFromVertices([[1, 2], [3, 4]])).toBeNull();
  });

  it("computes lat/lng bounds", () => {
    expect(boundsOf({ type: "Polygon", coordinates: [[[20, 10], [21, 10], [21, 11], [20, 10]]] })).toEqual([[10, 20], [11, 21]]);
  });

  it("accepts Polygon, Feature and FeatureCollection; rejects others", () => {
    const poly = { type: "Polygon", coordinates: [[[0, 0], [1, 0], [1, 1], [0, 0]]] };
    expect(parseBoundary(JSON.stringify(poly)).geometry).toEqual(poly);
    expect(parseBoundary(JSON.stringify({ type: "Feature", geometry: poly })).geometry).toEqual(poly);
    expect(parseBoundary(JSON.stringify({ type: "FeatureCollection", features: [{ geometry: poly }] })).geometry).toEqual(poly);
    expect(parseBoundary(JSON.stringify({ type: "FeatureCollection", features: [{ geometry: poly }, { geometry: poly }] })).error).toMatch(/one field/);
    expect(parseBoundary('{"type":"Point","coordinates":[0,0]}').error).toMatch(/Polygon/);
    expect(parseBoundary("{nope").error).toBe("Not valid JSON.");
    expect(parseBoundary("  ")).toEqual({ geometry: null, error: null });
  });
});
