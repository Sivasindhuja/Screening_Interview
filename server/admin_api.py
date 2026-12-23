from __future__ import annotations

import json
import os
import secrets
import time
import uuid
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, EmailStr

from auth import (
    create_access_token,
    get_current_user,
    hash_password,
    require_admin,
    require_user,
    verify_password,
)
from db import get_conn, _q, now, log_audit

router = APIRouter(prefix="/api")


class LoginRequest(BaseModel):
    email: str
    password: str


class CreateInviteRequest(BaseModel):
    email: str | None = None
    candidate_name: str | None = None
    role_id: str | None = None
    expires_in_hours: int = 72


class RegisterRequest(BaseModel):
    name: str = ""
    email: str
    password: str


class RoleRequest(BaseModel):
    name: str
    jd_text: str = ""
    rubric: dict


@router.post("/auth/login")
async def login(payload: LoginRequest, request: Request):
    email = (payload.email or "").strip().lower()
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("SELECT id,email,name,password_hash,role,is_active FROM users WHERE email=?"), (email,))
        row = cur.fetchone()
    if not row:
        raise HTTPException(401, "Invalid email or password")
    user = dict(row)
    if not user.get("is_active") or not verify_password(payload.password, user.get("password_hash") or ""):
        raise HTTPException(401, "Invalid email or password")
    token = create_access_token(user)
    log_audit(user["id"], "login", "user", user["id"], {"email": user["email"]})
    return {"access_token": token, "token_type": "bearer", "user": {"id": user["id"], "email": user["email"], "name": user.get("name"), "role": user["role"]}}


@router.post("/auth/register")
async def register(payload: RegisterRequest, request: Request):
    email = (payload.email or "").strip().lower()
    password = payload.password or ""
    if len(password) < 8:
        raise HTTPException(400, "Password must be at least 8 characters")
    if "@" not in email:
        raise HTTPException(400, "Valid email required")
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("SELECT id FROM users WHERE email=?"), (email,))
        if cur.fetchone():
            raise HTTPException(400, "Email already registered")
        uid = str(uuid.uuid4())
        cur.execute(
            _q("INSERT INTO users(id,email,name,password_hash,role,created_at,is_active) VALUES(?,?,?,?,?,?,?)"),
            (uid, email, (payload.name or "").strip() or email.split("@")[0], hash_password(password), "candidate", now(), 1),
        )
    user = {"id": uid, "email": email, "name": payload.name, "role": "candidate"}
    token = create_access_token(user)
    log_audit(uid, "register", "user", uid, {"email": email})
    return {"access_token": token, "token_type": "bearer", "user": user}


@router.get("/auth/me")
async def me(request: Request):
    user = require_user(request)
    return {"user": {"id": user["id"], "email": user["email"], "name": user.get("name"), "role": user["role"]}}


@router.get("/admin/demo-accounts")
async def demo_accounts():
    return {
        "accounts": [
            {"email": "admin@demo.local", "password": "Admin@123", "role": "admin"},
            {"email": "candidate@demo.local", "password": "Candidate@123", "role": "candidate"},
        ]
    }


# ---------- Roles ----------
@router.post("/admin/roles")
async def create_role(payload: RoleRequest, request: Request):
    admin = require_admin(request)
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(400, "Role name is required")
    rubric = payload.rubric or {}
    if not isinstance(rubric, dict):
        raise HTTPException(400, "Rubric must be a JSON object")
    rid = str(uuid.uuid4())
    ts = now()
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            _q("INSERT INTO roles(id,name,jd_text,rubric_json,created_by,created_at,updated_at,is_active) VALUES(?,?,?,?,?,?,?,1)"),
            (rid, name, (payload.jd_text or "").strip(), json.dumps(rubric, ensure_ascii=False), admin["id"], ts, ts),
        )
    log_audit(admin["id"], "create_role", "role", rid, {"name": name})
    return {"role": {"id": rid, "name": name}}


@router.get("/admin/roles")
async def list_roles(request: Request):
    admin = require_admin(request)
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("SELECT id,name,jd_text,rubric_json,created_at,updated_at,is_active FROM roles ORDER BY updated_at DESC LIMIT 200"))
        rows = cur.fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["rubric"] = json.loads(d.pop("rubric_json") or "{}")
        except Exception:
            d["rubric"] = {}
        out.append(d)
    return {"roles": out}


@router.put("/admin/roles/{role_id}")
async def update_role(role_id: str, payload: RoleRequest, request: Request):
    admin = require_admin(request)
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("SELECT id FROM roles WHERE id=?"), (role_id,))
        if not cur.fetchone():
            raise HTTPException(404, "Role not found")
        cur.execute(
            _q("UPDATE roles SET name=?, jd_text=?, rubric_json=?, updated_at=? WHERE id=?"),
            (payload.name.strip(), (payload.jd_text or "").strip(), json.dumps(payload.rubric or {}, ensure_ascii=False), now(), role_id),
        )
    log_audit(admin["id"], "update_role", "role", role_id, {"name": payload.name})
    return {"ok": True}


# ---------- Invites ----------
def _get_role(role_id: str | None):
    if not role_id:
        return None
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("SELECT id,name,jd_text,rubric_json,is_active FROM roles WHERE id=?"), (role_id,))
        row = cur.fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["rubric"] = json.loads(d.get("rubric_json") or "{}")
    except Exception:
        d["rubric"] = {}
    return d


@router.post("/admin/invites")
async def create_invite(payload: CreateInviteRequest, request: Request):
    admin = require_admin(request)
    role = _get_role(payload.role_id)
    if payload.role_id and not role:
        raise HTTPException(404, "Role not found")
    token = secrets.token_urlsafe(24)
    invite_id = str(uuid.uuid4())
    expires_at = now() + max(1, payload.expires_in_hours) * 3600
    role_name = (role.get("name") if role else None) or "Screening Interview"
    rubric_json = json.dumps(role.get("rubric") if role else {}, ensure_ascii=False)
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            _q("INSERT INTO invites(id,token,email,candidate_name,role_id,role_name,rubric_json,created_by,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?,?)"),
            (invite_id, token, (payload.email or "").strip().lower() or None, (payload.candidate_name or "").strip() or None,
             payload.role_id, role_name, rubric_json, admin["id"], now(), expires_at),
        )
    base = os.getenv("PUBLIC_APP_URL", "").rstrip("/")
    link = f"{base}/?invite={token}" if base else f"/?invite={token}"
    log_audit(admin["id"], "create_invite", "invite", invite_id, {"email": payload.email, "role_id": payload.role_id})
    return {"invite": {"id": invite_id, "token": token, "link": link, "expires_at": expires_at, "email": payload.email, "candidate_name": payload.candidate_name, "role_name": role_name}}


@router.get("/admin/invites")
async def list_invites(request: Request):
    admin = require_admin(request)
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("SELECT id,token,email,candidate_name,role_id,role_name,created_at,expires_at,used_at,revoked_at,session_id FROM invites ORDER BY created_at DESC LIMIT 200"))
        rows = cur.fetchall()
    invites = []
    for r in rows:
        d = dict(r)
        base = os.getenv("PUBLIC_APP_URL", "").rstrip("/")
        d["link"] = f"{base}/?invite={d['token']}" if base else f"/?invite={d['token']}"
        invites.append(d)
    return {"invites": invites}


@router.post("/admin/invites/{invite_id}/revoke")
async def revoke_invite(invite_id: str, request: Request):
    admin = require_admin(request)
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("UPDATE invites SET revoked_at=? WHERE id=? AND revoked_at IS NULL"), (now(), invite_id))
    log_audit(admin["id"], "revoke_invite", "invite", invite_id, {})
    return {"ok": True}


@router.get("/invites/{token}")
async def get_invite(token: str):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("SELECT id,email,candidate_name,role_id,role_name,created_at,expires_at,used_at,revoked_at FROM invites WHERE token=?"), (token,))
        row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Invite not found")
    inv = dict(row)
    if inv.get("revoked_at"):
        raise HTTPException(410, "Invite revoked")
    if inv.get("expires_at") and float(inv["expires_at"]) < now():
        raise HTTPException(410, "Invite expired")
    role = _get_role(inv.get("role_id"))
    return {"invite": {"email": inv.get("email"), "candidate_name": inv.get("candidate_name"), "role_name": inv.get("role_name") or (role or {}).get("name"), "used_at": inv.get("used_at"), "role_id": inv.get("role_id")}}


@router.get("/admin/sessions")
async def list_sessions(request: Request):
    admin = require_admin(request)
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("SELECT session_id,candidate_email,candidate_name,created_at,updated_at FROM sessions ORDER BY updated_at DESC LIMIT 200"))
        rows = cur.fetchall()
    sessions = []
    for r in rows:
        d = dict(r)
        try:
            from session_store import load_session
            s = load_session(d["session_id"])
            if s:
                d["status"] = getattr(s, "report_status", "idle")
                d["final_score"] = getattr(s, "final_score", None)
                d["answered"] = len(getattr(s, "answers", []) or [])
                d["total"] = len(getattr(s, "questions", []) or [])
        except Exception:
            pass
        sessions.append(d)
    return {"sessions": sessions}


@router.get("/admin/sessions/{session_id}/report")
async def admin_get_report(session_id: str, request: Request):
    admin = require_admin(request)
    from session_store import load_session
    s = load_session(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    try:
        from app import _report_payload
        return _report_payload(session_id, s)
    except Exception:
        return {"session_id": session_id, "status": getattr(s, "report_status", "idle"), "final_score": getattr(s, "final_score", None)}

@router.get("/admin/observability/summary")
async def observability_summary(request: Request):
    admin = require_admin(request)
    from observability import metrics_summary
    return metrics_summary()


@router.get("/admin/observability/traces")
async def observability_traces(request: Request, session_id: str | None = None, limit: int = 200):
    admin = require_admin(request)
    from observability import list_traces
    return {"traces": list_traces(limit=min(limit, 500), session_id=session_id)}


@router.get("/admin/observability/turn-events")
async def observability_turn_events(session_id: str, request: Request, limit: int = 500):
    admin = require_admin(request)
    from observability import list_turn_events
    return {"events": list_turn_events(session_id=session_id, limit=min(limit, 1000))}



@router.delete("/admin/sessions/{session_id}/pii")
async def admin_delete_session_pii(session_id: str, request: Request):
    admin = require_admin(request)
    from session_store import load_session, save_session
    state = load_session(session_id)
    if not state:
        raise HTTPException(404, "Session not found")
    state.resume = "[deleted]"
    state.job_description = "[deleted]"
    state.candidate_name = None
    state.candidate_email = None
    for a in state.answers or []:
        a["answer"] = "[deleted]"
    state.events = []
    state.deleted_at = now()
    state.updated_at = now()
    save_session(session_id, state)
    log_audit(admin["sub"], "session.pii_deleted", "session", session_id, {"by": "admin"})
    return {"ok": True, "session_id": session_id, "deleted_at": state.deleted_at}


@router.post("/admin/retention/sweep")
async def admin_retention_sweep(request: Request, retention_days: int | None = None):
    admin = require_admin(request)
    import time as _t
    days = int(retention_days or int(os.getenv('PII_RETENTION_DAYS', '30') or 30))
    cutoff = _t.time() - (days * 86400)
    deleted = []
    from session_store import load_session, save_session
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("SELECT session_id, created_at, payload FROM sessions ORDER BY created_at DESC LIMIT 1000"))
        rows = cur.fetchall()
    for r in rows:
        d = dict(r)
        created = float(d.get('created_at') or 0)
        if created and created < cutoff:
            st = load_session(d['session_id'])
            if st and not getattr(st,'deleted_at', None):
                st.resume='[deleted]'; st.job_description='[deleted]'; st.candidate_name=None; st.candidate_email=None
                for a in st.answers or []: a['answer']='[deleted]'
                st.events=[]; st.deleted_at=_t.time(); st.updated_at=_t.time()
                save_session(d['session_id'], st)
                deleted.append(d['session_id'])
    log_audit(admin["sub"], "retention.sweep", "session", None, {"deleted_count": len(deleted), "retention_days": days})
    return {"ok": True, "retention_days": days, "deleted_count": len(deleted), "deleted_session_ids": deleted}
