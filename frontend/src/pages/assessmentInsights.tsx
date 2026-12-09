import { fmtHa } from "../api/client";
import type {
  Assessment,
  BurnEvidence,
  ClaimVerification,
  DamageZones,
  RfSeverity,
  SarFlood,
  Severity,
} from "../api/types";
import { SeverityBadge } from "../components/ui";

const VERDICT: Record<
  ClaimVerification["verdict"],
  { label: string; cls: string; bar: string }
> = {
  consistent: {
    label: "Consistent with satellite evidence",
    cls: "border-paddy-200 bg-paddy-50 text-paddy-950",
    bar: "bg-paddy-600",
  },
  minor_inconsistency: {
    label: "Minor inconsistency — verify before deciding",
    cls: "border-amber-300 bg-amber-50 text-amber-950",
    bar: "bg-amber-500",
  },
  major_inconsistency: {
    label: "Major inconsistency — possible over-claim",
    cls: "border-red-300 bg-red-50 text-red-950",
    bar: "bg-red-600",
  },
  inconclusive: {
    label: "Inconclusive — evidence too limited",
    cls: "border-sage-300 bg-sage-100 text-sage-900",
    bar: "bg-sage-400",
  },
};
const FINDING_CLS = {
  high: "text-red-800",
  medium: "text-amber-800",
  low: "text-sage-700",
} as const;

export function verificationOf(a: Assessment): ClaimVerification | undefined {
  return a.metrics?.claim_verification as ClaimVerification | undefined;
}

/** Automatic comparison of the farmer's claim with the satellite assessment. Decision support only. */
export function ClaimVerificationBox({
  assessment,
}: {
  assessment: Assessment;
}) {
  const v = verificationOf(assessment);
  if (!v) return null;
  const style = VERDICT[v.verdict];
  return (
    <section
      aria-label="Automatic claim verification"
      className={`mt-5 rounded-2xl border p-5 text-sm ${style.cls}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[0.95rem] font-semibold">Claim verification: {style.label}</p>
        <p aria-label="Risk score" className="num text-xs font-semibold">
          risk {v.risk_score}/100
        </p>
      </div>
      <div
        className="mt-3 h-2 w-full overflow-hidden rounded-full bg-white/80"
        aria-hidden
      >
        <div
          className={`h-full rounded-full ${style.bar}`}
          style={{ width: `${v.risk_score}%` }}
        />
      </div>
      <table className="mt-4 w-full text-left">
        <thead>
          <tr className="text-xs opacity-80">
            <th className="font-normal"></th>
            <th className="font-normal">Farmer claimed</th>
            <th className="font-normal">Satellite</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <th className="pr-3 font-normal">Damaged area</th>
            <td>
              {v.claimed.affected_area_ha != null
                ? `${v.claimed.affected_area_ha.toFixed(2)} ha`
                : "not stated"}
            </td>
            <td>
              {v.satellite.affected_area_ha.toFixed(2)} ha (range{" "}
              {v.satellite.range_ha[0].toFixed(2)}–
              {v.satellite.range_ha[1].toFixed(2)})
            </td>
          </tr>
          <tr>
            <th className="pr-3 font-normal">Damage level</th>
            <td>
              {v.claimed.severity ? (
                <SeverityBadge severity={v.claimed.severity} />
              ) : (
                "not stated"
              )}
            </td>
            <td>
              <SeverityBadge severity={v.satellite.severity} />
              {v.satellite.random_forest_severity && (
                <span className="ml-2 text-xs">
                  RF:{" "}
                  <SeverityBadge
                    severity={v.satellite.random_forest_severity}
                  />
                </span>
              )}
            </td>
          </tr>
        </tbody>
      </table>
      {v.findings.length > 0 && (
        <ul className="mt-4 space-y-2">
          {v.findings.map((f) => (
            <li key={f.code} className={FINDING_CLS[f.severity]}>
              <span className="mr-1.5 inline-flex rounded-full bg-white/80 px-2 py-px text-[0.7rem] font-semibold capitalize ring-1 ring-inset ring-current/20">{f.severity}</span>{" "}
              {f.message}{" "}
              <span className="text-xs opacity-70">
                ({f.category.replace(/_/g, " ")})
              </span>
            </li>
          ))}
        </ul>
      )}
      <p className="mt-4 rounded-xl bg-white/80 p-3 font-medium">Recommendation: {v.recommendation}</p>
      <p className="mt-1 text-xs opacity-80">
        {v.notice} Record a discrepancy below to track any finding formally.
      </p>
    </section>
  );
}

const ORDER: Severity[] = ["none", "low", "moderate", "high", "severe"];

/** Random Forest severity classifier output, shown next to the area-based severity band. */
export function RfSeverityBox({ assessment }: { assessment: Assessment }) {
  const params = (assessment.metrics?.parameters ?? {}) as Record<
    string,
    unknown
  >;
  const rf = params.rf_severity as RfSeverity | undefined;
  const zones = assessment.metrics?.damage_zones as DamageZones | undefined;
  const burn = assessment.metrics?.burn as BurnEvidence | undefined;
  const flood = assessment.metrics?.sar_flood as SarFlood | undefined;
  if (!rf && !zones && !burn && !flood) return null;
  const metrics = rf?.variant ? rf.test_metrics?.[rf.variant] : undefined;
  return (
    <section
      aria-label="Machine learning insights"
      className="mt-4 rounded-xl border border-sage-200 bg-sage-50/70 p-4 text-sm text-sage-900"
    >
      {rf && rf.status === "ok" && rf.severity && (
        <>
          <p className="font-semibold">
            Random Forest severity: <SeverityBadge severity={rf.severity} />{" "}
            <span className="font-normal">
              ({rf.sensors}
              {rf.agrees_with_area_band
                ? ", agrees with the area band"
                : `, area band says ${rf.area_based_severity}`}
              )
            </span>
          </p>
          <div className="mt-2 space-y-1" aria-label="Class probabilities">
            {ORDER.map((c) => {
              const p = rf.probabilities?.[c] ?? 0;
              return (
                <div key={c} className="flex items-center gap-2">
                  <span className="w-20 text-xs">{c}</span>
                  <div className="h-2 flex-1 rounded bg-white">
                    <div
                      className="h-full rounded bg-paddy-600"
                      style={{ width: `${(p * 100).toFixed(0)}%` }}
                    />
                  </div>
                  <span className="w-10 text-right font-mono text-xs">
                    {(p * 100).toFixed(0)}%
                  </span>
                </div>
              );
            })}
          </div>
          <p className="mt-2 text-xs text-sage-500">
            {rf.model} · approval: {rf.approval_status.replace(/_/g, " ")}
            {metrics?.macro_f1 != null && (
              <>
                {" "}
                · test macro-F1 {metrics.macro_f1.toFixed(2)}, accuracy{" "}
                {metrics.accuracy?.toFixed(2)}
              </>
            )}
            . {rf.notice}
          </p>
        </>
      )}
      {rf && rf.status === "failed" && (
        <p>
          The Random Forest classifier could not run ({rf.error_type ?? "error"}
          ); the assessment is unaffected.
        </p>
      )}
      {zones && (
        <p className={rf ? "mt-2" : ""}>
          <span className="font-semibold">Damage zones:</span>{" "}
          {zones.zone_count} separate zone(s)
          {zones.zone_count > 0 && (
            <>
              , largest {fmtHa(zones.largest_zone_m2)}, average{" "}
              {fmtHa(zones.mean_zone_m2)}
            </>
          )}
          . <span className="text-xs text-sage-500">({zones.method})</span>
        </p>
      )}
      {burn?.status === "ok" && (
        <p className="mt-2">
          <span className="font-semibold">Burn index:</span>{" "}
          {(burn.burnt_area_m2 ?? 0) > 0 ? (
            <>
              {fmtHa(burn.burnt_area_m2 ?? 0)} burnt:{" "}
              <span className="font-medium text-red-700">
                {fmtHa(burn.burnt_standing_crop_m2 ?? 0)} standing crop
              </span>
              ,{" "}
              <span className="font-medium text-amber-700">
                {fmtHa(burn.burnt_residue_m2 ?? 0)} residue after harvest
              </span>
              . Residue burning is not standing-crop loss. See the &quot;Burn
              scars&quot; map layer.
            </>
          ) : (
            <>no burn scars found in the field.</>
          )}{" "}
          <span className="text-xs text-sage-500">
            ({burn.method}, threshold {burn.dnbr_threshold})
          </span>
        </p>
      )}
      {flood?.status === "ok" && (
        <p className="mt-2">
          <span className="font-semibold">Flood water (Sentinel-1 SAR):</span>{" "}
          {(flood.flooded_area_m2 ?? 0) > 0 ? (
            <>
              {fmtHa(flood.flooded_area_m2 ?? 0)}:{" "}
              <span className="font-semibold text-sage-950">
                {fmtHa(flood.flooded_standing_crop_m2 ?? 0)} standing crop
              </span>
              , {fmtHa(flood.flooded_other_m2 ?? 0)} other ground. See the
              &quot;Flood water&quot; map layer.
            </>
          ) : (
            <>no new water found in the field.</>
          )}{" "}
          <span className="text-xs text-sage-500">({flood.method})</span>
        </p>
      )}
    </section>
  );
}
