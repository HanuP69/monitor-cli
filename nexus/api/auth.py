"""Operator authentication.

Direct port of `backend/gateway/routes/auth.js`.

**The password scheme is preserved bit-for-bit.** The baseline used
`crypto.randomBytes(16).toString('hex')` for the salt and
`crypto.scryptSync(password, salt, 64)` for the hash. Node passed the *hex
string* as the salt, so the salt bytes were the 32 ASCII characters of that
hex string — not the 16 decoded bytes. The Python implementation below
reproduces that exactly, which means an operator account created by the old
gateway still authenticates against the new one.

Node's scrypt defaults are N=16384, r=8, p=1.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .. import bus, db
from ..config import get_settings
from .deps import extract_session_id, require_auth

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

VALID_ROLES = {"ADMIN", "OPERATOR", "VIEWER"}


# ---------------------------------------------------------------------------
# Password hashing
# ---------------------------------------------------------------------------

def hash_password(password: str) -> tuple[str, str]:
    """Return (salt_hex, hash_hex), matching the Node baseline exactly."""
    cfg = get_settings()
    salt = secrets.token_bytes(16).hex()
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt.encode("utf-8"),  # Node used the hex *string* as the salt.
        n=cfg.scrypt_n,
        r=cfg.scrypt_r,
        p=cfg.scrypt_p,
        dklen=cfg.scrypt_keylen,
    )
    return salt, digest.hex()


def verify_password(password: str, salt: str, expected_hash: str) -> bool:
    """Constant-time verification against a stored hash."""
    cfg = get_settings()
    try:
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt.encode("utf-8"),
            n=cfg.scrypt_n,
            r=cfg.scrypt_r,
            p=cfg.scrypt_p,
            dklen=cfg.scrypt_keylen,
        ).hex()
    except ValueError:
        return False
    return hmac.compare_digest(digest, expected_hash)


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class RegisterRequest(BaseModel):
    email: str
    password: str
    name: str
    role: str = "OPERATOR"


class LoginRequest(BaseModel):
    email: str
    password: str


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.post("/register")
def register(payload: RegisterRequest) -> dict[str, Any]:
    email = payload.email.strip().lower()
    if not email or not payload.password or not payload.name:
        raise HTTPException(status_code=400, detail="email, password, and name are required")
    if payload.role not in VALID_ROLES:
        raise HTTPException(status_code=400, detail=f"role must be one of {sorted(VALID_ROLES)}")

    salt, password_hash = hash_password(payload.password)

    try:
        with db.transaction() as conn:
            row = db.fetch_one(
                conn,
                """
                INSERT INTO users (email, password_hash, salt, name, role)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, email, name, role, created_at
                """,
                (email, password_hash, salt, payload.name, payload.role),
            )
    except Exception as exc:  # unique violation
        if "unique" in str(exc).lower():
            raise HTTPException(status_code=409, detail="User already exists") from exc
        raise

    user = dict(row)
    session_id = bus.create_session(user)

    return {
        "success": True,
        "sessionId": session_id,
        "user": {
            "id": str(user["id"]),
            "email": user["email"],
            "name": user["name"],
            "role": user["role"],
        },
    }


@router.post("/login")
def login(payload: LoginRequest) -> dict[str, Any]:
    if not payload.email or not payload.password:
        raise HTTPException(status_code=400, detail="email and password are required")

    email = payload.email.strip().lower()
    with db.connection() as conn:
        user = db.fetch_one(
            conn,
            "SELECT id, email, name, role, password_hash, salt, created_at "
            "FROM users WHERE email = %s",
            (email,),
        )

    if not user or not verify_password(payload.password, user["salt"], user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    session_id = bus.create_session(dict(user))
    return {
        "success": True,
        "sessionId": session_id,
        "user": {
            "id": str(user["id"]),
            "email": user["email"],
            "name": user["name"],
            "role": user["role"],
        },
    }


@router.post("/logout")
def logout(request: Request) -> dict[str, Any]:
    session_id = extract_session_id(request)
    if session_id:
        bus.destroy_session(session_id)
    return {"success": True, "message": "Logged out successfully"}


@router.get("/me")
def whoami(session: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    return {"success": True, "user": session}
