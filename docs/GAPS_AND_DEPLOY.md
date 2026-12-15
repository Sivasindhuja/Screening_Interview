# Gaps & Deployment Plan

## Current deployed target (requested)
- **Frontend:** Vercel (static `client/`)
- **Backend:** Render (Docker, single service running `server/bot.py`)
- **Current version:** code in this workspace (contains local uncommitted changes). Remote repo has the older starter version.

## Why I cannot deploy from this environment
- No `vercel` / `render` CLI installed here.
- No Vercel/Render account login or API tokens available.
- I can prepare deploy-ready code/config and push commits if you confirm, but actual Vercel/Render deployment must be triggered from your connected accounts.

## Deploy current version (now)
### Render (backend)
1. Push this repo to GitHub.
2. Render -> New Web Service -> connect repo.
3. Runtime: Docker (uses `Dockerfile` / `render.yaml`).
4. Set env vars:
   - `GOOGLE_API_KEY`
   - `DEEPGRAM_API_KEY`
   - `GEMINI_MODEL=gemini-2.5-flash-lite`
   - `ALLOWED_ORIGINS=https://<your-vercel-app>.vercel.app`
   - `ALLOWED_ORIGIN_REGEX=https://.*\.vercel\.app`
5. Deploy. Health check: `/api/health`.

### Vercel (frontend)
1. Vercel -> New Project -> import same repo.
2. Set Root Directory to `client`.
3. Edit `client/config.js` before deploy (or redeploy after):
   ```js
   window.APP_CONFIG = {
     API_BASE: "https://<your-render-service>.onrender.com",
     VOICE_BASE: "https://<your-render-service>.onrender.com"
   };
   ```
4. Deploy.

## Gaps to fix for next version (requested)

### Auth & admin
- [ ] Real auth (admin/company + candidate/demo users)
- [ ] Demo test accounts (seeded)
- [ ] Invite link management (create/list/revoke/expire)
- [ ] Candidate join via invite link
- [ ] Admin dashboard (sessions, reports, invites, rubric)

### Durable free infra (zero cost / low OOM)
- [ ] Use DATABASE_URL (Neon/Supabase Postgres free tier) when provided; fallback to local SQLite for demo
- [ ] Avoid in-memory-only critical state
- [ ] File storage strategy for free tier (DB for structured data; no large blobs in memory)

### Security/compliance
- [ ] Password hashing / secure sessions/JWT
- [ ] RBAC (admin vs candidate)
- [ ] CSRF/CORS/rate-limit hardening
- [ ] Input validation + upload limits + safe parsing
- [ ] PII consent + retention/deletion controls
- [ ] Audit log for admin actions
- [ ] Prompt-injection/red-team test cases

### Voice/UX robustness
- [ ] Reconnect/resume session
- [ ] Per-question timers/timebox
- [ ] Better silence/nudge/retry state machine
- [ ] Latency metrics (STT/LLM/TTS) surfaced in logs/report
- [ ] Graceful provider failure handling

### Evaluation quality/rigor
- [ ] Strict JSON schema validation for model outputs
- [ ] Evidence quotes per criterion
- [ ] Confidence/insufficient-evidence labels
- [ ] Must-have/knockout rubric rules
- [ ] Calibration anchors in rubric

### Polish
- [ ] Admin UI + candidate UI cleanup
- [ ] Transcript PDF/MD export
- [ ] Static copy driven by config
- [ ] Better error states/loading/reconnect UI
- [ ] README/deploy docs/tests

## Proposed implementation order
1. DB abstraction + auth + demo users + invite links
2. Admin/candidate APIs + UI
3. Security/compliance controls + tests
4. Voice robustness + metrics
5. Evaluation schema/rigor + polished reports
6. Final deploy docs + smoke test
