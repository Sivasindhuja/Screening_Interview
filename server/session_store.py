"""Session persistence.

Uses SQLite by default (durable across restarts on a single instance).
Falls back to JSON files if DB path is unavailable.
"""
from __future__ import annotations

import json
import os
import pathlib
import sqlite3
import tempfile
import time
from typing import Any

from loguru import logger

from interview.state import InterviewState

DB_PATH = pathlib.Path(os.getenv("SQLITE_DB_PATH", pathlib.Path(__file__).resolve().parent / "data" / "app.db"))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

SESSION_DIR = pathlib.Path(tempfile.gettempdir()) / "voxal_sessions"
SESSION_DIR.mkdir(parents=True, exist_ok=True)


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sessions (
            session_id TEXT PRIMARY KEY,
            access_token TEXT,
            created_at REAL,
            updated_at REAL,
            payload TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE TABLE IF NOT EXISTS report_locks (session_id TEXT PRIMARY KEY, locked_at REAL)")
    return conn


def session_path(session_id: str) -> pathlib.Path:
    safe = "".join(c for c in session_id if c.isalnum() or c in "-_")
    return SESSION_DIR / f"{safe}.json"


def report_lock_path(session_id: str) -> pathlib.Path:
    return session_path(session_id).with_suffix(".report.lock")


def acquire_report_lock(session_id: str, stale_s: float = 180.0) -> bool:
    try:
        conn = _conn()
        now = time.time()
        with conn:
            row = conn.execute("SELECT locked_at FROM report_locks WHERE session_id=?", (session_id,)).fetchone()
            if row and (now - float(row["locked_at"] or 0)) < stale_s:
                conn.close(); return False
            conn.execute(
                "INSERT INTO report_locks(session_id, locked_at) VALUES(?, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET locked_at=excluded.locked_at",
                (session_id, now),
            )
        conn.close()
        return True
    except Exception as e:
        logger.warning(f"DB lock failed for {session_id}, falling back to file lock: {e}")
    path = report_lock_path(session_id)
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, str(time.time()).encode("utf-8"))
        finally:
            os.close(fd)
        return True
    except FileExistsError:
        try:
            age = time.time() - path.stat().st_mtime
            if age > stale_s:
                path.unlink(missing_ok=True)
                return acquire_report_lock(session_id, stale_s)
        except Exception:
            return False
        return False
    except Exception:
        return False


def release_report_lock(session_id: str) -> None:
    try:
        conn = _conn()
        with conn:
            conn.execute("DELETE FROM report_locks WHERE session_id=?", (session_id,))
        conn.close()
    except Exception:
        pass
    path = report_lock_path(session_id)
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass


def _serialize(state: InterviewState) -> dict[str, Any]:
    return {
        "resume": state.resume,
        "job_description": state.job_description,
        "questions": state.questions,
        "current_question_index": state.current_question_index,
        "answers": state.answers,
        "evaluations": state.evaluations,
        "final_score": state.final_score,
        "report_status": getattr(state, "report_status", "idle") or "idle",
        "report_error": getattr(state, "report_error", None),
        "access_token": getattr(state, "access_token", None),
        "created_at": getattr(state, "created_at", None),
        "updated_at": getattr(state, "updated_at", None),
        "events": getattr(state, "events", []),
        "invite_id": getattr(state, "invite_id", None),
        "role_id": getattr(state, "role_id", None),
        "role_name": getattr(state, "role_name", None),
        "candidate_name": getattr(state, "candidate_name", None),
        "candidate_email": getattr(state, "candidate_email", None),
        "owner_user_id": getattr(state, "owner_user_id", None),
        "rubric": getattr(state, "rubric", None),
        "report_summary": getattr(state, "report_summary", None),
        "consent_recorded_at": getattr(state, "consent_recorded_at", None),
        "deleted_at": getattr(state, "deleted_at", None),
        "retention_days": getattr(state, "retention_days", None),
    }


def _deserialize(data: dict) -> InterviewState:
    state = InterviewState(
        resume=data.get("resume", ""),
        job_description=data.get("job_description", ""),
        questions=data.get("questions", []),
        current_question_index=data.get("current_question_index", 0),
        answers=data.get("answers", []),
        evaluations=data.get("evaluations", []),
        final_score=data.get("final_score"),
        report_status=data.get("report_status", "idle") or "idle",
        report_error=data.get("report_error"),
    )
    state.access_token = data.get("access_token")
    state.created_at = data.get("created_at")
    state.updated_at = data.get("updated_at")
    state.events = data.get("events", []) or []
    state.invite_id = data.get("invite_id")
    state.role_id = data.get("role_id")
    state.role_name = data.get("role_name")
    state.candidate_name = data.get("candidate_name")
    state.candidate_email = data.get("candidate_email")
    state.owner_user_id = data.get("owner_user_id")
    state.rubric = data.get("rubric")
    state.report_summary = data.get("report_summary")
    state.consent_recorded_at = data.get("consent_recorded_at")
    state.deleted_at = data.get("deleted_at")
    state.retention_days = data.get("retention_days")
    return state


def save_session(session_id: str, state: InterviewState) -> None:
    payload = _serialize(state)
    now = time.time()
    if not getattr(state, "created_at", None):
        state.created_at = now
        payload["created_at"] = now
    state.updated_at = now
    payload["updated_at"] = now
    try:
        conn = _conn()
        with conn:
            conn.execute(
                """
                INSERT INTO sessions(session_id, access_token, created_at, updated_at, payload)
                VALUES(?,?,?,?,?)
                ON CONFLICT(session_id) DO UPDATE SET
                    access_token=excluded.access_token,
                    created_at=COALESCE(sessions.created_at, excluded.created_at),
                    updated_at=excluded.updated_at,
                    payload=excluded.payload
                """,
                (session_id, getattr(state, "access_token", None), payload.get("created_at"), payload.get("updated_at"), json.dumps(payload, ensure_ascii=False)),
            )
        conn.close()
        logger.debug(f"Saved session {session_id} -> sqlite")
        return
    except Exception as e:
        logger.warning(f"DB save failed for {session_id}, falling back to file: {e}")
    path = session_path(session_id)
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as e:
        logger.warning(f"Failed to save session {session_id}: {e}")
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass


def load_session(session_id: str) -> InterviewState | None:
    try:
        conn = _conn()
        row = conn.execute("SELECT payload FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        conn.close()
        if row:
            return _deserialize(json.loads(row["payload"]))
    except Exception as e:
        logger.warning(f"DB load failed for {session_id}, falling back to file: {e}")
    path = session_path(session_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return _deserialize(data)
    except Exception as e:
        logger.warning(f"Failed to load session {session_id}: {e}")
        return None
