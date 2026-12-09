# 10 — Frontend (React + Vite + TypeScript + Tailwind + React Leaflet)

Location: `frontend/`. It talks only to the Flask API, through `src/api/client.ts`.

## Configuration (`frontend/.env.example`)

The only browser variables are:
- `VITE_API_BASE_URL`: empty in development, where Vite proxies `/api` to `localhost:5000`;
- `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`: the publishable key only;
- optional `VITE_MAP_TILE_URL`.

There are no secrets. `npm run build && npm run check:bundle-secrets` fails if the bundle contains a service-role reference, DB URL credentials, server setting names or private keys.

## Screens

| Route | Who | What |
|---|---|---|
| Login | all | Supabase email/password (if configured) or the local dev user list (dev only) |
| `/claims` | all | List with status filter and pagination; "New claim" for farmers and analysts |
| `/claims/:id` | all | Summary, allowed actions with reason/confirmation, status history |
| | staff | Job request and progress (polls every 3 s while active) |
| | staff | Assessment evidence: area estimate and **plausible range**, severity, *uncalibrated* confidence, coverage, imagery provenance and limitations, decision-support notice, **SYNTHETIC** banner |
| | staff | Map with field outline, NDVI and damage overlays, opacity control and legend; reviewer review form; discrepancies; evidence files (upload/download); reports (generate/download/verify) |
| `/fields` | all | List; register by clicking polygon corners on the map **or** pasting GeoJSON (a keyboard alternative); server-side "Check boundary" |
| `/jobs` | staff | Org job list with status filter |
| `/registry` | staff | Disaster events (create: analyst) and farmers (create: analyst/admin) |
| `/admin` | admin | Users and roles (pending queue, grant/revoke, disable); audit log search; job health |

## UX and security rules

- Role-aware navigation and buttons are convenience only. The API authorizes every operation, so a hidden button never replaces a server check. The UI role gates were checked against the API role lists, and two mismatches found during verification were fixed.
- States handled:
  - loading: `role=status`;
  - empty;
  - error: `role=alert` with a friendly message and the request ID, never raw details;
  - retry;
  - permission denied;
  - pending/disabled account screens;
  - `version_conflict` triggers a refetch of the latest claim;
  - 401 clears the session.
- Transitions use one idempotency key per intended action, so a retry after a network failure is a safe replay.
- Accessibility:
  - skip link and labelled form controls;
  - table captions and `scope` headers;
  - visible focus;
  - status is shown as text, not colour alone, and the map legend spells out every colour;
  - map drawing has the GeoJSON text alternative.

  An automated accessibility audit (axe) and screen-reader testing were **not** run; recommended before release.
- Tokens: Supabase manages its session. Dev tokens are kept in `sessionStorage` and requests use `credentials: "omit"`, so there are no cookies and no CSRF surface.
- Signed download URLs are fetched on demand and opened with `noopener,noreferrer`. They are never stored.
- Basemap: public OpenStreetMap tiles are for development only. Production needs a client-approved tile provider (`VITE_MAP_TILE_URL`).

## Checks

From `frontend/`, `npm run typecheck`, `npm test` and `npm run build` all pass. The vitest suites cover:
- the API client: headers, errors, 401;
- geometry helpers;
- UI components;
- role-aware shell and create buttons.

The full workflow was exercised over HTTP through the Vite dev proxy against the real API, worker and PostgreSQL. **Rendering in a real browser was not verified in this session**, because the browser automation extension was not connected. Do a manual click-through (README "Run locally") before a demo.
