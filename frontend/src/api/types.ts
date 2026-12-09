// Mirrors backend pydantic contracts (docs/openapi.json). Keep in sync when the API changes.
export type Role = "farmer" | "analyst" | "reviewer" | "admin";
export type ClaimStatus =
  | "draft"
  | "submitted"
  | "under_review"
  | "returned"
  | "approved"
  | "rejected"
  | "withdrawn";
export type Severity = "none" | "low" | "moderate" | "high" | "severe";

export interface Page<T> {
  items: T[];
  page: number;
  page_size: number;
  total: number;
}
export interface Membership {
  org_id: string;
  org_name: string;
  org_slug: string;
  roles: Role[];
}
export interface Me {
  id: string;
  display_name: string | null;
  status: "pending" | "active" | "disabled";
  memberships: Membership[];
}

export interface GeoJSONGeometry {
  type: "Polygon" | "MultiPolygon";
  coordinates: unknown;
}
export interface Field {
  id: string;
  farmer_id: string;
  name: string;
  boundary: GeoJSONGeometry;
  area_m2: number;
  area_method: string;
  bbox: number[];
  centroid: [number, number];
  validation_status: string;
  validation_notes: string[];
  created_at: string;
  updated_at: string;
}
export interface GeometryCheck {
  valid: boolean;
  area_m2?: number | null;
  area_ha?: number | null;
  area_method?: string | null;
  notes: string[];
  errors: string[];
}
export interface Farmer {
  id: string;
  external_ref: string;
  display_name: string | null;
  profile_linked: boolean;
  consent_recorded: boolean;
  created_at: string;
}
export interface DisasterEvent {
  id: string;
  event_type: string;
  name: string;
  started_on: string;
  ended_on: string | null;
  region_description: string | null;
  source: string | null;
  status: string;
  created_at: string;
}
export interface Claim {
  id: string;
  claim_number: string;
  status: ClaimStatus;
  version: number;
  farmer_id: string;
  farmer_external_ref: string;
  field_id: string;
  field_name: string;
  event_id: string;
  event_name: string;
  loss_date: string;
  policy_reference: string | null;
  description: string | null;
  claimed_affected_area_ha: number | null;
  claimed_severity: Exclude<Severity, "none"> | null;
  submitted_at: string | null;
  decided_at: string | null;
  decided_by: string | null;
  decision_reason: string | null;
  created_at: string;
  updated_at: string;
  allowed_actions: string[];
}
export interface HistoryItem {
  id: string;
  from_status: string | null;
  to_status: string;
  action: string;
  actor_id: string;
  reason: string | null;
  created_at: string;
}
export interface Job {
  id: string;
  job_type: string;
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled";
  claim_id: string | null;
  field_id: string;
  attempts: number;
  max_attempts: number;
  progress_stage: string | null;
  error_code: string | null;
  error_message: string | null;
  run_after: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}
export interface Acquisition {
  id: string;
  role: "pre" | "post";
  provider: string;
  platform: string;
  source_id: string;
  acquired_at: string;
  processing_baseline: string | null;
  cloud_cover_pct: number | null;
  valid_coverage_pct: number;
  footprint_bbox: number[];
  quality_flags: Record<string, unknown>;
  provenance: Record<string, unknown>;
}
export interface Review {
  id: string;
  assessment_id: string;
  review_version: number;
  reviewer_id: string;
  action: "accept" | "correct" | "reject_evidence";
  corrected_affected_area_m2: number | null;
  corrected_severity: Severity | null;
  notes: string;
  created_at: string;
}
export interface Layer {
  artifact_id: string;
  name: string;
  description: string;
  bounds: [[number, number], [number, number]];
}
export interface Assessment {
  id: string;
  claim_id: string;
  field_id: string;
  job_id: string;
  version: number;
  method: string;
  model_name: string;
  model_version: string;
  dataset_version: string;
  code_version: string;
  pre_acquisition: Acquisition;
  post_acquisition: Acquisition;
  field_area_m2: number;
  observed_area_m2: number;
  affected_area_m2: number;
  affected_area_low_m2: number;
  affected_area_high_m2: number;
  affected_fraction: number;
  severity: Severity;
  confidence: number;
  uncertainty: Record<string, unknown>;
  limitations: string[];
  metrics: Record<string, unknown>;
  summary: string;
  synthetic_data: boolean;
  review_status: string;
  latest_review: Review | null;
  layers: Layer[];
  damage_zones_artifact_id?: string | null;
  created_at: string;
  decision_support_notice: string;
}
export interface Discrepancy {
  id: string;
  claim_id: string;
  assessment_id: string | null;
  category: string;
  severity: "low" | "medium" | "high";
  description: string;
  status: "open" | "resolved" | "dismissed";
  resolution_note: string | null;
  resolved_by: string | null;
  resolved_at: string | null;
  created_by: string;
  created_at: string;
}
export interface Artifact {
  id: string;
  kind: string;
  media_type: string;
  size_bytes: number;
  sha256: string;
  original_filename: string | null;
  source_job_id: string | null;
  retention_state: string;
  created_at: string;
}
export interface Report {
  id: string;
  claim_id: string;
  report_version: number;
  assessment_id: string | null;
  assessment_version: number | null;
  review_id: string | null;
  claim_version: number;
  pdf_sha256: string;
  manifest_sha256: string;
  template_version: string;
  generated_by: string;
  generated_at: string;
}
export interface ReportVerify {
  report_id: string;
  pdf_matches: boolean;
  manifest_matches: boolean;
  source_versions_current: boolean;
  verified_at: string;
}
export interface AdminProfile {
  id: string;
  display_name: string | null;
  status: string;
  roles: Role[];
  created_at: string;
}
export interface AuditEntry {
  id: number;
  actor_id: string | null;
  actor_type: string;
  action: string;
  target_type: string;
  target_id: string | null;
  outcome: string;
  correlation_id: string | null;
  metadata: Record<string, unknown>;
  occurred_at: string;
}
export interface JobHealth {
  counts_by_status: Record<string, number>;
  oldest_queued_age_seconds: number | null;
  retrying: number;
  stale_leases: number;
  succeeded_last_24h: number;
  failed_last_24h: number;
  failures_by_code_24h: Record<string, number>;
}
export interface SignedUrl {
  url: string;
  expires_at: string;
}
export interface DevUser {
  profile_id: string;
  display_name: string | null;
  status: string;
  roles: string[];
}

export interface BoundaryCandidate {
  index: number;
  valid: boolean;
  errors: string[];
  boundary: GeoJSONGeometry;
  properties: Record<string, string>;
  area_m2: number | null;
  area_ha: number | null;
  centroid: number[] | null;
  notes: string[];
}
export interface BoundaryImport {
  source_format: string;
  source_crs: string;
  feature_count: number;
  polygon_count: number;
  truncated: boolean;
  reader: string;
  candidates: BoundaryCandidate[];
}
export interface RfSeverity {
  status: "ok" | "failed";
  model: string;
  dataset_version: string;
  approval_status: string;
  notice: string;
  severity?: Severity;
  probabilities?: Record<Severity, number>;
  variant?: "optical" | "fusion";
  sensors?: string;
  area_based_severity?: Severity;
  agrees_with_area_band?: boolean;
  error_type?: string;
  test_metrics?: Record<
    string,
    { accuracy: number | null; macro_f1: number | null; qwk: number | null }
  >;
}
export interface VerificationFinding {
  code: string;
  category: string;
  severity: "low" | "medium" | "high";
  weight: number;
  message: string;
  evidence: Record<string, unknown>;
}
export interface ClaimVerification {
  version: string;
  verdict:
    | "consistent"
    | "minor_inconsistency"
    | "major_inconsistency"
    | "inconclusive";
  risk_score: number;
  recommendation: string;
  notice: string;
  findings: VerificationFinding[];
  claimed: {
    affected_area_ha: number | null;
    severity: Severity | null;
    loss_date: string;
  };
  satellite: {
    affected_area_ha: number;
    range_ha: [number, number];
    severity: Severity;
    random_forest_severity: Severity | null;
  };
}
export interface BurnEvidence {
  status: "ok" | "unavailable";
  method: string;
  reason?: string;
  dnbr_threshold?: number;
  burnt_area_m2?: number;
  burnt_standing_crop_m2?: number;
  burnt_residue_m2?: number;
  burnt_fraction_of_observed?: number;
  mean_dnbr_burnt?: number | null;
  interpretation?: string;
}
export interface SarFlood {
  status: "ok" | "unavailable"; method: string; reason?: string; vv_drop_db?: number; post_vv_max_db?: number;
  flooded_area_m2?: number; flooded_standing_crop_m2?: number; flooded_other_m2?: number;
}
export interface DamageZones {
  zone_count: number;
  largest_zone_m2: number;
  mean_zone_m2: number;
  zones_in_geojson: number;
  method: string;
}

export type AccessRole = "farmer" | "analyst" | "reviewer";

export interface AccessRequest {
  id: string;
  profile_id: string;
  org_id: string;
  requested_role: AccessRole;
  full_name: string | null;
  contact_email: string | null;
  message: string | null;
  status: "pending" | "approved" | "rejected";
  decision_note: string | null;
  decided_at: string | null;
  created_at: string;
}

export interface MyAccessRequest {
  signup_open: boolean;
  org_name: string | null;
  request: AccessRequest | null;
}
