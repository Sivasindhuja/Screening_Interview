"""Simple DB layer (SQLite-only, zero cost).

Note: on Render free tier, local SQLite is ephemeral across redeploys/restarts.
For durable free storage, mount a persistent disk (paid) or use an external free DB later.
"""
from __future__ import annotations

import json
import os
import pathlib
import sqlite3
import time
import uuid
from contextlib import contextmanager

from loguru import logger

SQLITE_PATH = pathlib.Path(os.getenv("SQLITE_DB_PATH", pathlib.Path(__file__).resolve().parent / "data" / "app.db"))
SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)


@contextmanager
def get_conn():
    conn = sqlite3.connect(str(SQLITE_PATH), timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _q(sql: str) -> str:
    return sql


def init_db() -> None:
    with get_conn() as conn:
        cur = conn.cursor()
        stmts = [
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT UNIQUE NOT NULL,
                name TEXT,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL,
                created_at REAL NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS roles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                jd_text TEXT,
                rubric_json TEXT NOT NULL,
                created_by TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS invites (
                id TEXT PRIMARY KEY,
                token TEXT UNIQUE NOT NULL,
                email TEXT,
                candidate_name TEXT,
                role_id TEXT,
                role_name TEXT,
                rubric_json TEXT,
                created_by TEXT,
                created_at REAL NOT NULL,
                expires_at REAL,
                used_at REAL,
                revoked_at REAL,
                session_id TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                access_token TEXT,
                invite_id TEXT,
                candidate_email TEXT,
                candidate_name TEXT,
                created_by TEXT,
                created_at REAL,
                updated_at REAL,
                payload TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS audit_logs (
                id TEXT PRIMARY KEY,
                actor_user_id TEXT,
                action TEXT NOT NULL,
                target_type TEXT,
                target_id TEXT,
                meta_json TEXT,
                created_at REAL NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS report_locks (
                session_id TEXT PRIMARY KEY,
                locked_at REAL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS traces (
                id TEXT PRIMARY KEY,
                session_id TEXT,
                component TEXT,
                model TEXT,
                status TEXT,
                ttft_ms REAL,
                total_ms REAL,
                input_tokens INTEGER,
                output_tokens INTEGER,
                cost_usd REAL,
                prompt_preview TEXT,
                output_preview TEXT,
                meta_json TEXT,
                created_at REAL NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS turn_events (
                id TEXT PRIMARY KEY,
                session_id TEXT,
                question_id TEXT,
                event_type TEXT,
                text TEXT,
                meta_json TEXT,
                created_at REAL NOT NULL
            )
            """,
        ]
        for s in stmts:
            cur.execute(s)
        for col_sql in [
            "ALTER TABLE sessions ADD COLUMN invite_id TEXT",
            "ALTER TABLE sessions ADD COLUMN candidate_email TEXT",
            "ALTER TABLE sessions ADD COLUMN candidate_name TEXT",
            "ALTER TABLE sessions ADD COLUMN created_by TEXT",
            "ALTER TABLE sessions ADD COLUMN role_id TEXT",
            "ALTER TABLE sessions ADD COLUMN role_name TEXT",
            "ALTER TABLE invites ADD COLUMN role_id TEXT",
        ]:
            try:
                cur.execute(col_sql)
            except Exception:
                pass


def now() -> float:
    return time.time()


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4()}" if not prefix else f"{prefix}_{uuid.uuid4().hex[:12]}"


def log_audit(actor_user_id: str | None, action: str, target_type: str = "", target_id: str = "", meta: dict | None = None) -> None:
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO audit_logs(id,actor_user_id,action,target_type,target_id,meta_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), actor_user_id, action, target_type, target_id, json.dumps(meta or {}, ensure_ascii=False), now()),
            )
    except Exception as e:
        logger.warning(f"audit log failed: {e}")
