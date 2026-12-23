# Interview Screening Agent (Voice MVP)

A voice-first AI screening agent that runs a ~10-minute first-round technical screening from a candidate resume and a company rubric, then produces an evidence-based evaluation report.

> **Screening aid, not an automated hiring decision system.** Human review is required before any hiring decision.

**Live demo:** https://screeninginterviewui.vercel.app  
**Backend (Render):** https://screening-interview-059e.onrender.com

## Problem

First-round screening is repetitive and inconsistent: recruiters spend time asking baseline questions, candidates wait for scheduling, and feedback is often unstructured. The goal of this project is to automate the *screening* step (not the hiring decision) with a consistent rubric-driven interview and an auditable report.

## User

- **Candidate:** joins a short voice screening, answers role-fundamental questions.
- **Recruiter/admin:** configures role/rubric, creates invite links, reviews transcript/report, exports PDF, manages PII retention.

## Input / Output

**Input**
- Candidate resume (PDF/DOCX/TXT or pasted text)
- Role context (company-configured rubric/JD; candidate does not see hidden questions)
- Live voice answers (speech-to-text)

**Output**
- Real-time voice interview (question-by-question)
- Structured report: per-question score, confidence, insufficient-evidence flag, evidence quotes/observations, feedback, strengths/improvements
- Recommendation + knockout/must-have rule results
- Transcript/report (Markdown) and PDF export

## How it works

1. Candidate uploads resume and gives consent.
2. Backend generates screening questions using `server/rubric.json` (or role rubric from admin) with Gemini.
3. Pipecat voice pipeline runs the interview: Deepgram STT -> turn router/controller -> Deepgram TTS (WebRTC).
4. Turn router handles real interview behavior: barge-in, repeats, "wait", clarifications, candidate questions, skip, incomplete-answer follow-up (one retry), and end.
5. After completion, answers are batch-evaluated against the rubric with strict JSON schema validation.
6. Scoring applies weighted scores + knockout/must-have rules and produces a recommendation for human review.

## Architecture

```text
client/ (static UI, Vercel)
  -> FastAPI API (session/report/admin)
  -> Pipecat WebRTC voice runner (bot.py)
      -> Deepgram STT/TTS
      -> Gemini (question generation, turn routing, answer evaluation)
  -> SQLite (sessions, users/invites/audit, traces/turn events)
```

Key files:
- `client/` — candidate UI + admin UI (static)
- `server/bot.py` — single-service entrypoint (WebRTC + mounted REST API)
- `server/app.py` — session/report endpoints, RBAC ownership checks, PDF export, PII deletion
- `server/interview/` — question generation, turn routing, evaluation, scoring, state
- `server/rubric.json` — company rubric (focus areas, weights, knockout rules)
- `server/observability.py` — traces/latency metrics
- `docs/` — decisions, hardening evidence, journey/failure cases

## Evaluation & quality (measured)

This project treats evaluation as part of the system, not an afterthought.

**Automated checks (local, no external LLM):**
- `35 passed, 19 skipped` (`cd server && python -m pytest tests -q`)
- Baseline before hardening pass: `27 passed, 19 skipped` (+8 tests, +29.6%)

**Measured hardening gates (`docs/quality_measurement_after.json`):**

| Metric | Before | After | Improvement |
|---|---:|---:|---:|
| Session endpoint RBAC ownership enforced | 0/5 | 5/5 | +100 pp |
| Strict eval schema cases accepted/rejected correctly | 0/5 (no schema gate) | 5/5 | +100 pp |
| Knockout/must-have rule evaluation | absent | triggered correctly on failing sample | implemented |
| PII deletion workflow | absent | endpoint verified (redacted + audit path) | implemented |
| PDF report export | absent | valid `%PDF` response | implemented |
| Observability latency metrics | averages only | p50/p95/max + TTFT by component | implemented |

Local validation micro-benchmark (30 samples, schema + knockout): avg 0.0102 ms, p95 0.0154 ms.

> Note: LLM answer quality depends on model/prompt/runtime and should be measured with a labeled golden dataset over time. The repo includes deterministic hardening/e2e checks and observability hooks for that next step.

## Production-minded controls

- **RBAC/ownership:** admin can access any session; owner/candidate token access is scoped to the session; unauthenticated access blocked.
- **Prompt-injection handling:** resume/JD/candidate utterances treated as untrusted data; turn router and evaluator include guardrails.
- **Strict evaluation schema:** evaluator validates JSON (evidence/confidence/insufficient_evidence) with repair retry and safe fallback.
- **Human-in-the-loop:** report is a screening aid; knockout/recommendation is for reviewer support, not auto-hire.
- **Observability:** trace/turn-event storage, latency/TTFT summary (`/api/admin/observability/summary`).
- **PII controls:** consent required, session token access, PII delete endpoint, admin retention sweep.
- **Auditability:** invite/auth/session events logged.

## API (selected)

- `POST /api/interview/create` — create session (consent required)
- `POST /api/interview/{id}/answer` — submit answer (text/API flow)
- `GET /api/interview/{id}/progress` — live progress (for reconnect/polling)
- `GET/POST /api/interview/{id}/report` — report status/generation
- `GET /api/interview/{id}/transcript` — Markdown transcript
- `GET /api/interview/{id}/report.pdf` — PDF export
- `DELETE /api/interview/{id}/pii` — redact PII
- `/api/admin/*` — login, roles, invites, sessions, observability, retention sweep

## Run locally

```bash
cd server
pip install -r requirement.txt
```

Create `.env` from `.env.example`:

```env
GOOGLE_API_KEY=...
DEEPGRAM_API_KEY=...
GEMINI_MODEL=gemini-flash-lite-latest
JWT_SECRET=change-me
```

Run (API + WebRTC + UI):

```bash
cd server
python bot.py --host 0.0.0.0 --port 7860 --transport webrtc
```

Open: `http://localhost:7860/app`

## Tests

```bash
cd server
pytest -q
python tools/measure_quality.py
```

## Deploy

- **Backend:** Render Docker service (`Dockerfile`, `render.yaml`), set `GOOGLE_API_KEY`, `DEEPGRAM_API_KEY`, `GEMINI_MODEL`, `JWT_SECRET`, `ALLOWED_ORIGINS`.
- **Frontend:** Vercel static deploy from `client/`; set `client/config.js` `API_BASE`/`VOICE_BASE` to Render URL.

## Limitations

- Real LLM quality/latency varies by provider/model/network; production should run golden-set evals and regression checks before prompt/model changes.
- Browser WebRTC end-to-end automation is not included in CI (API/flow tests are). Manual smoke test recommended after deploy.
- 19 async tests are skipped in this environment because pytest-asyncio plugin is not configured.
- SQLite storage is suitable for demo/single-instance; multi-instance production needs managed DB/object storage.
- Report is assistive; it can be wrong or incomplete. Use human review and knockout rules as guardrails.

## Docs

- `docs/HARDENING_JOURNEY.md` — journey, decisions, measured results, failure cases
- `docs/quality_measurement_after.json` — machine-readable measurement output
- `docs/DECISIONS.md` / `docs/GAPS_AND_DEPLOY.md` — prior implementation notes
