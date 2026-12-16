# Gaps & Deployment / Fix Status

## Deployed (current)
- **Frontend (Vercel):** https://screeninginterviewui.vercel.app (root `client/`)
- **Backend (Render Docker):** https://screening-interview-059e.onrender.com
- Repo: https://github.com/Sivasindhuja/Screening_Interview

## Fixed in next version (implemented)

### Auth & admin
- [x] Email/password auth (`/api/auth/login`, `/api/auth/register`, `/api/auth/me`)
- [x] Seeded demo accounts:
  - `admin@demo.local` / `Admin@123`
  - `candidate@demo.local` / `Candidate@123`
- [x] Invite link management (create/list/revoke, invite token lookup)
- [x] Candidate join via invite token (`?invite=...` captured by UI; invite validated/marked used on create)
- [x] Admin panel in UI (login, create invite, list invites/sessions)
- [x] Admin sessions endpoint (`/api/admin/sessions`)

### Durable free infra (zero cost)
- [x] SQLite-only persistence (`server/data/app.db`) for users/invites/audit/sessions (no Postgres)
- [x] Session/report storage in SQLite (single-instance durable across normal restarts; Render free disk may still be ephemeral on redeploys)
- [ ] External always-free durable DB (not added; user chose no Postgres)

### Security/compliance
- [x] PBKDF2 password hashing (stdlib) + JWT auth tokens
- [x] Admin RBAC on admin endpoints
- [x] Session access token required for session/report/transcript/progress/answer when present
- [x] Basic rate limiting (create/extract) + upload size limit
- [x] Consent checkbox required before interview creation
- [x] Audit log table + audit entries for key actions
- [x] Prompt-injection hardening in prompts (untrusted input)
- [ ] Full RBAC ownership on every session endpoint (partial)
- [ ] PII retention/deletion workflow UI/API (partial/manual)
- [ ] Formal compliance certification (out of scope)

### Voice/UX robustness
- [x] Rule-first turn router + LLM fallback; retry-once for incomplete answers
- [x] Silence nudge / barge-in handling (existing)
- [ ] Reconnect/resume UX (partial: session/token persisted)
- [ ] Per-question hard timer UI
- [ ] End-to-end latency metrics dashboard

### Evaluation quality/rigor
- [x] Rubric-driven question generation/evaluation
- [x] Post-interview batch evaluation + report
- [ ] Strict JSON schema validation with evidence/confidence/insufficient-evidence fields
- [ ] Knockout/must-have rules

### Polish
- [x] Transcript download (Markdown/JSON)
- [x] Config-driven UI values (`/api/config`)
- [x] Invite banner/consent in UI
- [x] Admin panel UI
- [ ] PDF export
- [ ] Full E2E/browser/WebRTC automated tests

## Tests run
- `python -m py_compile` passed for changed server files.
- `pytest -q`: 18 passed, 19 skipped (existing test suite).
- TestClient smoke: config, auth login, invite create/list/lookup, admin sessions, unauthorized check passed.

## Notes
- Render free tier cold-starts; first request may take ~30-60s.
- SQLite on Render free may reset on redeploy; acceptable for zero-cost demo (no Postgres).
