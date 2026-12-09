# 14/15 — Damage Assessment, Human Review, Reporting and Audit

## Assessment → review → decision (human in the loop)

1. An analyst or reviewer requests a job. The worker writes an immutable, versioned `damage_assessment` with:
   - affected area (m²) with a **low–high interval**;
   - affected share of the field;
   - severity band;
   - an uncalibrated heuristic confidence;
   - valid coverage;
   - pre/post acquisition dates and IDs;
   - model, data and code versions;
   - parameters and limitations.

   The claim status does not change (REQ-C6, tested, and also checked statically: worker and pipeline code never imports the claim transition service).
2. A reviewer records an **append-only review** of the latest assessment:
   - `accept`;
   - `correct`, with a corrected area of at most the field area × 1.05 and/or a corrected severity, plus required notes;
   - `reject_evidence`.

   Each review has a `review_version`; the assessment's `review_status` follows the latest review. Reviewers cannot review claims linked to their own farmer record.
3. Analysts and reviewers record discrepancies (boundary, date, coverage, severity, area, data quality, other). Only reviewers resolve or dismiss them, with a note.
4. A reviewer decides (approve/reject, with a reason). This is blocked while:
   - a job is queued or running;
   - any discrepancy is open;
   - the latest assessment is unreviewed.

   A claim may be decided **without** any assessment. Whether an assessment is mandatory is client decision 6.

The UI and the PDF both state: *"The satellite assessment is decision-support evidence. An authorized person made the claim decision."*

## Automatic claim verification (`services/verification.py`, `claim-verification/1.2.0`)

Claims may state the farmer's own figures: `claimed_affected_area_ha` and `claimed_severity` (low / moderate / high / severe; migration 0005). When an assessment completes, the worker compares the claim with it and stores the result in `metrics.claim_verification`, so it is versioned and immutable with the assessment.

| Rule | Category | Weight |
|---|---|---|
| Claimed area larger than the whole field (+10 %) | area_mismatch | 45 |
| Claimed area above the satellite upper bound by > 50 % (10–50 %) | area_mismatch | 35 (20) |
| Claimed area below the satellite lower bound | area_mismatch | 5 |
| Claimed level ≥ 2 bands above the area band, and the Random Forest agrees with the area band (or is absent) | severity_mismatch | 35 |
| … the same, but the Random Forest agrees with the farmer | severity_mismatch | 20 |
| Claimed level 1 band above | severity_mismatch | 10 |
| Loss date not between the pre and post scenes | date_mismatch | 20 |
| Fire claim: burnt residue ≥ 1 ha and ≥ burnt standing crop (field burnt after harvest) | cause_mismatch | 15 |
| Fire claim of ≥ 1 ha, but under 0.1 ha burnt in the field | cause_mismatch | 20 |
| Flood/cyclone/storm claim of ≥ 1 ha, but Sentinel-1 shows under 0.1 ha of new water | cause_mismatch | 15 |
| Flood/cyclone/storm claim: flooded bare ground ≥ 1 ha and ≥ flooded standing crop | cause_mismatch | 10 |

Weights add up to a 0–100 risk score. Verdict: **major inconsistency** (≥ 30: possible over-claim; inspect before deciding), **minor inconsistency** (≥ 10), **consistent**, or **inconclusive** when under 70 % of the field was observed or the imagery is synthetic. The verdict, findings and recommendation appear on the claim page and in the PDF report. It is decision support: it never changes the claim status, and a reviewer records a formal discrepancy when a finding is confirmed.

## Reports (`services/reports.py`, template `evidence-report/1.2.0`)

- **Generation:** analyst/reviewer (`POST /claims/{id}/reports`). **Download and verify:** analyst/reviewer/admin. Each regeneration creates a new `report_version`; earlier versions are kept.
- **Manifest** (canonical JSON, stored as an artifact):
  - template and report version, generation time and generator;
  - claim (number, version, status, loss date, **masked** farmer and policy references showing the last 4 characters);
  - field (name, area and method, centroid);
  - event;
  - `model_findings`: the assessment with both acquisitions, the interval, limitations and versions;
  - `human_review`;
  - discrepancies;
  - the claim status history;
  - `human_decision`.

  Model findings and the human review/decision are **separate, labelled sections**.
- **PDF:** rendered by ReportLab from the manifest only, in invariant mode, so the same manifest gives identical bytes. All untrusted text (descriptions, notes, names) is XML-escaped before layout. The test confirms that `<b>` in a claim description does not become markup.
- **Integrity:** the `reports` row stores the SHA-256 of the PDF and of the manifest, plus the claim, assessment and review versions it was built from. `GET /reports/{id}/verify` re-hashes the stored objects and reports:
  - `pdf_matches`;
  - `manifest_matches`;
  - `source_versions_current`: whether the claim or assessment changed afterwards.

  Tampering with the stored PDF is detected (tested).
- **Accessibility:** the PDF has a title and a logical reading order with text headings. It is not a tagged PDF/UA document; tagged PDF output, if required, is a client decision.

## Audit trail (`audit_logs`, append-only in the database)

Each entry records actor (profile UUID or `system`), actor type, action, target type and ID, outcome, correlation ID (= request ID) and timestamp. Metadata is restricted to an allow-list of keys (status values, roles, counts, kinds, TTLs). Tokens, URLs, notes, descriptions and personal data are never stored.

Recorded actions:
- profiles and admin: `profile.provisioned`, `profile.updated`, `admin.role_granted`, `admin.role_revoked`, `admin.profile_activated`, `admin.profile_status_changed`;
- registry: `farmer.created`, `field.created`, `field.updated`, `event.created`, `event.updated`;
- claims: `claim.created`, `claim.updated`, and `claim.<transition>` (e.g. `claim.approve`);
- jobs: `job.requested`, `job.cancelled`, `job.retry_scheduled`, `job.failed`, `job.succeeded`;
- evidence: `assessment.created`, `assessment.reviewed`, `discrepancy.created`, `discrepancy.resolved`, `discrepancy.dismissed`;
- artifacts: `artifact.uploaded`, `artifact.download_link_issued`, `artifact.deletion_scheduled`, `artifact.retention_hold`, `artifact.deleted`;
- reports: `report.generated`, `report.download_link_issued`, `report.verified`;
- `audit.queried`: admin searches are themselves audited.

Authorization denials are logged as warnings (`agrishield.authz`) rather than written to the audit table, to avoid write amplification from probing. Persisting denials is a client decision.

Admins query the audit log (`GET /audit-logs`) by action, target, actor and time range, with pagination. Append-only is enforced by a trigger and by grants: no UPDATE, DELETE or TRUNCATE, even for the API role. Database owners can still alter data, so for stronger guarantees export to the client's WORM or SIEM storage (doc 17).
