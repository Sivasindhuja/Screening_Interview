from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
import uuid
from typing import Any

import jwt
from loguru import logger
from fastapi import HTTPException, Request

from db import get_conn, _q, now, log_audit

JWT_SECRET = os.getenv("JWT_SECRET", "dev-insecure-change-me")
JWT_ALG = "HS256"
JWT_TTL_SECONDS = int(os.getenv("JWT_TTL_SECONDS", "60*60*24*7").replace("*", " ")) if False else 60 * 60 * 24 * 7
# allow simple env expression not needed; just parse int
try:
    JWT_TTL_SECONDS = int(os.getenv("JWT_TTL_SECONDS", str(60 * 60 * 24 * 7)))
except Exception:
    JWT_TTL_SECONDS = 60 * 60 * 24 * 7


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return "pbkdf2$200000$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iterations, salt_b64, hash_b64 = stored.split("$", 3)
        if scheme != "pbkdf2":
            return False
        salt = base64.b64decode(salt_b64.encode())
        expected = base64.b64decode(hash_b64.encode())
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations))
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


def create_access_token(user: dict) -> str:
    payload = {
        "sub": user["id"],
        "email": user["email"],
        "role": user["role"],
        "name": user.get("name") or "",
        "iat": int(time.time()),
        "exp": int(time.time()) + JWT_TTL_SECONDS,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALG)


def decode_token(token: str) -> dict[str, Any]:
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALG])
    except Exception as e:
        raise HTTPException(401, f"Invalid or expired token: {e}")


def get_bearer_token(request: Request) -> str | None:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth.split(" ", 1)[1].strip()
    # cookie fallback
    cookie = request.cookies.get("access_token")
    return cookie


def get_current_user(request: Request) -> dict | None:
    token = get_bearer_token(request)
    if not token:
        return None
    data = decode_token(token)
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(_q("SELECT id,email,name,role,is_active FROM users WHERE id=?"), (data.get("sub"),))
        row = cur.fetchone()
    if not row:
        return None
    user = dict(row) if not isinstance(row, dict) else row
    if not user.get("is_active"):
        return None
    return user


def require_user(request: Request) -> dict:
    user = get_current_user(request)
    if not user:
        raise HTTPException(401, "Authentication required")
    return user


def require_admin(request: Request) -> dict:
    user = require_user(request)
    if user.get("role") != "admin":
        raise HTTPException(403, "Admin access required")
    return user


def seed_demo_users() -> None:
    demo = [
        {"email": "admin@demo.local", "name": "Demo Admin", "password": "Admin@123", "role": "admin"},
        {"email": "candidate@demo.local", "name": "Demo Candidate", "password": "Candidate@123", "role": "candidate"},
    ]
    with get_conn() as conn:
        cur = conn.cursor()
        for u in demo:
            cur.execute(_q("SELECT id FROM users WHERE email=?"), (u["email"].lower(),))
            if cur.fetchone():
                continue
            cur.execute(
                _q("INSERT INTO users(id,email,name,password_hash,role,created_at,is_active) VALUES(?,?,?,?,?,?,?)"),
                (str(uuid.uuid4()), u["email"].lower(), u["name"], hash_password(u["password"]), u["role"], now(), 1),
            )
            logger.info(f"Seeded demo user {u['email']}")
    try:
        log_audit(None, "seed_demo_users", "system", "startup", {"ok": True})
    except Exception:
        pass
