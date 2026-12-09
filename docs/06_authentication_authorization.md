# 06 — Authentication and Authorization

## Identity (verified in Flask, `agrishield/auth/tokens.py`)

- **Supabase Auth / OIDC**: the access JWT is verified against the JWKS (`AUTH_JWKS_URL`, RS256/ES256), or with the legacy HS256 project secret (`AUTH_JWT_HS256_SECRET`) if the project still uses one. Checked: signature, algorithm allow-list, `iss` = `AUTH_JWT_ISSUER`, `aud` = `AUTH_JWT_AUDIENCE`, `exp`, `iat`, and `sub` being a UUID.
- **Local development login** (`AUTH_DEV_LOGIN_ENABLED=true`, development/test only; config validation refuses it in staging/production): `/api/v1/dev/login` issues HS256 tokens with issuer `agrishield-dev-login`. The route returns 404 when disabled.
- **Token role/metadata claims are ignored.** Roles and organisation memberships come only from `profile_roles` in PostgreSQL (`agrishield/auth/principal.py`).
- First authenticated call: just-in-time provisioning creates a `pending` profile with no roles, recorded with the audit event `profile.provisioned`. Pending users can call only `/me` (other routes return 403 `account_pending`). An admin grants a role, which activates the account. Disabled accounts get 403 `account_disabled` everywhere. Revoked roles take effect on the next request, because nothing is cached.

## Organisation scoping

The caller's organisation comes from the `X-Org-Id` header, or their single membership. A non-member org returns 403 `not_a_member`. Objects in other orgs return **404**, so their existence is not disclosed.

## Object-level authorization (`agrishield/auth/policy.py`, service layer)

The matrix is in doc 02. Key rules:
- Farmers reach only claims, fields and farmer records linked to their own profile.
- Staff are scoped to their org.
- **Conflict of interest:** a reviewer cannot review, decide or resolve discrepancies on a claim whose farmer record is linked to their own profile (`has_conflict_of_interest`), whatever other roles they hold.
- Admins cannot change their own roles or status.

Every denial is logged (`agrishield.authz` warning) with actor, action and target. The token is never logged.

## Browser

React holds only the user's own access token (Supabase session or dev token in `sessionStorage`). No service-role key, database URL or signing secret is a `VITE_*` variable. `npm run check:bundle-secrets` scans the built bundle for them, and it passes.

## Tests

- `tests/test_unit_tokens.py`: valid, expired, not-yet-valid, wrong issuer, wrong audience, bad signature, non-UUID subject, unsigned `alg=none`, RS256 via JWKS (including a forged key), and HS256 refused when only JWKS is configured.
- `tests/test_api_auth.py`: 401/403 paths; pending, disabled and revoked users; ignored privilege claims; non-member org; cross-tenant 404; role gates; dev login on and off.
- `tests/test_api_workflow.py::test_reviewer_cannot_decide_own_claim`.

## Client decisions

- Identity provider and account lifecycle (decision 9).
- MFA for reviewers and admins: recommended, and configured in Supabase Auth by the client.
- Session lifetime.
