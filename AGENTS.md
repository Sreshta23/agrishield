# Agent instructions for this repository

Follow `../AgriShield_AI_Context_Engineering_Pack/AGENTS.md` and its `context/` files. Repository-specific rules:

- **Database:** Supabase PostgreSQL only. Schema changes go in a new Alembic revision (`backend/migrations/versions`), never by editing applied revisions. Run `uv run flask --app agrishield db check` (no drift) and the PostgreSQL tests. `python scripts/check_no_mysql.py` must pass.
- **Runtime role:** the API and worker connect as `agrishield_api`. A new table needs:
  - grants with a documented reason (doc 07);
  - RLS enabled;
  - a `server_api_all` policy;
  - an `authenticated` SELECT policy, or an explicit decision not to have one;
  - tests in `tests/test_pg_migrations_rls.py`.
- **Authorization** lives in `agrishield/auth/policy.py` and the service layer, never only in the UI. Cross-org objects return 404. Add negative tests for every new endpoint.
- **API:** declare routes with `api/contract.py::endpoint` and pydantic `InModel` schemas (`extra="forbid"`). Then regenerate the contract with `flask --app agrishield openapi export ../docs/openapi.json`; a test fails on drift.
- **Evidence integrity:**
  - Assessments, reviews, reports, history and audit rows are immutable or append-only. Add new versions; never update them.
  - Jobs never change claim status.
  - Audit metadata must use allow-listed keys only: no tokens, URLs, notes or personal data.
- **AI output** is decision support. Record provenance, versions, uncertainty and limitations, and never auto-decide claims. Do not claim model accuracy without an approved evaluation report (doc 13).
- **Secrets:** placeholders only in `.env.example`. Nothing secret in `VITE_*`. Run `npm run check:bundle-secrets` after frontend builds.
- **Checks before reporting done:** the commands in `docs/16_testing.md`. Report what actually ran.
- Do not create cloud accounts, deploy, or incur costs without explicit client authorization.
