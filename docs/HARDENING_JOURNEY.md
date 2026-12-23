# Screening Interview — Hardening Journey, Decisions, and Evidence

## Scope (requested gaps)
Work targeted the requested gaps: full RBAC ownership on every session endpoint; strict JSON schema validation for eval (evidence/confidence/insufficient-evidence); knockout/must-have rules; reconnect/resume UX; per-question timer UI; PII retention/deletion workflow; PDF export; full E2E/WebRTC tests; observability/latency metrics. The goal was also to produce measurable metrics/improvement percentages and document journey, decisions, and failure cases.

## Baseline (before this hardening pass)
Baseline was taken from the existing repo state and a pre-change test run.

- Tests (before): **27 passed, 19 skipped** (`python -m pytest tests -q`, server tests; 19 skipped are async tests because pytest-asyncio plugin is not configured in this environment).
- Session endpoint RBAC ownership: endpoints relied on session token checks but did not enforce role/owner binding (no admin-vs-owner model). Unauthenticated/other-user access control was not consistently ownership-based.
- Eval schema: evaluator accepted loose JSON (`score/feedback/strengths/improvements`) with no required `evidence`, `confidence`, or `insufficient_evidence`; no strict schema gate.
- Knockout/must-have rules: none.
- Reconnect/resume UX: no persisted client session resume flow.
- Per-question timer UI: none.
- PII retention/deletion workflow: none.
- PDF export: none.
- Observability: trace storage existed, but summary lacked latency percentiles (p50/p95/max) and TTFT distribution.

## What changed

### 1) RBAC ownership on session endpoints
- Added `_auth_from_request` and `_require_session_access` in `server/app.py`.
- Policy: admin JWT can access any session; authenticated owner (`owner_user_id`) can access own session; anonymous candidate flow can access only with the matching session token; missing/wrong token denied.
- Applied to session endpoints: `GET /api/interview/{id}`, `GET /api/interview/{id}/progress`, `GET /api/interview/{id}/report`, `POST /api/interview/{id}/report`, `GET /api/interview/{id}/transcript`, plus answer/report/pdf/delete paths use same access control.
- Session creation binds `owner_user_id` when a JWT user creates the session; consent timestamp and retention metadata are stored.

### 2) Strict eval JSON schema validation
- Updated `server/interview/prompts.py` to require exact JSON schema: `score`, `confidence` (0..1), `insufficient_evidence` (bool), `evidence[]`, `feedback`, `strengths[]`, `improvements[]`.
- Updated `server/interview/answer_evaluator.py` with strict validation (`validate_evaluation_schema`): type/range checks, evidence required, insufficient-evidence score capping guardrail, one schema-repair retry, and safe fallback marked `insufficient_evidence=true` with confidence 0 on failure.

### 3) Knockout / must-have rules
- Added configurable `must_have` and `knockout_rules` to `server/rubric.json`.
- Added `evaluate_knockouts()` in `server/interview/scoring.py` (min overall, min skill score, integrity flag rule; recommendation + reasons + quality signals).
- `InterviewController.evaluate_interview()` now returns report summary with recommendation/knockout/quality fields and stores it in session state.
- Report payload/transcript now include recommendation, knockout reasons, confidence, insufficient-evidence, and evidence.

### 4) Reconnect/resume UX + per-question timer UI
- Client stores active session (`sessionId`, `sessionToken`) in localStorage.
- On load, client checks previous session and offers **Resume session / Discard**.
- Resume uses saved token to fetch progress/state and reconnects voice to the same session.
- Added per-question countdown timer (default 90s, from runtime config) that resets when question changes; visual warning near timeout.
- Progress/report/transcript calls now send `X-Session-Token`/token.

### 5) PII retention/deletion workflow
- Added `DELETE /api/interview/{session_id}/pii` (owner/admin+token access) to redact resume/JD/answers/name/email/events and mark `deleted_at`.
- Added admin `DELETE /api/admin/sessions/{session_id}/pii` and `POST /api/admin/retention/sweep?retention_days=...`.
- Admin UI has Delete PII action; audit log records deletion.

### 6) PDF export
- Added `GET /api/interview/{session_id}/report.pdf` (no external PDF dependency; minimal pure-Python PDF generator).
- Admin UI and candidate results UI expose PDF download.

### 7) Observability/latency metrics
- Enhanced `server/observability.py` summary with latency distributions: avg/p50/p95/max total latency and TTFT by component, plus recent error/window counts.
- Existing trace/turn-event endpoints remain admin-protected.

### 8) Tests / E2E
- Added `server/tests/test_hardening.py` covering RBAC ownership, schema validation, knockout behavior, PII deletion, PDF export, report payload fields.
- Added `server/tools/measure_quality.py` for measurable local quality gates.

## Measured results (after)

Source: `docs/quality_measurement_after.json` (local TestClient/static checks, no external LLM) and pytest runs.

| Metric | Before | After | Improvement |
|---|---:|---:|---:|
| Automated tests passing (server suite) | 27 passed, 19 skipped | 35 passed, 19 skipped | +8 passing tests (+29.6%) |
| Session endpoints blocked without auth/token (RBAC) | 0/5 enforced by ownership model (gap) | 5/5 blocked | +5 endpoints protected (+100 pp) |
| Admin access to owned/any session endpoints | not role-owned | 5/5 allowed | access control explicit |
| Owner token access to own session endpoints | token-only | 5/5 allowed | preserved compatible flow |
| Eval schema cases correctly accepted/rejected | 0/5 strict schema gate (no evidence/confidence/insufficient_evidence required) | 5/5 | +5 cases (+100 pp) |
| Knockout rule triggers on failing sample | not available | triggered=true, recommendation=no_pass | new safety gate |
| PII deletion workflow | not available | endpoint 200, deleted_at set, answers redacted, name cleared | new compliance control |
| PDF export | not available | HTTP 200, valid `%PDF`, 2000 bytes sample | new export capability |
| Observability latency metrics | avg only | includes latency_ms p50/p95/max + TTFT + by_component | richer diagnostics |

Notes on percentages: RBAC and schema-gate improvements are reported as percentage-point / coverage improvements from a missing control (0%) to enforced control (100%). Test improvement is +29.6% relative (8 more passing tests).

## Decisions
- **Session token + RBAC hybrid:** kept session-token access for anonymous invite candidates (no account) but added admin/owner RBAC checks. This closes cross-session access while preserving the existing flow.
- **Strict schema with safe fallback:** evaluator retries once on schema failure, then returns an explicit insufficient-evidence fallback instead of crashing report generation.
- **Confidence range strict 0..1:** rejected >1 values (instead of silently normalizing) to keep schema strict/measurable.
- **Knockout rules in rubric/config:** rules are data-driven (`rubric.json`) so companies can tune must-haves without code changes.
- **PII deletion as redaction:** redact stored PII fields but keep session/report skeleton for auditability; admin sweep supports retention.
- **PDF without new deps:** minimal pure-Python PDF to avoid deployment dependency risk.
- **Local measurable checks:** used deterministic TestClient/static checks for CI-friendly evidence; real LLM quality remains environment/model dependent.

## Failure cases / issues found and fixes
1. **PDF generator syntax/escaping bug:** first implementation broke Python string escaping (`\(`) and caused `SyntaxError`. Fixed by using safe `chr(92)` escaping.
2. **PDF endpoint name mismatch:** endpoint called `_render_transcript_md` but actual function was `_transcript_markdown` (`NameError`). Fixed.
3. **PII test assumption mismatch:** test expected `resume` in GET session payload; endpoint intentionally does not expose resume/JD. Adjusted test to verify `deleted_at` + redacted answers + cleared name (safer behavior).
4. **S
chema strictness decision:** initial validator accepted confidence >1 by normalizing; measurement flagged it. Changed to strict 0..1 rejection.
5. **Admin JS duplicate/shape drift:** admin page has evolved and contains some legacy UI paths; kept core admin report/PII/PDF actions working, but admin UI still needs a cleanup pass.
6. **Async pytest tests skipped:** 19 async tests skipped because `pytest-asyncio`/anyio plugin is not configured in this environment (preexisting).
7. **WebRTC full browser E2E not automated:** real browser/media/WebRTC negotiation is not run in this environment; covered by API flow tests, reconnect logic, and existing server-side turn/processor tests.

## Limitations / next steps
- Add true browser E2E (Playwright) for WebRTC join/reconnect/timer UX in a browser-capable CI.
- Add pytest-asyncio config so async tests run (currently skipped).
- Add per-question server-side time budget enforcement (currently UI timer + voice agent turn handling; server records events but does not hard-timeout per question).
- Move session/report storage to durable managed DB/storage for multi-instance deploys (SQLite is single-instance local durability).
- Add stronger auth key management (JWT secret rotation, longer secret in env, rate-limit login).
- Add explicit data-retention schedule job (cron) in deployment.
