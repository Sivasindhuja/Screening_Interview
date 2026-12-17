from __future__ import annotations

import json
import time
import uuid
from typing import Any

from loguru import logger

from db import get_conn, _q, now


# rough USD per 1M tokens (input/output) for dashboard estimates
MODEL_COST = {
    "gemini-3.5-flash-lite": (0.10, 0.40),
    "gemini-3.1-flash-lite-preview": (0.10, 0.40),
    "gemini-3-flash-preview": (0.10, 0.40),
    "gemini-flash-latest": (0.10, 0.40),
    "gemini-2.5-flash": (0.30, 2.50),
}


def estimate_cost_usd(model: str, input_tokens: int | None, output_tokens: int | None) -> float | None:
    if input_tokens is None and output_tokens is None:
        return None
    rates = MODEL_COST.get(model) or (0.10, 0.40)
    it = max(0, int(input_tokens or 0))
    ot = max(0, int(output_tokens or 0))
    return round((it / 1_000_000) * rates[0] + (ot / 1_000_000) * rates[1], 8)


def record_trace(
    *,
    session_id: str | None,
    component: str,
    model: str | None = None,
    status: str = "ok",
    ttft_ms: float | None = None,
    total_ms: float | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    prompt_preview: str = "",
    output_preview: str = "",
    meta: dict[str, Any] | None = None,
) -> None:
    try:
        cost = estimate_cost_usd(model or "", input_tokens, output_tokens)
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute(
                _q(
                    """INSERT INTO traces(id,session_id,component,model,status,ttft_ms,total_ms,input_tokens,output_tokens,cost_usd,prompt_preview,output_preview,meta_json,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""
                ),
                (
                    str(uuid.uuid4()),
                    session_id,
                    component,
                    model,
                    status,
                    ttft_ms,
                    total_ms,
                    input_tokens,
                    output_tokens,
                    cost,
                    (prompt_preview or "")[:4000],
                    (output_preview or "")[:4000],
                    json.dumps(meta or {}, ensure_ascii=False),
                    now(),
                ),
            )
    except Exception as e:
        logger.warning(f"trace record failed: {e}")


def record_turn_event(*, session_id: str | None, question_id: str | None = None, event_type: str, text: str = "", meta: dict | None = None) -> None:
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute(
                _q("INSERT INTO turn_events(id,session_id,question_id,event_type,text,meta_json,created_at) VALUES(?,?,?,?,?,?,?)"),
                (str(uuid.uuid4()), session_id, str(question_id) if question_id is not None else None, event_type, (text or "")[:8000], json.dumps(meta or {}, ensure_ascii=False), now()),
            )
    except Exception as e:
        logger.warning(f"turn event record failed: {e}")


def list_traces(limit: int = 200, session_id: str | None = None) -> list[dict]:
    with get_conn() as conn:
        cur = conn.cursor()
        if session_id:
            cur.execute(_q("SELECT * FROM traces WHERE session_id=? ORDER BY created_at DESC LIMIT ?"), (session_id, limit))
        else:
            cur.execute(_q("SELECT * FROM traces ORDER BY created_at DESC LIMIT ?"), (limit,))
        rows = cur.fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["meta"] = json.loads(d.pop("meta_json") or "{}")
        except Exception:
            d["meta"] = {}
        out.append(d)
    return out


def list_turn_events(session_id: str, limit: int = 500) -> list[dict]:
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("SELECT * FROM turn_events WHERE session_id=? ORDER BY created_at ASC LIMIT ?"), (session_id, limit))
        rows = cur.fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["meta"] = json.loads(d.pop("meta_json") or "{}")
        except Exception:
            d["meta"] = {}
        out.append(d)
    return out


def metrics_summary() -> dict:
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("SELECT COUNT(*) as n, AVG(total_ms) as avg_total_ms, AVG(ttft_ms) as avg_ttft_ms, SUM(cost_usd) as total_cost FROM traces"))
        overall = dict(cur.fetchone() or {})
        cur.execute(_q("SELECT component, COUNT(*) as n, AVG(total_ms) as avg_total_ms, AVG(ttft_ms) as avg_ttft_ms, SUM(cost_usd) as total_cost, SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) as ok_count FROM traces GROUP BY component ORDER BY n DESC"))
        by_component = [dict(r) for r in cur.fetchall()]
    return {"overall": overall, "by_component": by_component}
