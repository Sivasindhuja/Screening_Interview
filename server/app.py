import os
import uuid
import json
import pathlib
import asyncio
import time
import tempfile
from copy import deepcopy
from typing import Optional

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, APIRouter, Request, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, FileResponse, Response, PlainTextResponse
from loguru import logger
from dotenv import load_dotenv

load_dotenv()

from interview.controller import InterviewController
from interview.state import InterviewState
from session_store import save_session, load_session, acquire_report_lock, release_report_lock
from db import init_db
from auth import seed_demo_users
from admin_api import router as admin_router

router = APIRouter()
app = FastAPI(title="Voxal — 10-min Screening Interview")

# DB init (safe for demo)
try:
    init_db()
    seed_demo_users()
except Exception as _e:
    logger.warning(f"DB init at import failed: {_e}")

# Simple in-memory rate limit (demo/no-auth). Not multi-instance.
_rate: dict[str, list[float]] = {}

def _rate_limit(request: Request, key: str, limit: int, window_s: int = 60):
    ip = (request.client.host if request.client else 'unknown') or 'unknown'
    now = time.time()
    bucket = _rate.setdefault(f'{key}:{ip}', [])
    cutoff = now - window_s
    while bucket and bucket[0] < cutoff:
        bucket.pop(0)
    if len(bucket) >= limit:
        raise HTTPException(429, f"Rate limit exceeded. Try again in a minute.")
    bucket.append(now)

def _auth_from_request(request: Request) -> dict | None:
    auth = request.headers.get("Authorization", "")
    if not auth.lower().startswith("bearer "):
        return None
    token = auth.split(" ", 1)[1].strip()
    if not token:
        return None
    try:
        from auth import decode_token
        return decode_token(token)
    except Exception:
        return None


def _require_session_access(request: Request, state: InterviewState, token: str | None = None):
    # RBAC ownership: admin can access any session; owner user can access own session;
    # anonymous candidate can access only with matching session token.
    user = _auth_from_request(request)
    if user:
        if user.get("role") == "admin":
            request.state.user = user
            return user
        if getattr(state, "owner_user_id", None) and user.get("sub") == state.owner_user_id:
            request.state.user = user
            return user
        if getattr(state, "owner_user_id", None):
            raise HTTPException(status_code=403, detail="Forbidden: not session owner")
        request.state.user = user
    expected = getattr(state, 'access_token', None)
    supplied = token or request.headers.get("X-Session-Token") or request.query_params.get("token")
    if expected and supplied == expected:
        return user
    if expected and supplied != expected:
        raise HTTPException(status_code=401, detail='Invalid or missing session token')
    # legacy session without token: require admin or authenticated user
    if user and user.get("role") in ("admin", "recruiter", "candidate"):
        return user
    raise HTTPException(status_code=401, detail='Authentication required')


def _require_session_token(state, token: str | None, request: Request | None = None):
    # Backward-compatible wrapper; prefer _require_session_access.
    if request is None:
        expected = getattr(state, 'access_token', None)
        if not expected:
            return
        if not token or token != expected:
            raise HTTPException(403, "Invalid or missing session token")
        return
    return _require_session_access(request, state, token)


def _allowed_origins():
    raw = os.getenv("ALLOWED_ORIGINS", "")
    origins = [o.strip() for o in raw.split(",") if o.strip()]
    defaults = [
        "http://localhost:8000", "http://127.0.0.1:8000",
        "http://localhost:7860", "http://127.0.0.1:7860",
        "http://localhost:3000", "http://127.0.0.1:3000",
    ]
    for o in defaults:
        if o not in origins:
            origins.append(o)
    # Allow Vercel preview domains if specified via wildcard flag
    return origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins(),
    allow_origin_regex=os.getenv("ALLOWED_ORIGIN_REGEX", r"https://.*\.vercel\.app"),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory store: session_id -> InterviewState
sessions: dict[str, InterviewState] = {}
controller = InterviewController()

# Dedupe: if same resume+JD received within 60s (e.g. client double-fire), reuse same generation
_generation_cache: dict[str, tuple[float, InterviewState]] = {}
_generation_locks: dict[str, asyncio.Lock] = {}
_report_locks: dict[str, asyncio.Lock] = {}

CLIENT_DIR = pathlib.Path(__file__).parent.parent / "client"
SERVER_DIR = pathlib.Path(__file__).parent

# ---------- helpers ----------
async def extract_text_from_upload(file: UploadFile) -> str:
    name = file.filename or ""
    data = await file.read()
    suffix = pathlib.Path(name).suffix.lower()

    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
            import io
            reader = PdfReader(io.BytesIO(data))
            text = "\n".join([p.extract_text() or "" for p in reader.pages])
            stripped = text.strip()
            if stripped:
                return stripped
            raise ValueError("Could not extract text from PDF.")
        except Exception as e:
            logger.warning(f"pypdf failed for {name}: {e}")
            raise HTTPException(400, f"Could not extract text from PDF '{name}': {e}")

    if suffix == ".docx":
        try:
            import docx
            import io
            doc = docx.Document(io.BytesIO(data))
            text = "\n".join([p.text for p in doc.paragraphs])
            stripped = text.strip()
            if stripped:
                return stripped
            raise ValueError("Could not extract text from DOCX.")
        except HTTPException:
            raise
        except Exception as e:
            logger.warning(f"docx parse failed for {name}: {e}")
            raise HTTPException(400, f"Could not extract text from DOCX '{name}': {e}")

    if suffix == ".doc":
        raise HTTPException(400, f"Legacy .doc format is not supported for '{name}' — please upload .docx or PDF.")

    try:
        return data.decode("utf-8")
    except Exception:
        return data.decode("utf-8", errors="ignore")


def _get_session(session_id: str) -> InterviewState | None:
    """Try disk first (bot writes), fallback to in-memory."""
    state = load_session(session_id)
    if state is not None:
        sessions[session_id] = state
        return state
    return sessions.get(session_id)


def _write_latest_interview(resume: str, jd: str):
    """Write latest resume/JD so the Pipecat bot (voice mode) can pick it up. Debug only — session_id is authoritative."""
    payload = {"resume": resume, "job_description": jd}
    tmp_path = pathlib.Path(tempfile.gettempdir()) / "latest_interview.json"
    for p in [SERVER_DIR / "latest_interview.json", tmp_path]:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            logger.debug(f"Wrote latest interview to {p}")
        except Exception as e:
            logger.warning(f"Failed to write {p}: {e}")

# ---------- API ----------
@router.get("/api/health")
async def health():
    return {"status": "ok", "sessions": len(sessions)}


@router.get("/api/config")
async def get_config():
    """Public config for frontend (no secrets)."""
    from interview.rubric_config import load_rubric
    rubric = load_rubric()
    interview = rubric.get("interview") or {}
    return {
        "role_name": rubric.get("role_name", "Screening Interview"),
        "duration_minutes": interview.get("duration_minutes", 10),
        "question_count": interview.get("question_count", 6),
        "focus_areas": [{"name": a.get("name"), "weight": a.get("weight")} for a in (rubric.get("focus_areas") or [])],
    }


@router.api_route("/api/offer", methods=["GET", "POST", "OPTIONS", "PATCH"])
async def offer_hint():
    """Hint when UI hits app server (8000) instead of voice runner (7860)."""
    return JSONResponse(
        {"detail": "Voice runner not running on this port. Start `python server/bot.py` (WebRTC on :7860). UI should POST to http://localhost:7860/api/offer"},
        status_code=503,
    )


@router.post("/api/extract")
async def extract(request: Request, file: UploadFile = File(...)):
    """Extract text from an uploaded file (pdf/docx/txt) — used by voice UI before WebRTC."""
    _rate_limit(request, "extract", limit=30, window_s=300)
    try:
        max_bytes = int(os.getenv("MAX_UPLOAD_MB", "5")) * 1024 * 1024
        data = await file.read()
        if len(data) > max_bytes:
            raise HTTPException(413, f"File too large (max {max_bytes // (1024*1024)} MB)")
        # reuse parser by constructing a fake UploadFile-like flow
        name = file.filename or ""
        suffix = pathlib.Path(name).suffix.lower()
        # parse from bytes
        if suffix == ".pdf":
            from pypdf import PdfReader
            import io
            reader = PdfReader(io.BytesIO(data))
            text = "\n".join([p.extract_text() or "" for p in reader.pages]).strip()
            if not text:
                raise HTTPException(400, f"Could not extract text from PDF '{name}'.")
            return {"text": text, "filename": file.filename}
        if suffix == ".docx":
            import docx, io
            doc = docx.Document(io.BytesIO(data))
            text = "\n".join([p.text for p in doc.paragraphs]).strip()
            if not text:
                raise HTTPException(400, f"Could not extract text from DOCX '{name}'.")
            return {"text": text, "filename": file.filename}
        if suffix == ".doc":
            raise HTTPException(400, f"Legacy .doc format is not supported for '{name}' — please upload .docx or PDF.")
        try:
            text = data.decode("utf-8")
        except Exception:
            text = data.decode("utf-8", errors="ignore")
        return {"text": text, "filename": file.filename}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Extract failed: {e}")


@router.post("/api/interview/create")
async def create_interview(
    request: Request,
    resume_file: Optional[UploadFile] = File(None),
    jd_file: Optional[UploadFile] = File(None),
    resume_text: Optional[str] = Form(None),
    jd_text: Optional[str] = Form(None),
    consent: Optional[str] = Form(None),
    invite_token: Optional[str] = Form(None),
    candidate_name: Optional[str] = Form(None),
    candidate_email: Optional[str] = Form(None),
):
    """
    Create a new screening interview.

    Accepts either:
      - resume_file (pdf/docx/txt) OR resume_text
      - jd_file (pdf/docx/txt) OR jd_text

    At least one resume source and one JD source must be provided.
    """
    resume = ""
    jd = ""

    if resume_file and resume_file.filename:
        resume = await extract_text_from_upload(resume_file)
    elif resume_text and resume_text.strip():
        resume = resume_text.strip()

    if jd_file and jd_file.filename:
        jd = await extract_text_from_upload(jd_file)
    elif jd_text and jd_text.strip():
        jd = jd_text.strip()

    if not resume:
        raise HTTPException(400, "Resume is required — upload a file or paste text.")
    if not jd:
        # Default to rubric role description (company-configured screening)
        try:
            from interview.rubric_config import load_rubric, rubric_for_prompt
            r = load_rubric()
            jd = rubric_for_prompt(r)
        except Exception:
            jd = "General screening interview for the configured role."
    if str(consent).lower() not in {"1","true","yes","on"}:
        raise HTTPException(400, "Consent is required before starting the interview.")

    if len(resume) > 15000:
        raise HTTPException(400, "Resume too long (max 15000 characters)")
    if len(jd) > 15000:
        raise HTTPException(400, "Job description too long (max 15000 characters)")
    if candidate_name and len(candidate_name) > 120:
        raise HTTPException(400, "Candidate name too long (max 120 characters)")
    if candidate_email and len(candidate_email) > 200:
        raise HTTPException(400, "Candidate email too long (max 200 characters)")
    resume = resume[:15000]
    jd = jd[:15000]
    _rate_limit(request, "create_interview", limit=15, window_s=300)

    logger.info(f"Creating interview — resume {len(resume)} chars, JD {len(jd)} chars")

    invite_id = None
    role_id = None
    role_name = None
    role_rubric = None
    if invite_token:
        try:
            from db import get_conn, _q, now as db_now
            with get_conn() as conn:
                cur = conn.cursor()
                cur.execute(_q("SELECT id,email,candidate_name,role_id,role_name,rubric_json,expires_at,used_at,revoked_at FROM invites WHERE token=?"), (invite_token,))
                row = cur.fetchone()
                if not row:
                    raise HTTPException(404, "Invite not found")
                inv = dict(row)
                if inv.get('revoked_at'):
                    raise HTTPException(410, "Invite revoked")
                if inv.get('expires_at') and float(inv['expires_at']) < db_now():
                    raise HTTPException(410, "Invite expired")
                invite_id = inv['id']
                role_id = inv.get('role_id')
                role_name = inv.get('role_name')
                try:
                    role_rubric = json.loads(inv.get('rubric_json') or '{}') or None
                except Exception:
                    role_rubric = None
                if not candidate_email and inv.get('email'):
                    candidate_email = inv.get('email')
                if not candidate_name and inv.get('candidate_name'):
                    candidate_name = inv.get('candidate_name')
            # load role details
            if role_id:
                with get_conn() as conn:
                    cur = conn.cursor()
                    cur.execute(_q("SELECT name,jd_text,rubric_json FROM roles WHERE id=?"), (role_id,))
                    rr = cur.fetchone()
                    if rr:
                        rr = dict(rr)
                        role_name = role_name or rr.get('name')
                        if not role_rubric:
                            try:
                                role_rubric = json.loads(rr.get('rubric_json') or '{}') or None
                            except Exception:
                                role_rubric = None
                        if rr.get('jd_text'):
                            jd = rr.get('jd_text')
        except HTTPException:
            raise
        except Exception as e:
            logger.warning(f"Invite lookup failed: {e}")

    # Company-configured screening: do not rely on candidate-provided JD.
    if role_rubric:
        try:
            from interview.rubric_config import rubric_for_prompt
            jd = rubric_for_prompt(role_rubric)
        except Exception:
            pass
    else:
        try:
            from interview.rubric_config import load_rubric, rubric_for_prompt
            jd = rubric_for_prompt(load_rubric())
        except Exception:
            jd = jd or "General screening interview for the configured role."

    import hashlib, time
    pre_session_id = str(uuid.uuid4())
    cache_key = hashlib.sha256(f"{resume}\n---\n{jd}".encode()).hexdigest()
    now = time.time()
    cached = _generation_cache.get(cache_key)
    if cached and (now - cached[0] < 60):
        logger.info("Dedup: reusing cached interview for same resume/JD within 60s")
        state = deepcopy(cached[1])
    else:
        lock = _generation_locks.setdefault(cache_key, asyncio.Lock())
        async with lock:
            cached2 = _generation_cache.get(cache_key)
            if cached2 and (time.time() - cached2[0] < 60):
                logger.info("Dedup (locked): reusing cached interview")
                state = deepcopy(cached2[1])
            else:
                try:
                    state = await controller.create_interview(resume=resume, job_description=jd, rubric=role_rubric, session_id=pre_session_id)
                except Exception as e:
                    logger.exception(f"Question generation failed: {e}")
                    raise HTTPException(502, f"Could not generate screening questions. Check model/API key configuration. ({str(e)[:180]})")
                if not state or not state.questions:
                    raise HTTPException(500, "LLM failed to generate screening questions")
                _generation_cache[cache_key] = (time.time(), state)
                state = deepcopy(state)
                for k, (ts, _) in list(_generation_cache.items()):
                    if time.time() - ts > 300:
                        _generation_cache.pop(k, None)
                        _generation_locks.pop(k, None)

    session_id = pre_session_id
    import secrets
    state.access_token = secrets.token_urlsafe(24)
    state.created_at = time.time()
    state.updated_at = time.time()
    state.invite_id = invite_id
    state.role_id = role_id
    state.role_name = role_name
    state.candidate_name = (candidate_name or "").strip() or None
    state.candidate_email = (candidate_email or "").strip() or None
    state.rubric = role_rubric
    state.consent_recorded_at = time.time()
    state.retention_days = int(os.getenv('PII_RETENTION_DAYS', '30') or 30)
    # bind owner if authenticated
    user = _auth_from_request(request)
    if user and user.get('sub'):
        state.owner_user_id = user.get('sub')
        if not state.candidate_email:
            state.candidate_email = user.get('email')
        if not state.candidate_name:
            state.candidate_name = user.get('name')
    sessions[session_id] = state
    save_session(session_id, state)
    # mark invite used
    if invite_id:
        try:
            from db import get_conn, _q, now as db_now
            with get_conn() as conn:
                cur = conn.cursor()
                cur.execute(_q("UPDATE invites SET used_at=?, session_id=? WHERE id=? AND used_at IS NULL"), (db_now(), session_id, invite_id))
        except Exception as e:
            logger.warning(f"Failed to mark invite used: {e}")

    _write_latest_interview(resume, jd)

    # Do NOT leak questions to candidate before interview. Voice runner loads them via session_id.
    return {
        "session_id": session_id,
        "session_token": state.access_token,
        "total": len(state.questions),
    }


@router.post("/api/interview/{session_id}/answer")
async def submit_answer(session_id: str, payload: dict, request: Request, token: str | None = None, x_session_token: str | None = Header(default=None, alias="X-Session-Token")):
    """
    REAL-TIME: store answer and return next question. No LLM eval.
    Body: { "answer": "..." }
    Returns: { next_question, done, progress }
    """
    state = _get_session(session_id)
    if not state:
        raise HTTPException(404, "Session not found. Create a new interview first.")
    _require_session_access(request, state, x_session_token or token)

    answer = (payload.get("answer") or "").strip()
    if not answer:
        raise HTTPException(400, "Answer must not be empty.")

    current = state.get_current_question()
    if current is None:
        return {
            "done": True,
            "message": "Interview already complete. Call /report to generate evaluation.",
        }

    next_q = await controller.submit_answer(state=state, answer=answer)
    save_session(session_id, state)

    if next_q is None:
        return {
            "done": True,
            "progress": {"current": len(state.questions), "total": len(state.questions)},
            "message": "Thank you. That was the last question. Generating your detailed report...",
            "answers": state.answers,
        }

    idx = state.current_question_index
    return {
        "done": False,
        "next_question": next_q,
        "progress": {"current": idx + 1, "total": len(state.questions)},
        "transition": "Thanks for your answer. Let's move to the next question.",
    }


def _report_payload(session_id: str, state: InterviewState) -> dict:
    strengths = []
    improvements = []
    for ev in state.evaluations or []:
        strengths.extend(ev.get("strengths") or [])
        improvements.extend(ev.get("improvements") or [])

    def dedupe(seq):
        seen = set()
        out = []
        for x in seq:
            if x not in seen:
                seen.add(x)
                out.append(x)
        return out

    summary = getattr(state, 'report_summary', None) or {}
    payload = {
        "session_id": session_id,
        "status": getattr(state, "report_status", "idle") or "idle",
        "is_complete": state.is_interview_complete(),
        "answered": len(state.answers),
        "total": len(state.questions),
        "final_score": state.final_score,
        "evaluations": state.evaluations,
        "answers": state.answers,
        "questions": state.questions,
        "strengths": dedupe(strengths)[:5],
        "improvements": dedupe(improvements)[:5],
        "error": getattr(state, "report_error", None),
        "candidate_name": getattr(state, 'candidate_name', None),
        "candidate_email": getattr(state, 'candidate_email', None),
        "role_name": getattr(state, 'role_name', None),
        "created_at": getattr(state, 'created_at', None),
        "updated_at": getattr(state, 'updated_at', None),
        "consent_recorded_at": getattr(state, 'consent_recorded_at', None),
        "deleted_at": getattr(state, 'deleted_at', None),
    }
    # include knockout/recommendation/evidence-quality summary when available
    for k in ["recommendation","recommendation_reason","knockout_triggered","knockout_hard_fail","knockout_reasons","skill_breakdown","quality","bands"]:
        if k in summary:
            payload[k] = summary[k]
    return payload


def _report_is_ready(state: InterviewState) -> bool:
    return bool(
        state.evaluations
        and state.final_score is not None
        and len(state.evaluations) >= len(state.answers)
        and len(state.answers) >= len(state.questions)
    )


async def _run_report(session_id: str, state: InterviewState) -> dict:
    state.report_status = "running"
    state.report_error = None
    save_session(session_id, state)
    try:
        report = await controller.evaluate_interview(state, session_id=session_id)
        state.report_status = "ready"
        save_session(session_id, state)
        try:
            from observability import record_turn_event
            record_turn_event(session_id=session_id, event_type='report_ready', text=f"score={state.final_score}", meta={'final_score': state.final_score})
        except Exception:
            pass
        payload = _report_payload(session_id, state)
        payload["status"] = "ready"
        payload["final_score"] = report["final_score"]
        payload["evaluations"] = report["evaluations"]
        payload["strengths"] = report.get("strengths", [])
        payload["improvements"] = report.get("improvements", [])
        for k in ["recommendation","recommendation_reason","knockout_triggered","knockout_hard_fail","knockout_reasons","skill_breakdown","quality","bands"]:
            if k in report:
                payload[k] = report[k]
        return payload
    except Exception as e:
        state.report_status = "error"
        state.report_error = str(e)
        save_session(session_id, state)
        raise


def _transcript_markdown(session_id: str, state: InterviewState) -> str:
    from interview.rubric_config import load_rubric, scoring_bands
    rubric = load_rubric()
    bands = scoring_bands(rubric)
    lines = []
    lines.append(f"# Interview Screening Report")
    lines.append("")
    lines.append(f"- Session: `{session_id}`")
    lines.append(f"- Role: {rubric.get('role_name','Screening')}")
    lines.append(f"- Status: {getattr(state,'report_status','idle')}")
    lines.append(f"- Questions answered: {len(state.answers)}/{len(state.questions)}")
    if state.final_score is not None:
        score = state.final_score
        if score >= bands.get('strong_pass',75): rec = 'Strong Pass'
        elif score >= bands.get('pass',55): rec = 'Pass'
        elif score >= bands.get('borderline',40): rec = 'Borderline'
        else: rec = 'Needs Review'
        lines.append(f"- Final score: **{score}/100** ({rec})")
    if getattr(state,'report_error',None):
        lines.append(f"- Report note: {state.report_error}")
    lines.append("")
    lines.append("## Transcript & Evaluation")
    lines.append("")
    eval_by_q = {str(ev.get('question_id')): ev for ev in (state.evaluations or [])}
    for i, q in enumerate(state.questions or [], start=1):
        qid = str(q.get('id'))
        ans = next((a.get('answer') for a in (state.answers or []) if str(a.get('question_id')) == qid), None)
        if ans is None and i-1 < len(state.answers or []):
            ans = (state.answers[i-1] or {}).get('answer')
        ev = eval_by_q.get(qid)
        lines.append(f"### Q{i}. {q.get('question','')}")
        lines.append(f"- Skill: {q.get('skill','')}")
        lines.append(f"- Weight: {q.get('weight','')}")
        lines.append("")
        lines.append(f"**Candidate answer:** {ans or '_No answer recorded._'}")
        lines.append("")
        if ev:
            lines.append(f"**Score:** {ev.get('score',0)}/{q.get('weight','')}")
            lines.append(f"**Confidence:** {ev.get('confidence','n/a')} | **Insufficient evidence:** {ev.get('insufficient_evidence', False)}")
            evidence = ev.get('evidence') or []
            if evidence:
                lines.append("**Evidence:**")
                for e in evidence[:5]:
                    lines.append(f"- {e}")
            lines.append(f"**Feedback:** {ev.get('feedback','')}")
            strengths = ev.get('strengths') or []
            improvements = ev.get('improvements') or []
            if strengths:
                lines.append(f"**Strengths:** " + "; ".join(strengths))
            if improvements:
                lines.append(f"**Improvements:** " + "; ".join(improvements))
        else:
            lines.append("**Evaluation:** _Pending / not available._")
        lines.append("")
    # Knockout / recommendation
    summary = getattr(state, 'report_summary', None) or {}
    if summary:
        lines.append("## Recommendation & Knockout Checks")
        lines.append("")
        lines.append(f"- Recommendation: **{summary.get('recommendation','n/a')}**")
        lines.append(f"- Reason: {summary.get('recommendation_reason','')}")
        lines.append(f"- Knockout triggered: {summary.get('knockout_triggered', False)}")
        lines.append(f"- Hard fail: {summary.get('knockout_hard_fail', False)}")
        q = summary.get('quality') or {}
        lines.append(f"- Avg confidence: {q.get('avg_confidence','n/a')} | Insufficient-evidence answers: {q.get('insufficient_evidence_count','n/a')} | Integrity flags: {q.get('integrity_flags_count','n/a')}")
        reasons = summary.get('knockout_reasons') or []
        if reasons:
            lines.append("- Knockout reasons:")
            for r in reasons:
                lines.append(f"  - [{r.get('action')}] {r.get('reason')}")
        lines.append("")

    lines.append("## Summary")
    lines.append("")
    # aggregate
    strengths=[]; improvements=[]
    for ev in state.evaluations or []:
        strengths.extend(ev.get('strengths') or [])
        improvements.extend(ev.get('improvements') or [])
    def dedupe(seq):
        seen=set(); out=[]
        for x in seq:
            if x not in seen:
                seen.add(x); out.append(x)
        return out
    if dedupe(strengths):
        lines.append("**Strengths:** " + "; ".join(dedupe(strengths)[:8]))
    if dedupe(improvements):
        lines.append("**Areas to improve:** " + "; ".join(dedupe(improvements)[:8]))
    if not (dedupe(strengths) or dedupe(improvements)):
        lines.append("_No summary available yet._")
    lines.append("")
    lines.append("---")
    lines.append("_Generated as a screening aid. Human review required for hiring decisions._")
    return "\n".join(lines)


@router.get("/api/interview/{session_id}/transcript")
async def get_transcript(session_id: str, request: Request, format: str = "md", token: str | None = None, x_session_token: str | None = Header(default=None, alias="X-Session-Token")):
    state = _get_session(session_id)
    if not state:
        raise HTTPException(404, "Session not found")
    _require_session_access(request, state, x_session_token or token)
    _require_session_access(request, state, x_session_token or token)
    md = _transcript_markdown(session_id, state)
    events = []
    try:
        from observability import list_turn_events
        events = list_turn_events(session_id)
    except Exception:
        pass
    if format == "json":
        return {"session_id": session_id, "markdown": md, "report": _report_payload(session_id, state), "turn_events": events}
    from fastapi.responses import PlainTextResponse
    if events:
        md += "\n\n## Turn Events (timestamped)\n"
        for ev in events:
            ts = ev.get('created_at')
            textv = (ev.get('text') or '').replace('\n', ' ')[:200]
            md += f"- [{ts}] {ev.get('event_type')}: {textv}\n"
    return PlainTextResponse(md, media_type="text/markdown; charset=utf-8")



def _simple_pdf(text: str) -> bytes:
    # Minimal single-page-per-need PDF (Helvetica, text only) with no external deps.
    # Escapes text and wraps lines.
    import textwrap, io
    lines = []
    for raw in (text or "").splitlines():
        wrapped = textwrap.wrap(raw.replace('\t','    '), width=95) or [""]
        lines.extend(wrapped)
    # paginate
    pages = [lines[i:i+48] for i in range(0, max(1,len(lines)), 48)] or [[""]]
    objects = []
    def add(obj): objects.append(obj); return len(objects)
    font_id = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []
    page_obj_nums = []
    content_obj_nums = []
    for _ in pages:
        page_obj_nums.append(len(objects)+1) ; objects.append(None)  # placeholder
        content_obj_nums.append(len(objects)+1); objects.append(None)
    pages_id = add(None)
    # fill page/content
    for i, page_lines in enumerate(pages):
        content = ["BT /F1 10 Tf 50 780 Td 12 TL"]
        for ln in page_lines:
            safe = ln.replace(chr(92), chr(92)+chr(92)).replace('(', chr(92)+'(').replace(')', chr(92)+')')
            content.append(f"({safe}) Tj T*")
        content.append("ET")
        stream = "\n".join(content).encode('latin-1', 'replace')
        objects[content_obj_nums[i]-1] = f"<< /Length {len(stream)} >>\nstream\n".encode('latin-1') + stream + b"\nendstream"
        objects[page_obj_nums[i]-1] = f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_obj_nums[i]} 0 R >>"
    kids_refs = " ".join(f"{n} 0 R" for n in page_obj_nums)
    objects[pages_id-1] = f"<< /Type /Pages /Kids [{kids_refs}] /Count {len(page_obj_nums)} >>"
    catalog_id = add(f"<< /Type /Catalog /Pages {pages_id} 0 R >>")
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    xref = []
    for idx, obj in enumerate(objects, start=1):
        xref.append(out.tell())
        out.write(f"{idx} 0 obj\n".encode('latin-1'))
        body = obj if isinstance(obj, bytes) else str(obj).encode('latin-1')
        out.write(body)
        out.write(b"\nendobj\n")
    xref_pos = out.tell()
    out.write(f"xref\n0 {len(objects)+1}\n".encode('latin-1'))
    out.write(b"0000000000 65535 f \n")
    for pos in xref:
        out.write(f"{pos:010d} 00000 n \n".encode('latin-1'))
    out.write(f"trailer\n<< /Size {len(objects)+1} /Root {catalog_id} 0 R >>\nstartxref\n{xref_pos}\n%%EOF".encode('latin-1'))
    return out.getvalue()


@router.get("/api/interview/{session_id}/report.pdf")
async def get_report_pdf(session_id: str, request: Request, token: str | None = None, x_session_token: str | None = Header(default=None, alias="X-Session-Token")):
    state = _get_session(session_id)
    if not state:
        raise HTTPException(404, "Session not found")
    _require_session_access(request, state, x_session_token or token)
    # ensure report exists if interview complete
    if not _report_is_ready(state) and state.is_interview_complete():
        try:
            if not acquire_report_lock(session_id):
                pass
            else:
                try:
                    await _run_report(session_id, state)
                finally:
                    release_report_lock(session_id)
        except Exception:
            pass
    text = _transcript_markdown(session_id, state)
    pdf = _simple_pdf(text)
    headers = {"Content-Disposition": f"attachment; filename=screening-report-{session_id}.pdf"}
    return Response(content=pdf, media_type="application/pdf", headers=headers)


@router.delete("/api/interview/{session_id}/pii")
async def delete_session_pii(session_id: str, request: Request, token: str | None = None, x_session_token: str | None = Header(default=None, alias="X-Session-Token")):
    state = _get_session(session_id)
    if not state:
        raise HTTPException(404, "Session not found")
    _require_session_access(request, state, x_session_token or token)
    # anonymize PII fields but keep minimal audit metadata
    state.resume = "[deleted]"
    state.job_description = "[deleted]"
    state.candidate_name = None
    state.candidate_email = None
    for a in state.answers or []:
        a["answer"] = "[deleted]"
    state.events = []
    state.deleted_at = time.time()
    state.updated_at = time.time()
    save_session(session_id, state)
    try:
        from db import log_audit
        user = _auth_from_request(request)
        log_audit(user.get('sub') if user else None, 'session.pii_deleted', 'session', session_id, {'by':'owner_or_admin'})
    except Exception:
        pass
    return {"ok": True, "session_id": session_id, "deleted_at": state.deleted_at}

@router.get("/api/interview/{session_id}/report")
async def get_report(session_id: str, request: Request, token: str | None = None, x_session_token: str | None = Header(default=None, alias="X-Session-Token")):
    """Pollable report snapshot. Does not start evaluation."""
    state = _get_session(session_id)
    if not state:
        raise HTTPException(404, "Session not found")
    _require_session_access(request, state, x_session_token or token)
    payload = _report_payload(session_id, state)
    if _report_is_ready(state):
        payload["status"] = "ready"
    elif not state.is_interview_complete():
        payload["status"] = "incomplete"
    elif getattr(state, "report_status", "idle") == "error":
        payload["status"] = "error"
    elif getattr(state, "report_status", "idle") == "running":
        payload["status"] = "running"
    else:
        payload["status"] = "pending"
    return payload


@router.post("/api/interview/{session_id}/report")
async def generate_report(session_id: str, request: Request, token: str | None = None, x_session_token: str | None = Header(default=None, alias="X-Session-Token")):
    """
    POST-INTERVIEW: batch Gemini evaluation for all stored answers.
    Call after is_complete. Returns detailed report, or 202 if already running.
    """
    state = _get_session(session_id)
    if not state:
        raise HTTPException(404, "Session not found")
    _require_session_access(request, state, x_session_token or token)

    if not state.is_interview_complete():
        raise HTTPException(
            400,
            f"Interview not complete: {len(state.answers)}/{len(state.questions)} answered. Finish all questions first.",
        )

    if _report_is_ready(state):
        payload = _report_payload(session_id, state)
        payload["status"] = "ready"
        return payload

    lock = _report_locks.setdefault(session_id, asyncio.Lock())
    if lock.locked() or not acquire_report_lock(session_id):
        return JSONResponse(content={**_report_payload(session_id, state), "status": "running"}, status_code=202)

    async with lock:
        try:
            state = _get_session(session_id) or state
            if _report_is_ready(state):
                payload = _report_payload(session_id, state)
                payload["status"] = "ready"
                return payload
            logger.info(f"Generating batch report for {session_id} ({len(state.answers)} answers)")
            return await _run_report(session_id, state)
        except HTTPException:
            raise
        except Exception as e:
            logger.exception(f"Report generation failed: {e}")
            raise HTTPException(500, f"Report generation failed: {e}")
        finally:
            release_report_lock(session_id)


@router.get("/api/interview/{session_id}/progress")
async def get_interview_progress(session_id: str, request: Request, token: str | None = None, x_session_token: str | None = Header(default=None, alias="X-Session-Token")):
    """Live UI snapshot: current question only (does not leak remaining questions)."""
    state = _get_session(session_id)
    if not state:
        raise HTTPException(404, "Session not found")
    _require_session_access(request, state, x_session_token or token)
    q = state.get_current_question()
    done = state.is_interview_complete()
    return {
        "type": "interview_progress",
        "done": done,
        "current_index": state.current_question_index,
        "total": len(state.questions),
        "question": None if done or q is None else q.get("question"),
        "question_id": None if not q else q.get("id"),
    }


@router.get("/api/interview/{session_id}")
async def get_interview(session_id: str, request: Request, token: str | None = None, x_session_token: str | None = Header(default=None, alias="X-Session-Token")):
    state = _get_session(session_id)
    if not state:
        raise HTTPException(404, "Session not found")
    _require_session_access(request, state, x_session_token or token)
    return {
        "session_id": session_id,
        "questions": state.questions,
        "current_question": state.get_current_question(),
        "current_index": state.current_question_index,
        "answers": state.answers,
        "evaluations": state.evaluations,
        "final_score": state.final_score,
        "is_complete": state.is_interview_complete(),
        "candidate_name": getattr(state, 'candidate_name', None),
        "candidate_email": getattr(state, 'candidate_email', None),
        "role_name": getattr(state, 'role_name', None),
        "owner_user_id": getattr(state, 'owner_user_id', None),
        "deleted_at": getattr(state, 'deleted_at', None),
        "consent_recorded_at": getattr(state, 'consent_recorded_at', None),
        "report_summary": getattr(state, 'report_summary', None),
        "report_status": getattr(state, 'report_status', 'idle'),
    }


# ---------- Mount routes ----------


@app.on_event("startup")
async def _startup():
    try:
        init_db()
        seed_demo_users()
        logger.info("DB initialized and demo users seeded")
    except Exception as e:
        logger.warning(f"Startup init failed: {e}")
app.include_router(router)
app.include_router(admin_router)

# ---------- Static client ----------
if CLIENT_DIR.exists():
    @app.get("/admin", include_in_schema=False)
    async def serve_admin():
        p = CLIENT_DIR / "admin.html"
        if p.exists():
            return FileResponse(str(p))
        return JSONResponse({"detail":"Not found"}, status_code=404)

    @app.get("/admin/observability", include_in_schema=False)
    async def serve_observability():
        p = CLIENT_DIR / "observability.html"
        if p.exists():
            return FileResponse(str(p))
        return JSONResponse({"detail":"Not found"}, status_code=404)

    @app.get("/", include_in_schema=False)
    async def serve_index():
        return FileResponse(str(CLIENT_DIR / "index.html"))

    @app.get("/{path:path}", include_in_schema=False)
    async def serve_spa(path: str):
        if path.startswith("api/") or path.startswith("docs") or path.startswith("openapi") or path.startswith("redoc"):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        candidate = CLIENT_DIR / path
        if candidate.is_file():
            return FileResponse(str(candidate))
        index = CLIENT_DIR / "index.html"
        if index.exists():
            return FileResponse(str(index))
        return JSONResponse({"detail": "Not found"}, status_code=404)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000, reload=False)
