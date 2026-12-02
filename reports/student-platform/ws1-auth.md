# Student platform WS1 — auth & identity (worker report)

Branch `agent/sp-auth` (uncommitted; Lead commits). Scope: auth + identity + data model + login UI + role gate only.

## Changed files
Backend (`apps/api`)
- `app/store_auth.py` (new): SQLite `auth.db` under `config.DATA_DIR`, store.py idiom (`_LOCK` + `_conn()` creating tables).
  Tables `users` (role CHECK student|instructor), `sessions`, `assignments` (UNIQUE student+scenario), `flags`, `flag_submissions`.
  PBKDF2-HMAC-SHA256, 200k iterations, 16-byte salt per user, constant-time compare; token = `secrets.token_hex(32)`;
  session TTL 12 h (`CR_SESSION_TTL_SECONDS`), expired rows pruned on new login.
  Seams for later workstreams: `list_assignments`, `get_flag`, `record_submission`, `list_submissions`.
- `app/auth.py` (new): `current_user`, `require_user(role=None)` — 401 (missing/malformed/unknown/expired token, with `WWW-Authenticate: Bearer`), 403 (wrong role).
- `app/routers/auth.py` (new, `/api/auth`): `POST /login`, `GET /me`, `POST /logout` (revokes the token);
  instructor-only `POST /users` (409 on duplicate), `POST /assign` (by `student_id` or `username`; 404 unknown student/scenario, 422 non-student), `POST /flag` (404 unknown scenario; value never echoed).
  First-boot seed runs at router import: `CR_ADMIN_USER`/`CR_ADMIN_PASS`, else user `instructor` + random password logged once (WARNING). Idempotent: no-op once any instructor exists.
- `app/main.py`: one `ROUTER_STATUS["auth"]` entry. CIDR middleware untouched. **Existing module routes are NOT gated** (out of scope; the student UI just doesn't show them — backend gating is a later decision).

Frontend (`apps/web/src`)
- `lib/api.ts`: token helpers (`AUTH_TOKEN_KEY` = `cr.auth.token`), `Authorization: Bearer` injected at the single `req()` header merge (and on the three raw `fetch` downloads/uploads); 401 → new `ApiErrorKind` `"auth"`, and a 401 on a request that carried a token fires the auth-lost handler (logs out). `api.auth = { login, me, logout, createUser, assign, setFlag }`.
- `lib/auth.tsx` (new): `AuthProvider` / `useAuth()` → `{ user, token, login, logout }`; cached user in localStorage, confirmed via `/me` on load (offline keeps the cached user; 401 logs out).
- `App.tsx`: `AuthGate` — no session → `LoginShell` (`/login`, everything else redirects there); student → `StudentShell` (no StageStrip/budget/scenario state; `/student`, everything else redirects there); instructor → existing `Shell` (+ `/login` → `/` redirect, + a username/Log out control in the topbar). `STAGES` unchanged (instructor only).
- `pages/LoginPage.tsx`, `pages/StudentPage.tsx` (placeholder "your lab will appear here") — new.
- `components/ui.tsx`: `ApiNotice` shows a "log in again" notice for `kind === "auth"`.
- `i18n/zh-TW.ts`, `i18n/en.ts`: `login.*`, `student.*`, `auth.*`, `notice.auth.*` in both.
- `styles/theme.css`: small login/student-shell block (mobile ≤430px rules, 16px inputs to avoid iOS zoom).

Tests
- `tests/unit/test_auth.py` (new, 14 tests): hashing, user rules, session expiry/revoke, assignments/flags/submissions, seed (env + random + idempotent), router registered, login ok/bad, 401 (none/bogus/non-Bearer), logout revokes, 401/403 on all three instructor routes, create/assign/flag happy + error paths, existing routes still open.

## Verification
- `PYTHONPATH=apps/api pytest tests/unit/test_auth.py` → 14 passed.
- Full `pytest apps/api tests` → 614 passed, 8 failed, 1 skipped. All 8 failures also fail on a clean `git archive HEAD` copy
  (Docker/local-compose integration + e2e: `test_local_compose_integration` ×2, `test_not_deployed_validation`, `test_segmentation_real` ×2,
  `test_struts_multiaction_attribution`, `test_struts_product_validation`, `test_log4shell_product_validation`) — pre-existing, not caused by this change.
- `npx tsc --noEmit` → clean. `npm run i18n:check` → 1430 keys, 0 hard-coded strings (3 pre-existing "possibly unused" info lines).
- Browser (Playwright, real uvicorn + vite on scratch ports, scratch data dir), zh-TW and en, 390×844 / 360×740 / 1366×860:
  unauthenticated `/import` → `/login`; bad password → error notice; student login → `/student`, no StageStrip, no horizontal overflow;
  student opening `/deploy` → redirected to `/student`; logout → `/login`; instructor login → `/` with all 11 stages; bogus stored token → back to login.

## Notes for the Lead
- `docs/approved-scope.md` does not yet list the student platform; I worked from your dispatch. Please record the approval there.
- Importing `app.main` (incl. in tests) runs the seed against the configured `DATA_DIR` (`apps/api/data/auth.db`, gitignored).
- Not done (per scope): exec console, provisioning, student lab content, instructor management UI, gating of existing module routes.
