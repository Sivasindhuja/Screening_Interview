# Testing and Fixes (Dec 17 2026)

## Tests run
- `python -m py_compile` on changed server files: PASS
- `pytest -q` (server): **18 passed, 19 skipped, 20 warnings**
- Red-team smoke (TestClient): **18/19 passed** (1 false-positive string check in script)
  - PASS: health/config, admin login, wrong password rejected, SQLi-style login rejected
  - PASS: admin endpoints require auth, bad token rejected
  - PASS: invite create/lookup, bogus invite 404
  - PASS: consent required for interview create
  - PASS: report/transcript blocked without token, blocked with wrong token, allowed with correct token
  - PASS: prompt-injection answer handled (stored as data, no crash/state break)
  - PASS: transcript returns plain text
  - PASS: large input handled (no crash)
- Live smoke (real Gemini API, selected model `gemini-3.5-flash-lite`): PASS
  - Admin login -> create role -> create invite -> invite lookup -> create interview (no JD, invite token, consent) -> answer -> report status -> observability summary
  - Result: interview created (6 questions), answer stored, report endpoint OK, trace recorded (TTFT/latency/cost).

## Issues found and targeted fixes

### 1) "Failed to fetch / 500" on interview creation
- **Observed:** create-interview failed with 500. Root causes: Gemini model unavailable for key (`404 model not found`) and Pipecat pipeline LLM call caused `signal only works in main thread` in API context.
- **Fix:** replaced question generation/evaluation with direct Gemini SDK calls; added model fallback; added clear 502 error message.
- **Model selection:** tested available models for the key; working: `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite-preview`, `gemini-3-flash-preview`. Set default to `gemini-3.5-flash-lite`.

### 2) UI showed raw JSON report
- **Observed:** admin report view rendered `JSON.stringify(...)` in a `<pre>`.
- **Fix:** render human-readable report (status/score cards, strengths/improvements, question-by-question answer+feedback).

### 3) Candidate flow inconsistent (JD pasted by candidate, mock-interview copy)
- **Observed:** candidate UI asked for JD and used mock-interview language; internal report shown to candidate.
- **Fix:** removed JD from candidate UI (company rubric/role config used). Updated copy to screening flow. Candidate end screen shows "Thank you, we'll get back to you soon" (no internal report). Admin sees reports.

### 4) Invite/admin flow not visible
- **Observed:** backend existed but no clear admin page.
- **Fix:** added `/admin` page (login, roles, invites, sessions/report view) and `/admin/observability` dashboard.

### 5) Observability partial
- **Observed:** logs only, no trace dashboard/TTFT/cost.
- **Fix:** added `traces`/`turn_events` tables, observability module, Gemini streaming with TTFT/latency/token/cost recording, admin observability API + dashboard.
- **Remaining:** full STT/TTS per-turn metrics and complete voice turn-event instrumentation.

## Remaining gaps
- Full STT/TTS turn-level latency metrics (mic->STT final, TTS first-byte/audio) not fully instrumented.
- Transcript is based on stored Q/A/evaluations, not raw timestamped STT turn log.
- Red-team automation is smoke-level, not a full payload/fuzz suite.
- Render free SQLite is ephemeral across redeploys (zero-cost tradeoff).

## Follow-up pass (remaining work completed)

### Additional instrumentation
- Added turn-event instrumentation in `interview_processor.py`: `stt_final` (text + VAD->STT latency), `vad_user_stopped`, `tts_playback_started`, `tts_playback_stopped` (TTS duration), `turn_decision`, `answer_submitted`, `interview_completed`.
- Added latency traces to observability store: `stt_final` (vad_stop_to_stt_final ms, Deepgram model label) and `tts_playback` (duration ms, chars).
- Report generation records `report_ready` turn event.
- Session creation now passes session_id into question generation so traces can be associated.

### Transcript
- Transcript JSON now includes `turn_events` (timestamped).
- Transcript markdown includes a timestamped turn-events section.
- Admin report view loads and displays turn events.

### Deeper red-team/fuzz matrix
- Added `server/tests/test_redteam_api.py` (pytest, no real LLM) and `server/redteam_matrix.py` (runnable matrix).
- Matrix covers: admin auth, wrong password, SQLi-style login, bad/missing admin token, observability auth, role/invite flow, bogus invite, consent required, empty/oversized resume, oversized name/email, session token missing/wrong enforcement, prompt-injection/xss/SQLi payloads stored as plain data (no crash/state break), transcript JSON/turn-events.
- Result: **23/23 PASS** (`python server/redteam_matrix.py`).

### Targeted fix found by matrix
- **Issue:** candidate name/email length was not validated.
- **Fix:** reject `candidate_name > 120` chars and `candidate_email > 200` chars.

### Full test status
- `pytest -q`: **27 passed, 19 skipped, 23 warnings**.
- `python server/redteam_matrix.py`: **23/23 passed**.
- Mock E2E smoke (admin role/invite/create/answer/report/transcript/observability/security): **PASS**.

### Remaining limitations (explicit)
- STT/TTS latency is measured at pipeline-frame level (VAD-stop->STT-final, TTS playback duration). It does not include external network audio capture latency or Deepgram internal first-byte unless exposed by frames.
- Turn-event instrumentation covers key interview events; full per-audio-frame telemetry would require deeper Pipecat hooks.
- Red-team suite is an automated smoke/matrix, not a full fuzzing/LLM-jailbreak scoring harness.
- Render free SQLite is ephemeral across redeploys (zero-cost tradeoff).
