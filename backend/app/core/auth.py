from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Optional

import jwt
from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select

from app.config import AppConfig
from app.db import Database
from app.models import Setting

COOKIE_NAME = "miufy_session"
AUTH_SETTING_KEY = "auth.admin"
JWT_ALGORITHM = "HS256"
TOKEN_TTL_SECONDS = 7 * 24 * 3600  # 7 days

# Scrypt parameters (stdlib, no C-extension dependency)
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def hash_password(password: str) -> str:
    """Hash a password with stdlib scrypt."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    dig_b64 = base64.b64encode(digest).decode("ascii")
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_b64}${dig_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored scrypt hash in constant time."""
    try:
        scheme, n_s, r_s, p_s, salt_b64, dig_b64 = stored_hash.split("$", 5)
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dig_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def load_or_create_jwt_secret(secret_path: Path) -> str:
    """Load persistent HS256 secret from disk or create a new random secret."""
    secret_path.parent.mkdir(parents=True, exist_ok=True)
    if secret_path.exists():
        content = secret_path.read_text(encoding="utf-8").strip()
        if len(content) >= 32:
            return content
    secret = secrets.token_urlsafe(48)
    secret_path.write_text(secret, encoding="utf-8")
    try:
        secret_path.chmod(0o600)
    except OSError:
        pass
    return secret


def create_access_token(username: str, secret: str) -> str:
    now = int(time.time())
    payload = {"sub": username, "iat": now, "exp": now + TOKEN_TTL_SECONDS}
    return jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str, secret: str) -> Optional[dict[str, Any]]:
    try:
        return jwt.decode(token, secret, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError:
        return None


def is_https_request(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "")
    if proto:
        return proto.split(",")[0].strip().lower() == "https"
    return request.url.scheme == "https"


def set_auth_cookie(response: Response, token: str, request: Request, base_path: str = "") -> None:
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=TOKEN_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        path=base_path or "/",
    )


def clear_auth_cookie(response: Response, base_path: str = "") -> None:
    response.delete_cookie(key=COOKIE_NAME, path=base_path or "/")


class LoginRateLimiter:
    """In-memory sliding-window login rate limiter per client IP."""

    def __init__(self, max_attempts: int = 10, window_seconds: int = 300) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._attempts: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, ip: str, now: float) -> deque[float]:
        dq = self._attempts[ip]
        cutoff = now - self.window_seconds
        while dq and dq[0] < cutoff:
            dq.popleft()
        return dq

    def is_limited(self, ip: str) -> bool:
        dq = self._prune(ip, time.time())
        return len(dq) >= self.max_attempts

    def record_failure(self, ip: str) -> None:
        dq = self._prune(ip, time.time())
        dq.append(time.time())

    def reset(self, ip: str) -> None:
        self._attempts.pop(ip, None)


async def get_admin_record(db: Database) -> Optional[dict[str, Any]]:
    async with db.session_factory() as sess:
        row = await sess.get(Setting, AUTH_SETTING_KEY)
        if row is None:
            return None
        try:
            data = json.loads(row.value_json)
            if isinstance(data, dict) and data.get("username") and data.get("password_hash"):
                return data
        except json.JSONDecodeError:
            return None
        return None


async def set_admin_record(db: Database, username: str, password: str) -> dict[str, Any]:
    record = {
        "username": username.strip(),
        "password_hash": hash_password(password),
        "updated_at": time.time(),
    }
    async with db.session_factory() as sess:
        row = await sess.get(Setting, AUTH_SETTING_KEY)
        if row is None:
            sess.add(
                Setting(
                    key=AUTH_SETTING_KEY,
                    value_json=json.dumps(record),
                    updated_at=time.time(),
                )
            )
        else:
            row.value_json = json.dumps(record)
            row.updated_at = time.time()
        await sess.commit()
    return record


async def bootstrap_admin_from_env(db: Database, config: AppConfig) -> None:
    """Create admin account from MIUFY_ADMIN_USER/PASSWORD if not yet initialized."""
    existing = await get_admin_record(db)
    if existing is not None:
        return
    if config.admin_user and config.admin_password:
        await set_admin_record(db, config.admin_user, config.admin_password)


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def require_auth(request: Request) -> dict[str, Any]:
    """FastAPI dependency enforcing session cookie auth unless MIUFY_AUTH_DISABLED=true."""
    config: AppConfig = request.app.state.config
    if config.auth_disabled:
        return {"username": "lan-user", "auth_disabled": True}

    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )

    secret: str = request.app.state.jwt_secret
    payload = decode_access_token(token, secret)
    if not payload or not payload.get("sub"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session",
        )

    return {"username": payload["sub"], "auth_disabled": False}
