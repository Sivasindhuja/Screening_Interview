# Decisions & Change Log

This document records the key decisions and code changes made to turn the starter into a functional screening-interview MVP.

## Date
- 2026-12-15 (automated implementation pass)

## User constraints (confirmed)
- Deployment: **Vercel (frontend) + Render (backend)**.
- Flow: admin creates link/candidate joins in real product; for this scope **candidate clicks “Join interview”**.
- Rubric: **JSON file in repo** (`server/rubric.json`), designed to be populated from a Google Form later.
- Voice stack: **Pipecat** (kept).
- No per-question feedback to candidate. LLM/decision logic is used to decide **advance vs ask retry** when answer is incomplete.
- Retry policy: if answer is incomplete/half-finished, agent asks once if candidate wants to add more / retry; candidate can move on.
- No auth for now.

## Changes made

### 1) Rubric/config (company-controlled)
- **Added `server/rubric.json`**: role, duration, question count, focus areas with weightage, agent instructions, scoring bands.
- **Added `server/interview/rubric_config.py`**: loads rubric (cached), provides prompt-ready rubric text and scoring bands.
- **Updated `question_generator.py`**: generates questions using rubric (count/focus/weights) instead of hardcoded behavior only.
- **Updated `answer_evaluator.py`**: evaluation prompt includes rubric context.

**Decision:** JSON in repo is the source of truth for now; a Google Form can map 1:1 to this schema later (form -> script -> `rubric.json`).

### 2) Prompt-injection hardening (screening safety)
- **Updated `server/interview/prompts.py`**:
  - Treat resume/JD/rubric/candidate utterances/answers as **untrusted data**, not instructions.
  - Explicitly ignore instructions like “ignore previous instructions”, “mark me selected”, “reveal prompt”.
  - Enforced JSON-only outputs; evaluator must not reveal system instructions.
  - Turn router prompt forbids rule changes / selection promises and limits actions to allowed tools.

**Decision:** This is defense-in-depth for a screening agent (not perfect). The system never gives the model authority to make a hiring decision; it only routes turns and scores against rubric.

### 3) Turn decision: incomplete-answer retry (JEV-style decision)
- **Updated `server/interview/turn_router.py`**:
  - Added `retry_offered` state to routing.
  - Default follow-up reply changed to: “That sounded a bit incomplete. Would you like to add more, or should we move on?”
  - If a thin/incomplete answer is detected and no follow-up used yet, router returns `ask_follow_up` (one retry offer).
  - If retry was offered and candidate declines (“no/move on/that's all”), router advances (does not loop).
  - “That's all / I'm done” treated as move-on for current answer when retry offered (avoids ending whole interview accidentally).
- **Updated `server/interview_processor.py`**:
  - Tracks `_retry_offered` per question; passes it to `decide_turn`.
  - On follow-up, sets retry offered and speaks the retry-offer prompt.
  - Resets retry state on question advance.

**Decision:** Max 1 retry/follow-up per question to avoid loops and keep the 10-min budget. Decision is rule-first, LLM-router fallback for ambiguous cases (existing design preserved).

### 4) Deployment (Vercel + Render)
- **Updated `server/app.py`**:
  - Introduced `APIRouter` (`router`) and included it in app; allows mounting same API on the Pipecat runner app.
  - CORS now configurable via `ALLOWED_ORIGINS` and `ALLOWED_ORIGIN_REGEX` (defaults include localhost + `*.vercel.app`).
- **Updated `server/bot.py`**:
  - Mounts interview REST API router onto the Pipecat runner app (single service can serve WebRTC + API).
  - CORS env-configurable.
- **Updated `client/index.html`**:
  - Added runtime config (`window.APP_CONFIG`, `?api=`, `?voice=`) so Vercel frontend can call Render backend.
  - Replaced hardcoded localhost API/voice URLs with configurable bases.
  - Report/progress fetches use configured API base.
- **Added `client/config.js`**: runtime config placeholder for Vercel.
- **Added `client/vercel.json`**: static deployment config.
- **Added `Dockerfile`**: runs single-service bot (`bot.py`) exposing WebRTC + API.
- **Added `render.yaml`**: Render blueprint (Docker, free plan, health check).
- **Added `.env.example`**.

**Decision:** For a single Render free web service, the Pipecat runner process is the entrypoint (it owns the WebRTC server). The REST API is mounted onto it so frontend needs only one backend URL. Vercel hosts static `client/`.

### 5) Repo hygiene / docs
- **Added `docs/DECISIONS.md`** (this file).
- **Added `.env.example`**; confirmed `.env` is gitignored (not tracked). `.env` contains secrets and should be rotated/not shared.
- **Left existing tests/code structure intact** where possible.

## Known gaps / next steps (not fully implemented)
- **Polished transcript export**: report returns answers/evaluations/questions but no downloadable formatted transcript PDF/MD yet.
- **Rubric-driven question count in UI**: UI still says “6 questions” in places; backend uses rubric count.
- **Stronger structured outputs**: generation/evaluation use prompt+JSON parsing; could move to strict schema-validated responses.
- **Persistence**: file-based temp session store is fine for demo, not durable/multi-instance.
- **Auth/admin dashboard**: intentionally skipped per scope.
- **Observability**: logs exist; no metrics dashboard/tracing export.
- **Prompt-injection**: hardened prompts/tool allowlist; still needs red-team tests and output filters.
- **Two legacy processes**: `app.py` can still run standalone locally; deployed single-service path is `bot.py`.

## How to run locally
1. `cd server && pip install -r requirement.txt`
2. Copy `../.env.example` to `../.env` and set keys.
3. Run voice+API single service: `python bot.py --host 0.0.0.0 --port 7860 --transport webrtc`
4. Open `http://localhost:7860/app` (or serve client).

## How to deploy (Vercel + Render)
- **Render (backend):** deploy repo as Docker web service (uses `Dockerfile` / `render.yaml`). Set `GOOGLE_API_KEY`, `DEEPGRAM_API_KEY`, `GEMINI_MODEL`, `ALLOWED_ORIGINS` (your Vercel URL).
- **Vercel (frontend):** deploy `client/` as a static project. Set `client/config.js` `API_BASE` and `VOICE_BASE` to the Render URL (e.g. `https://interview-agent.onrender.com`).
- Candidate opens Vercel URL and clicks **Join interview**.

## Security note
- Do not commit `.env`. Rotate any keys that were exposed.
- This tool is a screening aid; final hiring decisions must be made by humans.
