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
    role_name: str | None = None
    expires_in_hours: int = 72


class RegisterRequest(BaseModel):
    name: str = ""
    email: str
    password: str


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
    # Demo-safe: allow candidate self-register; admins are seeded/managed.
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
    # Safe demo helper (no passwords exposed except documented defaults)
    return {
        "accounts": [
            {"email": "admin@demo.local", "password": "Admin@123", "role": "admin"},
            {"email": "candidate@demo.local", "password": "Candidate@123", "role": "candidate"},
        ]
    }


@router.post("/admin/invites")
async def create_invite(payload: CreateInviteRequest, request: Request):
    admin = require_admin(request)
    token = secrets.token_urlsafe(24)
    invite_id = str(uuid.uuid4())
    expires_at = now() + max(1, payload.expires_in_hours) * 3600
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            _q("INSERT INTO invites(id,token,email,candidate_name,role_name,rubric_json,created_by,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?)"),
            (invite_id, token, (payload.email or "").strip().lower() or None, (payload.candidate_name or "").strip() or None,
             (payload.role_name or "").strip() or None, None, admin["id"], now(), expires_at),
        )
    base = os.getenv("PUBLIC_APP_URL", "").rstrip("/")
    link = f"{base}/?invite={token}" if base else f"/?invite={token}"
    log_audit(admin["id"], "create_invite", "invite", invite_id, {"email": payload.email})
    return {"invite": {"id": invite_id, "token": token, "link": link, "expires_at": expires_at, "email": payload.email, "candidate_name": payload.candidate_name}}


@router.get("/admin/invites")
async def list_invites(request: Request):
    admin = require_admin(request)
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("SELECT id,token,email,candidate_name,role_name,created_at,expires_at,used_at,revoked_at,session_id FROM invites ORDER BY created_at DESC LIMIT 200"))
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
        cur.execute(_q("SELECT id,email,candidate_name,role_name,created_at,expires_at,used_at,revoked_at FROM invites WHERE token=?"), (token,))
        row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Invite not found")
    inv = dict(row)
    if inv.get("revoked_at"):
        raise HTTPException(410, "Invite revoked")
    if inv.get("expires_at") and float(inv["expires_at"]) < now():
        raise HTTPException(410, "Invite expired")
    return {"invite": {"email": inv.get("email"), "candidate_name": inv.get("candidate_name"), "role_name": inv.get("role_name"), "used_at": inv.get("used_at")}}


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
