"""Auth & identity persistence (SQLite): users, bearer sessions, scenario assignments, per-scenario flags
and flag submissions. Same idiom as store.py (module lock + _conn() that creates tables on connect).
Passwords use stdlib PBKDF2-HMAC-SHA256 with a per-user salt; no extra dependencies."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import sqlite3
import threading
import time
from typing import Any

from app import config

log = logging.getLogger(__name__)

_LOCK = threading.Lock()
_DB = config.DATA_DIR / "auth.db"

ROLES = ("student", "instructor")
SESSION_TTL_SECONDS = int(os.getenv("CR_SESSION_TTL_SECONDS", str(12 * 3600)))
_PBKDF2_ITERATIONS = 200_000


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(_DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute(
        """CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('student','instructor')), created_at REAL
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created_at REAL, expires_at REAL
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS assignments (
            id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL, scenario_id TEXT NOT NULL,
            created_at REAL, UNIQUE (student_id, scenario_id)
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS flags (
            scenario_id TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS flag_submissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL, scenario_id TEXT NOT NULL,
            submitted TEXT, correct INTEGER, ts REAL
        )"""
    )
    return c


# ---------- passwords ----------

def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_hex, dk_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), dk_hex)


# ---------- users ----------

def _user(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {"id": row["id"], "username": row["username"], "role": row["role"], "created_at": row["created_at"]}


def create_user(username: str, password: str, role: str) -> dict[str, Any]:
    """Create a user. Raises ValueError on a bad role/empty field, KeyError if the username is taken."""
    username = (username or "").strip()
    if not username or not password:
        raise ValueError("username and password are required")
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    now = time.time()
    try:
        with _LOCK, _conn() as c:
            cur = c.execute(
                "INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                (username, hash_password(password), role, now),
            )
            uid = cur.lastrowid
    except sqlite3.IntegrityError as e:
        raise KeyError(username) from e
    return {"id": uid, "username": username, "role": role, "created_at": now}


def get_user(user_id: int) -> dict[str, Any] | None:
    with _LOCK, _conn() as c:
        return _user(c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())


def get_user_by_username(username: str) -> dict[str, Any] | None:
    with _LOCK, _conn() as c:
        return _user(c.execute("SELECT * FROM users WHERE username=?", ((username or "").strip(),)).fetchone())


def list_users(role: str | None = None) -> list[dict[str, Any]]:
    with _LOCK, _conn() as c:
        if role:
            rows = c.execute("SELECT * FROM users WHERE role=? ORDER BY id", (role,)).fetchall()
        else:
            rows = c.execute("SELECT * FROM users ORDER BY id").fetchall()
    return [_user(r) for r in rows]


def authenticate(username: str, password: str) -> dict[str, Any] | None:
    with _LOCK, _conn() as c:
        row = c.execute("SELECT * FROM users WHERE username=?", ((username or "").strip(),)).fetchone()
    if row is None:
        # Spend the same work as a real check so a missing user is not distinguishable by timing.
        verify_password(password or "", hash_password("x", b"\0" * 16))
        return None
    return _user(row) if verify_password(password or "", row["password_hash"]) else None


# ---------- sessions ----------

def create_session(user_id: int, ttl_seconds: int | None = None) -> dict[str, Any]:
    token = secrets.token_hex(32)
    now = time.time()
    expires = now + (ttl_seconds if ttl_seconds is not None else SESSION_TTL_SECONDS)
    with _LOCK, _conn() as c:
        c.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        c.execute("INSERT INTO sessions(token,user_id,created_at,expires_at) VALUES(?,?,?,?)",
                  (token, user_id, now, expires))
    return {"token": token, "user_id": user_id, "created_at": now, "expires_at": expires}


def get_session_user(token: str) -> dict[str, Any] | None:
    """The user behind a live session token; None for an unknown or expired token."""
    if not token:
        return None
    with _LOCK, _conn() as c:
        row = c.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token=? AND s.expires_at > ?",
            (token, time.time()),
        ).fetchone()
    return _user(row)


def has_live_session(user_id: int) -> bool:
    """True while the user holds at least one unexpired session (lab lifecycle: logout/expiry teardown)."""
    with _LOCK, _conn() as c:
        return c.execute("SELECT 1 FROM sessions WHERE user_id=? AND expires_at > ? LIMIT 1",
                         (user_id, time.time())).fetchone() is not None


def delete_session(token: str) -> bool:
    with _LOCK, _conn() as c:
        return c.execute("DELETE FROM sessions WHERE token=?", (token,)).rowcount > 0


# ---------- assignments ----------

def assign(student_id: int, scenario_id: str) -> dict[str, Any]:
    """Assign a scenario to a student (idempotent). Raises ValueError if the user is not a student."""
    user = get_user(student_id)
    if user is None or user["role"] != "student":
        raise ValueError("assignee must be an existing student")
    if not scenario_id:
        raise ValueError("scenario_id is required")
    now = time.time()
    with _LOCK, _conn() as c:
        c.execute("INSERT OR IGNORE INTO assignments(student_id,scenario_id,created_at) VALUES(?,?,?)",
                  (student_id, scenario_id, now))
        row = c.execute("SELECT * FROM assignments WHERE student_id=? AND scenario_id=?",
                        (student_id, scenario_id)).fetchone()
    return dict(row)


def list_assignments(student_id: int | None = None) -> list[dict[str, Any]]:
    with _LOCK, _conn() as c:
        if student_id is None:
            rows = c.execute("SELECT * FROM assignments ORDER BY id").fetchall()
        else:
            rows = c.execute("SELECT * FROM assignments WHERE student_id=? ORDER BY id", (student_id,)).fetchall()
    return [dict(r) for r in rows]


# ---------- flags ----------

def set_flag(scenario_id: str, value: str) -> dict[str, Any]:
    if not scenario_id or not value:
        raise ValueError("scenario_id and value are required")
    now = time.time()
    with _LOCK, _conn() as c:
        c.execute("INSERT OR REPLACE INTO flags(scenario_id,value,updated_at) VALUES(?,?,?)", (scenario_id, value, now))
    return {"scenario_id": scenario_id, "updated_at": now}


def get_flag(scenario_id: str) -> str | None:
    with _LOCK, _conn() as c:
        row = c.execute("SELECT value FROM flags WHERE scenario_id=?", (scenario_id,)).fetchone()
    return row["value"] if row else None


def record_submission(student_id: int, scenario_id: str, submitted: str) -> dict[str, Any]:
    """Compare a submitted flag with the stored one and record the attempt. Seam for the scoring workstream."""
    expected = get_flag(scenario_id)
    correct = expected is not None and hmac.compare_digest((submitted or "").strip().encode(), expected.encode())
    now = time.time()
    with _LOCK, _conn() as c:
        cur = c.execute(
            "INSERT INTO flag_submissions(student_id,scenario_id,submitted,correct,ts) VALUES(?,?,?,?,?)",
            (student_id, scenario_id, submitted, int(correct), now),
        )
    return {"id": cur.lastrowid, "student_id": student_id, "scenario_id": scenario_id, "correct": correct, "ts": now}


def list_submissions(student_id: int | None = None, scenario_id: str | None = None) -> list[dict[str, Any]]:
    q, args = "SELECT * FROM flag_submissions WHERE 1=1", []
    if student_id is not None:
        q += " AND student_id=?"
        args.append(student_id)
    if scenario_id is not None:
        q += " AND scenario_id=?"
        args.append(scenario_id)
    with _LOCK, _conn() as c:
        rows = c.execute(q + " ORDER BY id", args).fetchall()
    return [{**dict(r), "correct": bool(r["correct"])} for r in rows]


# ---------- first-boot seed ----------

def seed_instructor() -> dict[str, Any] | None:
    """Create the first instructor from CR_ADMIN_USER / CR_ADMIN_PASS. Idempotent: does nothing once any
    instructor exists. Without CR_ADMIN_PASS a random password is generated and logged once."""
    if list_users("instructor"):
        return None
    username = os.getenv("CR_ADMIN_USER", "").strip() or "instructor"
    password = os.getenv("CR_ADMIN_PASS", "")
    generated = not password
    if generated:
        password = secrets.token_urlsafe(12)
    try:
        user = create_user(username, password, "instructor")
    except KeyError:
        return None  # another process seeded it first
    if generated:
        log.warning("CyberRange: created instructor account %r with password %r (set CR_ADMIN_PASS to choose one)",
                    username, password)
    else:
        log.warning("CyberRange: created instructor account %r from CR_ADMIN_USER/CR_ADMIN_PASS", username)
    return user
