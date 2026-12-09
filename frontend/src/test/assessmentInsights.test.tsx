import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Assessment, ClaimVerification } from "../api/types";
import { ClaimVerificationBox, RfSeverityBox } from "../pages/assessmentInsights";

const verification: ClaimVerification = {
  version: "claim-verification/1.2.0",
  verdict: "major_inconsistency",
  risk_score: 45,
  recommendation: "Possible over-claim or misreported loss. Inspect the field and request supporting evidence before any decision.",
  notice: "Automated consistency check for decision support; it does not decide the claim.",
  claimed: { affected_area_ha: 60.5, severity: "severe", loss_date: "2026-07-04" },
  satellite: { affected_area_ha: 12.4, range_ha: [10.1, 14.0], severity: "moderate", random_forest_severity: "moderate" },
  findings: [
    {
      code: "claimed_area_exceeds_field",
      category: "area_mismatch",
      severity: "high",
      weight: 45,
      message: "Claimed damaged area (60.5 ha) is larger than the whole registered field (29 ha).",
      evidence: {},
    },
  ],
};
const assessment = (metrics: Record<string, unknown>) => ({ metrics }) as unknown as Assessment;

describe("claim verification box", () => {
  it("is absent without a verification", () => {
    const { container } = render(<ClaimVerificationBox assessment={assessment({})} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows verdict, risk, claimed vs satellite figures, findings and recommendation", () => {
    render(<ClaimVerificationBox assessment={assessment({ claim_verification: verification })} />);
    const box = screen.getByRole("region", { name: "Automatic claim verification" });
    expect(box).toHaveTextContent("possible over-claim");
    expect(screen.getByLabelText("Risk score")).toHaveTextContent("risk 45/100");
    expect(box).toHaveTextContent("60.50 ha");
    expect(box).toHaveTextContent("12.40 ha (range 10.10–14.00)");
    expect(box).toHaveTextContent("high Claimed damaged area");
    expect(box).toHaveTextContent("Recommendation: Possible over-claim");
    expect(box).toHaveTextContent("does not decide the claim");
  });
});

describe("random forest and zones box", () => {
  it("shows the RF class, probabilities, approval state and zones", () => {
    render(
      <RfSeverityBox
        assessment={assessment({
          parameters: {
            rf_severity: {
              status: "ok",
              model: "random-forest-severity@rf-sev-20261207",
              dataset_version: "cropdamage-bench-v1",
              approval_status: "pending_client_review",
              notice: "Machine-learning severity estimate for decision support; the reviewer decides.",
              severity: "high",
              probabilities: { none: 0.05, low: 0.1, moderate: 0.2, high: 0.6, severe: 0.05 },
              variant: "fusion",
              sensors: "Sentinel-2 + Sentinel-1 SAR",
              area_based_severity: "moderate",
              agrees_with_area_band: false,
              test_metrics: { fusion: { accuracy: 0.5, macro_f1: 0.41, qwk: 0.3 } },
            },
          },
          damage_zones: { zone_count: 3, largest_zone_m2: 52_000, mean_zone_m2: 20_000, zones_in_geojson: 3, method: "OpenCV connected components" },
        })}
      />,
    );
    const box = screen.getByRole("region", { name: "Machine learning insights" });
    expect(box).toHaveTextContent("Sentinel-2 + Sentinel-1 SAR, area band says moderate");
    expect(box).toHaveTextContent("60%");
    expect(box).toHaveTextContent("pending client review");
    expect(box).toHaveTextContent("test macro-F1 0.41");
    expect(box).toHaveTextContent("3 separate zone(s)");
  });

  it("reports an RF failure without hiding the zones", () => {
    render(
      <RfSeverityBox
        assessment={assessment({
          parameters: { rf_severity: { status: "failed", model: "m", dataset_version: "d", approval_status: "x", notice: "n", error_type: "ValueError" } },
          damage_zones: { zone_count: 0, largest_zone_m2: 0, mean_zone_m2: 0, zones_in_geojson: 0, method: "OpenCV" },
        })}
      />,
    );
    expect(screen.getByText(/could not run \(ValueError\)/)).toBeInTheDocument();
    expect(screen.getByText(/0 separate zone/)).toBeInTheDocument();
  });
});
