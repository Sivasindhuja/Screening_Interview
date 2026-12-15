# Interview Agent (Voice Screening MVP)

A voice-first AI screening interview agent built with **Pipecat + Deepgram + Gemini + FastAPI**.

It runs a ~10-minute first-round screening: generates role/resume-based questions, conducts a voice interview, handles turn-taking, and produces a post-interview evaluation report based on a configurable rubric.

> This is a **screening aid**, not an automated hiring decision system.

## What it does

- Candidate uploads/pastes resume + job description and clicks **Join interview**.
- Backend generates screening questions using `server/rubric.json` (company-configurable focus areas + weightage).
- Voice agent asks questions, listens, and decides when to move on.
- If an answer is incomplete/half-finished, the agent asks once if the candidate wants to add more before moving on.
- After the interview, answers are evaluated against the rubric and a report is generated.

## Repo structure

- `client/` — static frontend (upload + Meet-style interview UI)
- `server/bot.py` — Pipecat voice runner (WebRTC) + mounted REST API (single-service deploy entrypoint)
- `server/app.py` — FastAPI REST API (create interview, report, progress)
- `server/interview/` — question generation, turn routing, evaluation, scoring, state
- `server/rubric.json` — **company rubric/config** (edit this / populate from Google Form)
- `docs/DECISIONS.md` — implementation decisions and change log

## Rubric config (`server/rubric.json`)

Controls:
- role name / duration / question count
- focus areas to test + weightage
- agent instructions (screening behavior)
- scoring bands

This is the file to update from a Google Form response (form -> JSON mapping).

### Google Form -> rubric.json

Map a form export/response into the rubric:

```bash
python server/tools/form_to_rubric.py --input server/tools/sample_form_response.json --output server/rubric.json
```

Supports JSON (single object / array / `{responses:[...]}`) and CSV exports. See `server/tools/sample_form_response.json` for the expected shape.

## Local run

```bash
cd server
pip install -r requirement.txt
```

Create `.env` from `.env.example`:

```env
GOOGLE_API_KEY=...
DEEPGRAM_API_KEY=...
GEMINI_MODEL=gemini-2.5-flash-lite
```

Run the single service (API + WebRTC + UI):

```bash
cd server
python bot.py --host 0.0.0.0 --port 7860 --transport webrtc
```

Open: `http://localhost:7860/app`

## Deployment (Vercel + Render)

### Render (backend, single service)
- Deploy this repo as a **Docker web service**.
- Uses `Dockerfile` / `render.yaml`.
- Set env vars: `GOOGLE_API_KEY`, `DEEPGRAM_API_KEY`, `GEMINI_MODEL`, `ALLOWED_ORIGINS` (your Vercel URL).

### Vercel (frontend)
- Deploy the `client/` folder as a static project.
- Set `client/config.js`:

```js
window.APP_CONFIG = {
  API_BASE: "https://your-render-service.onrender.com",
  VOICE_BASE: "https://your-render-service.onrender.com"
};
```

Then open the Vercel URL and click **Join interview**.

## Notes / safety

- Candidate speech/answers are treated as untrusted input; prompts include prompt-injection guardrails.
- No auth (demo scope). Do not expose publicly without auth/rate limits/retention controls.
- `.env` is gitignored; never commit secrets. If a key was exposed locally, rotate it.
- Session/report storage is temp-file based (demo). Use a DB for production.

## Tests

```bash
cd server
pytest -q
```
