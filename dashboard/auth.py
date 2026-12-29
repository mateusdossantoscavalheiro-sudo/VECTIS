"""Hardened authentication, RBAC, session management, rate limiting, and audit logs."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from argon2 import PasswordHasher
    from argon2.exceptions import VerifyMismatchError

    _ARGON2_HASHER = PasswordHasher()
    _HAS_ARGON2 = True
except ImportError:
    _ARGON2_HASHER = None
    _HAS_ARGON2 = False

DEFAULT_AUTH_DB = os.getenv("VECTIS_AUTH_DB", "vectis_auth.db")
SESSION_COOKIE_NAME = "vectis_session"
SESSION_TTL_HOURS = int(os.getenv("VECTIS_SESSION_TTL_HOURS", "24"))
COOKIE_SECURE = os.getenv("VECTIS_COOKIE_SECURE", "false").lower() == "true"

VALID_ROLES = {"admin", "engineer", "operator", "viewer"}
CONTROL_ROLES = {"admin", "engineer"}

_PBKDF2_ITERATIONS = 310_000
_MAX_LOGIN_ATTEMPTS = 5
_RATE_WINDOW_SECONDS = 60.0

_rate_lock = threading.Lock()
_login_attempts: dict[tuple[str, str], deque[float]] = defaultdict(deque)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso(dt: datetime | None = None) -> str:
    value = dt or _utc_now()
    return value.isoformat().replace("+00:00", "Z")


def get_auth_connection(db_path: str | Path = DEFAULT_AUTH_DB) -> sqlite3.Connection:
    """Open a SQLite connection to vectis_auth.db in WAL mode."""
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_auth_db(db_path: str | Path = DEFAULT_AUTH_DB) -> None:
    """Initialize auth_users, auth_sessions, and audit_logs tables."""
    conn = get_auth_connection(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS auth_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'viewer',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS auth_sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                ip_address TEXT,
                FOREIGN KEY (user_id) REFERENCES auth_users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_utc TEXT NOT NULL,
                username TEXT,
                action TEXT NOT NULL,
                target TEXT,
                ip_address TEXT,
                detail TEXT
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def hash_password(password: str) -> str:
    """Hash a password using Argon2id, falling back to PBKDF2-HMAC-SHA256."""
    if _HAS_ARGON2 and _ARGON2_HASHER is not None:
        return _ARGON2_HASHER.hash(password)
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), _PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against an Argon2id or PBKDF2-HMAC-SHA256 hash."""
    if stored_hash.startswith("$argon2"):
        if not (_HAS_ARGON2 and _ARGON2_HASHER is not None):
            return False
        try:
            return _ARGON2_HASHER.verify(stored_hash, password)
        except VerifyMismatchError:
            return False
        except Exception:
            return False

    if stored_hash.startswith("pbkdf2_sha256$"):
        parts = stored_hash.split("$")
        if len(parts) != 4:
            return False
        _, iter_str, salt, expected_hex = parts
        try:
            iterations = int(iter_str)
        except ValueError:
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
        return hmac.compare_digest(dk.hex(), expected_hex)

    return False


def hash_session_token(token: str) -> str:
    """Return SHA-256 hex digest of an opaque session token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def check_rate_limit(client_ip: str, username: str) -> bool:
    """Return True if login attempt is allowed, False if rate-limited (5/min)."""
    key = (client_ip.strip(), username.strip().lower())
    now = time.monotonic()
    with _rate_lock:
        dq = _login_attempts[key]
        while dq and (now - dq[0]) > _RATE_WINDOW_SECONDS:
            dq.popleft()
        if len(dq) >= _MAX_LOGIN_ATTEMPTS:
            return False
        dq.append(now)
        return True


def reset_rate_limits() -> None:
    """Clear in-memory rate limit buckets (useful for tests)."""
    with _rate_lock:
        _login_attempts.clear()


def log_audit_event(
    action: str,
    username: str | None = None,
    target: str | None = None,
    ip_address: str | None = None,
    detail: str | None = None,
    db_path: str | Path = DEFAULT_AUTH_DB,
) -> None:
    """Write an immutable audit entry to audit_logs."""
    conn = get_auth_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO audit_logs (ts_utc, username, action, target, ip_address, detail)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (_utc_iso(), username, action, target, ip_address, detail),
        )
        conn.commit()
    finally:
        conn.close()


def needs_setup(db_path: str | Path = DEFAULT_AUTH_DB) -> bool:
    """Return True if no users exist yet in auth_users."""
    conn = get_auth_connection(db_path)
    try:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM auth_users").fetchone()
        return (row["cnt"] if row else 0) == 0
    finally:
        conn.close()


def create_initial_admin(
    username: str,
    password: str,
    ip_address: str | None = None,
    db_path: str | Path = DEFAULT_AUTH_DB,
) -> dict[str, Any]:
    """Atomically create the very first admin user using BEGIN IMMEDIATE."""
    clean_user = username.strip()
    if len(clean_user) < 3 or len(password) < 8:
        raise ValueError("Username must be at least 3 chars and password at least 8 chars.")

    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("BEGIN IMMEDIATE;")
        count = conn.execute("SELECT COUNT(*) AS cnt FROM auth_users").fetchone()["cnt"]
        if count > 0:
            conn.execute("ROLLBACK;")
            raise RuntimeError("Initial setup has already been completed.")

        now_iso = _utc_iso()
        pw_hash = hash_password(password)
        conn.execute(
            """
            INSERT INTO auth_users (username, password_hash, role, is_active, created_at)
            VALUES (?, ?, 'admin', 1, ?)
            """,
            (clean_user, pw_hash, now_iso),
        )
        conn.execute(
            """
            INSERT INTO audit_logs (ts_utc, username, action, target, ip_address, detail)
            VALUES (?, ?, 'SETUP_ADMIN', ?, ?, 'Initial administrator created')
            """,
            (now_iso, clean_user, clean_user, ip_address),
        )
        conn.execute("COMMIT;")
        return {"username": clean_user, "role": "admin"}
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


def authenticate_user(
    username: str,
    password: str,
    ip_address: str | None = None,
    db_path: str | Path = DEFAULT_AUTH_DB,
) -> tuple[str, dict[str, Any]] | None:
    """Verify credentials and create an opaque session token if valid."""
    clean_user = username.strip()
    conn = get_auth_connection(db_path)
    try:
        row = conn.execute(
            "SELECT id, username, password_hash, role, is_active FROM auth_users WHERE username = ?",
            (clean_user,),
        ).fetchone()
        if not row or not row["is_active"] or not verify_password(password, row["password_hash"]):
            return None

        raw_token = secrets.token_urlsafe(32)
        token_hash = hash_session_token(raw_token)
        now = _utc_now()
        expires = now + timedelta(hours=SESSION_TTL_HOURS)
        conn.execute(
            """
            INSERT INTO auth_sessions (token_hash, user_id, created_at, expires_at, ip_address)
            VALUES (?, ?, ?, ?, ?)
            """,
            (token_hash, row["id"], _utc_iso(now), _utc_iso(expires), ip_address),
        )
        conn.execute(
            """
            INSERT INTO audit_logs (ts_utc, username, action, target, ip_address, detail)
            VALUES (?, ?, 'LOGIN_SUCCESS', ?, ?, 'Session issued')
            """,
            (_utc_iso(now), row["username"], row["username"], ip_address),
        )
        conn.commit()
        return raw_token, {"id": row["id"], "username": row["username"], "role": row["role"]}
    finally:
        conn.close()


def get_session_user(
    raw_token: str | None,
    db_path: str | Path = DEFAULT_AUTH_DB,
) -> dict[str, Any] | None:
    """Look up an active, non-expired session by opaque token."""
    if not raw_token:
        return None
    token_hash = hash_session_token(raw_token)
    now_iso = _utc_iso()
    conn = get_auth_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT u.id, u.username, u.role, s.expires_at
            FROM auth_sessions s
            JOIN auth_users u ON u.id = s.user_id
            WHERE s.token_hash = ? AND u.is_active = 1
            """,
            (token_hash,),
        ).fetchone()
        if not row:
            return None
        if row["expires_at"] <= now_iso:
            conn.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (token_hash,))
            conn.commit()
            return None
        return {"id": row["id"], "username": row["username"], "role": row["role"]}
    finally:
        conn.close()


def revoke_session(
    raw_token: str | None,
    ip_address: str | None = None,
    db_path: str | Path = DEFAULT_AUTH_DB,
) -> None:
    """Revoke a session token from auth_sessions."""
    if not raw_token:
        return
    token_hash = hash_session_token(raw_token)
    conn = get_auth_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT u.username FROM auth_sessions s
            JOIN auth_users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        conn.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (token_hash,))
        if row:
            conn.execute(
                """
                INSERT INTO audit_logs (ts_utc, username, action, target, ip_address, detail)
                VALUES (?, ?, 'LOGOUT', ?, ?, 'Session revoked')
                """,
                (_utc_iso(), row["username"], row["username"], ip_address),
            )
        conn.commit()
    finally:
        conn.close()
