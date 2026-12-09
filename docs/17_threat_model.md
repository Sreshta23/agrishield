# 17 — Threat Model, Privacy and Observability

**Scope:** browser → Flask API → PostgreSQL (RLS) → object storage → worker → imagery provider → reports.

**Owners:**
- **Eng**: the delivery team, until handover.
- **Client-Sec**: the client's security owner.
- **Client-Ops**: the client's platform operations.
- **Client-DPO**: the client's privacy/legal owner.

All owner names and contacts are to be filled in by the client.

## Threats and mitigations

| # | Threat | Mitigation (implemented) | Residual risk / follow-up | Owner |
|---|---|---|---|---|
| T1 | Forged or replayed tokens | JWKS/HS256 verification with iss, aud, exp, iat and sub checks; algorithm allow-list; `alg=none` rejected; token roles ignored | Revocation of live tokens depends on Auth session lifetime: keep access tokens short | Eng → Client-Sec |
| T2 | IDOR / cross-tenant access | Org resolution on every request; object loaders scoped by org (cross-org returns 404); owner checks for farmers; conflict-of-interest check for reviewers; tests per object type | Analysts and reviewers see the whole org (decision 3) | Eng |
| T3 | Privilege escalation via request body | `extra="forbid"` on all inputs; status, decision and role fields only change through dedicated actions; admins cannot self-modify | — | Eng |
| T4 | Direct DB access bypassing Flask | Deny-by-default RLS; `authenticated` is SELECT-only on own or org rows; `anon` and `service_role` have no table grants; runtime role has least privilege, no DELETE | Owner credentials are all-powerful: secret manager, MFA, restricted access | Client-Sec |
| T5 | Tampering with evidence or history | Append-only triggers on audit, history, reviews, reports and acquisitions; immutable assessments; SHA-256 on every artifact; report verify endpoint | Owner-level DB access can still alter data: export audit to client WORM/SIEM storage | Client-Ops |
| T6 | SQL injection | SQLAlchemy parameterization only; no string-built SQL in request paths (migrations interpolate fixed constants) | — | Eng |
| T7 | Malicious uploads (polyglots, zip bombs, PDF scripts, huge rasters) | Size limit, signature sniffing with MIME/extension agreement, raster/image dimension caps, PDF active-content rejection, zip entry/size/ratio/path checks, sanitized names, private storage, download as attachment | **No malware scanner** (recorded as `not_configured`) | Client-Sec |
| T8 | Leaked signed URLs | TTL 300 s (max 900); URLs never logged, audited or stored; `no-referrer`; tokens HMAC-bound to key, expiry and filename | A URL is a bearer credential within its TTL | Eng |
| T9 | Secret exposure | Secrets only in server env or secret manager; `.env*` gitignored; config refuses dev login and local storage in prod; log redaction tested; bundle secret scan; service key server-side only | Rotation procedure below | Client-Sec |
| T10 | XSS / HTML injection (UI, PDF) | React escaping (no `dangerouslySetInnerHTML`); API CSP `default-src 'none'`; PDF text XML-escaped (tested) | Set a CSP on the static frontend host | Client-Ops |
| T11 | CSRF | Bearer tokens in headers; no cookies (`credentials: "omit"`); CORS allow-list only | — | Eng |
| T12 | Abuse / DoS | Per-IP rate limits (stricter on expensive routes); pagination caps; statement timeout; upload limits; per-claim single active job; bounded worker leases | Use a shared limiter store and WAF/CDN in production | Client-Ops |
| T13 | Untrusted provider or model output | Typed provider errors; reflectance plausibility checks; coverage threshold; limitations recorded; humans decide; synthetic data flagged everywhere | Real-provider terms and quotas | Eng → Client |
| T14 | Over-reliance on AI | Decision-support notice in UI and PDF; uncalibrated confidence labelled; approval gated on human review; model gate requires an approved evaluation | Training for reviewers | Client |
| T15 | PII over-collection / retention | Minimal farmer data (external ref, optional name, consent reference); masked refs in reports; no PII in logs or audit metadata; retention tooling | Periods, legal basis and DSAR process undecided (decision 4) | Client-DPO |
| T16 | Supply chain | Locked dependencies (`uv.lock`, `package-lock.json`); pip-audit, npm audit and bandit clean at handoff | Run in CI with Dependabot/Renovate | Client-Ops |

## Observability without sensitive data

- **Logs:** JSON with request ID, route template, status, duration and actor UUID. No bodies, query strings, tokens, URLs, names or geometry.
- **Correlation:** `X-Request-ID` flows browser → API → audit and job records.
- **Metrics and alerts:** `/ops/job-health` plus the alert list in doc 11. A Prometheus/OTel exporter is a client choice of vendor (decision 10).

## Credential rotation (client-owned runbook)

1. **`agrishield_api` DB password:** `ALTER ROLE agrishield_api PASSWORD '<new>'` → update the secret → rolling restart of API and workers.
2. **`SUPABASE_SERVICE_ROLE_KEY` / JWT signing keys:** rotate in Supabase (with JWT signing keys, use the new-key/old-key overlap) → update the secret → restart.
3. **`STORAGE_SIGNING_SECRET`** (local only) or other HMAC secrets: rotate. Outstanding links stop working, which is acceptable at a 5-minute TTL.
4. After any suspected leak: rotate, review audit logs for the window, and record the incident.

**Incident contacts:** to be supplied by the client (security lead, on-call, DPO, Supabase support plan).
