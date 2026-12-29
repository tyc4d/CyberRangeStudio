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
    c.execute(
        """CREATE TABLE IF NOT EXISTS exercises (
            scenario_id TEXT PRIMARY KEY, title TEXT NOT NULL, flag TEXT NOT NULL,
            difficulty TEXT NOT NULL DEFAULT 'medium', description TEXT NOT NULL DEFAULT '',
            flag_source TEXT NOT NULL DEFAULT 'value', proof_id TEXT, created_at REAL, updated_at REAL
        )"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS ix_flag_sub_student ON flag_submissions(student_id, scenario_id, ts)")
    _migrate_flag_planting(c)
    return c


def _add_columns(c: sqlite3.Connection, table: str, columns: tuple[tuple[str, str], ...]) -> None:
    have = {str(row[1]) for row in c.execute(f"PRAGMA table_info({table})").fetchall()}    # literal table names
    for column, definition in columns:
        if column not in have:
            try:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            except sqlite3.OperationalError as exc:        # another process added it first
                if "duplicate column" not in str(exc).lower():
                    raise


def _migrate_flag_planting(c: sqlite3.Connection) -> None:
    """Automatic flag planting. Existing rows keep their meaning: a typed or marker exercise keeps its
    flag and source, and old submissions keep their text. A planted exercise stores an EMPTY flag
    (never a placeholder that could be submitted); its flag exists only per lab round."""
    _add_columns(c, "exercises", (("revision", "INTEGER NOT NULL DEFAULT 1"), ("objective_id", "TEXT"),
                                  ("placement_digest", "TEXT"), ("auto_created", "INTEGER NOT NULL DEFAULT 0"),
                                  ("objective_kind", "TEXT")))
    # Planted exercises record every attempt as digest + length + verdict only, bound to its round. Every
    # attempt also records the exercise revision it was made under (NULL = before revisions = revision 1).
    _add_columns(c, "flag_submissions", (("round_id", "TEXT"), ("submitted_digest", "TEXT"),
                                         ("submitted_len", "INTEGER"), ("exercise_revision", "INTEGER")))
    c.execute(
        """CREATE TABLE IF NOT EXISTS flag_rounds (
            round_id TEXT PRIMARY KEY, scenario_id TEXT NOT NULL,
            owner_kind TEXT NOT NULL CHECK (owner_kind IN ('student','instructor')), owner_id INTEGER,
            lab_id TEXT NOT NULL UNIQUE, objective_id TEXT, placement_digest TEXT, key_id TEXT,
            exercise_revision INTEGER, deploy_mode TEXT, backend TEXT, role TEXT, vmid INTEGER, host_id TEXT,
            generation_id TEXT,
            state TEXT NOT NULL CHECK (state IN ('planned','planting','planted','failed','unsupported','unknown')),
            placement_verified INTEGER NOT NULL DEFAULT 0, acquisition_verified INTEGER,
            error_code TEXT, operation_id TEXT, boot TEXT, plant_count INTEGER NOT NULL DEFAULT 0,
            created_at REAL, updated_at REAL, verified_at REAL, superseded_at REAL, ended_at REAL
        )"""
    )
    _add_columns(c, "flag_rounds", (("objective_kind", "TEXT"), ("placement_json", "TEXT"), ("nonce_sha256", "TEXT"),
                                    ("compose_sha256", "TEXT"), ("lab_host_id", "TEXT"), ("container_id", "TEXT"),
                                    ("ir_version", "INTEGER"), ("compose_source_sha256", "TEXT")))

    c.execute("CREATE INDEX IF NOT EXISTS ix_flag_rounds_owner ON flag_rounds(scenario_id, owner_kind, owner_id)")
    # Who approved which flag placement. Kept here, not in the Scenario IR: an approval object that
    # arrives inside an edited IR proves nothing about who approved it.
    c.execute(
        """CREATE TABLE IF NOT EXISTS flag_approvals (
            scenario_id TEXT PRIMARY KEY, placement_digest TEXT NOT NULL, connections_digest TEXT NOT NULL,
            ir_version INTEGER, approved_by INTEGER NOT NULL, approved_at REAL NOT NULL
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS flag_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL, actor_id INTEGER, scenario_id TEXT,
            round_id TEXT, subject_id INTEGER, result TEXT NOT NULL, ts REAL
        )"""
    )
    _add_columns(c, "flag_audit", (("detail", "TEXT"),))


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
        # Keep one source of truth: an exercise's flag follows the instructor's latest set-flag.
        c.execute("UPDATE exercises SET flag=?, proof_id=NULL, updated_at=?, "
                  "revision=revision + (flag_source <> 'value'), flag_source='value' WHERE scenario_id=?",
                  (value, now, scenario_id))
    return {"scenario_id": scenario_id, "updated_at": now}


def get_flag(scenario_id: str) -> str | None:
    """The scoring flag: the exercise's flag when the scenario is an exercise, else the plain per-scenario flag."""
    with _LOCK, _conn() as c:
        row = c.execute("SELECT flag AS value FROM exercises WHERE scenario_id=?", (scenario_id,)).fetchone()
        if row is None:
            row = c.execute("SELECT value FROM flags WHERE scenario_id=?", (scenario_id,)).fetchone()
    # A planted exercise stores an empty flag: there is no per-scenario value to compare with.
    return row["value"] if row and row["value"] else None


def record_submission(student_id: int, scenario_id: str, submitted: str) -> dict[str, Any]:
    """Compare a submitted flag with the stored one and record the attempt. Seam for the scoring workstream."""
    expected = get_flag(scenario_id)
    correct = expected is not None and hmac.compare_digest((submitted or "").strip().encode(), expected.encode())
    now = time.time()
    with _LOCK, _conn() as c:
        planted = c.execute("SELECT 1 FROM exercises WHERE scenario_id=? AND flag_source='planted'",
                            (scenario_id,)).fetchone() is not None
        # This legacy path knows no round, so it can never score a planted exercise; it must not keep
        # the text either (it may be a real flag of some round).
        cur = c.execute(
            "INSERT INTO flag_submissions(student_id,scenario_id,submitted,correct,ts,submitted_digest,submitted_len) "
            "VALUES(?,?,?,?,?,?,?)",
            (student_id, scenario_id, None if planted or _digest_only(submitted) else submitted, int(correct), now,
             hashlib.sha256((submitted or "").encode("utf-8")).hexdigest()
             if planted or _digest_only(submitted) else None,
             len(submitted or "") if planted or _digest_only(submitted) else None),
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


# ---------- exercises (Phase 5: catalog + scoring) ----------

DIFFICULTIES = ("easy", "medium", "hard")
FLAG_SOURCES = ("value", "marker")             # a flag the instructor chose: one value for the scenario
PLANTED = "planted"                            # the platform plants a different flag in every lab round
MAX_FLAG_LEN = 512
FLAG_RATE_MAX = int(os.getenv("CR_FLAG_RATE_MAX", "10"))           # attempts allowed ...
FLAG_RATE_WINDOW = float(os.getenv("CR_FLAG_RATE_WINDOW", "60"))   # ... per this many seconds, per student+exercise


def _digest_only(value: Any) -> bool:
    """A value shaped like a platform flag is never stored as text, whatever the exercise's flag source is
    now: it may be the real flag of some lab round (for example one planted before the source was changed)."""
    from app.flags.scrub import PLATFORM_FLAG
    return isinstance(value, str) and PLATFORM_FLAG.search(value) is not None


# ---------- server-kept approval of a flag placement ----------

def record_flag_approval(scenario_id: str, *, placement_digest: str, connections_digest: str,
                         ir_version: Any, approved_by: int) -> None:
    """An instructor session approved exactly this placement, these connections and this scenario version."""
    with _LOCK, _conn() as c:
        c.execute("INSERT OR REPLACE INTO flag_approvals(scenario_id,placement_digest,connections_digest,ir_version,"
                  "approved_by,approved_at) VALUES(?,?,?,?,?,?)",
                  (scenario_id, placement_digest, connections_digest,
                   ir_version if isinstance(ir_version, int) and not isinstance(ir_version, bool) else None,
                   approved_by, time.time()))


def clear_flag_approval(scenario_id: str) -> None:
    with _LOCK, _conn() as c:
        c.execute("DELETE FROM flag_approvals WHERE scenario_id=?", (scenario_id,))


def flag_approval_matches(scenario_id: str, *, placement_digest: Any, connections_digest: Any,
                          ir_version: Any) -> bool:
    with _LOCK, _conn() as c:
        row = c.execute("SELECT * FROM flag_approvals WHERE scenario_id=?", (scenario_id,)).fetchone()
    return (row is not None and isinstance(placement_digest, str) and isinstance(connections_digest, str)
            and hmac.compare_digest(row["placement_digest"], placement_digest)
            and hmac.compare_digest(row["connections_digest"], connections_digest)
            and row["ir_version"] == ir_version)


class FlagNotReady(Exception):
    """A planted exercise cannot be scored now: the caller's own lab round has no verified flag."""

    def __init__(self, flag_state: str):
        super().__init__("no verified flag is planted in your lab")
        self.flag_state = flag_state


class RateLimited(Exception):
    def __init__(self, retry_after: int):
        super().__init__(f"too many attempts; retry in {retry_after}s")
        self.retry_after = retry_after


def _exercise(row: sqlite3.Row | None) -> dict[str, Any] | None:
    """Public view of an exercise. The flag value itself is never part of it."""
    if row is None:
        return None
    return {"scenario_id": row["scenario_id"], "title": row["title"], "difficulty": row["difficulty"],
            "description": row["description"],
            "flag_set": bool(row["flag"]) or row["flag_source"] == PLANTED, "flag_source": row["flag_source"],
            "proof_id": row["proof_id"], "objective_id": row["objective_id"],
            "objective_kind": row["objective_kind"], "revision": row["revision"],
            "auto_created": bool(row["auto_created"]), "created_at": row["created_at"],
            "updated_at": row["updated_at"]}


def upsert_exercise(scenario_id: str, *, title: str | None = None, difficulty: str | None = None,
                    description: str | None = None, flag: str | None = None, flag_source: str = "value",
                    proof_id: str | None = None, planted: dict[str, Any] | None = None) -> dict[str, Any]:
    """Mark a scenario as an exercise, or update one. A new exercise needs a title and a flag; on update every
    field left as None keeps its value. Raises ValueError on bad input.

    ``planted`` ({"objective_id", "objective_kind", "placement_digest"}) is the instructor's explicit choice of the automatic
    flag instead of a typed one. Changing the flag source in either direction starts a new revision: rounds
    planted before it no longer score."""
    if planted is not None and flag is not None:
        raise ValueError("give either a flag or the planted flag, not both")
    if not scenario_id:
        raise ValueError("scenario_id is required")
    if title is not None:
        title = title.strip()
        if not title:
            raise ValueError("title must not be empty")
    if difficulty is not None and difficulty not in DIFFICULTIES:
        raise ValueError(f"difficulty must be one of {DIFFICULTIES}")
    if flag is not None:
        flag = flag.strip()
        if not flag or len(flag) > MAX_FLAG_LEN:
            raise ValueError(f"flag must be 1-{MAX_FLAG_LEN} characters")
        if flag_source not in FLAG_SOURCES:
            raise ValueError(f"flag_source must be one of {FLAG_SOURCES}")
    now = time.time()
    with _LOCK, _conn() as c:
        row = c.execute("SELECT * FROM exercises WHERE scenario_id=?", (scenario_id,)).fetchone()
        if row is None:
            if not title or (flag is None and planted is None):
                raise ValueError("a new exercise needs a title and a flag")
            c.execute("INSERT INTO exercises(scenario_id,title,flag,difficulty,description,flag_source,proof_id,"
                      "created_at,updated_at,objective_id,placement_digest,objective_kind) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (scenario_id, title, flag or "", difficulty or "medium", (description or "").strip(),
                       PLANTED if planted is not None else flag_source,
                       proof_id if flag_source == "marker" and planted is None else None, now, now,
                       (planted or {}).get("objective_id"), (planted or {}).get("placement_digest"),
                       (planted or {}).get("objective_kind")))
        else:
            c.execute("UPDATE exercises SET title=?, difficulty=?, description=?, updated_at=? WHERE scenario_id=?",
                      (title if title is not None else row["title"],
                       difficulty if difficulty is not None else row["difficulty"],
                       description.strip() if description is not None else row["description"], now, scenario_id))
            if flag is not None:
                c.execute("UPDATE exercises SET flag=?, flag_source=?, proof_id=?, revision=revision+?, "
                          "objective_id=NULL, placement_digest=NULL, objective_kind=NULL WHERE scenario_id=?",
                          (flag, flag_source, proof_id if flag_source == "marker" else None,
                           int(row["flag_source"] == PLANTED), scenario_id))
            elif planted is not None:
                c.execute("UPDATE exercises SET flag='', flag_source=?, proof_id=NULL, revision=revision+?, "
                          "objective_id=?, placement_digest=?, objective_kind=? WHERE scenario_id=?",
                          (PLANTED, int(row["flag_source"] != PLANTED), planted.get("objective_id"),
                           planted.get("placement_digest"), planted.get("objective_kind"), scenario_id))
        return _exercise(c.execute("SELECT * FROM exercises WHERE scenario_id=?", (scenario_id,)).fetchone())


def ensure_planted_exercise(scenario_id: str, *, title: str, objective_id: str, placement_digest: str,
                            objective_kind: str | None = None) -> dict[str, Any] | None:
    """The exercise definition that an approved teaching plan with a flag placement implies.

    Creates it (``flag_source: planted``, nothing planted yet) so it can be assigned before any lab exists,
    or refreshes the objective of one that is already planted. A flag an instructor chose is never
    replaced: an exercise with a typed or marker flag is returned untouched, and a flag that was set
    through the older set-flag route before any exercise existed becomes a typed exercise with that flag."""
    if not scenario_id or not objective_id or not placement_digest:
        raise ValueError("scenario_id, objective_id and placement_digest are required")
    now = time.time()
    with _LOCK, _conn() as c:
        row = c.execute("SELECT * FROM exercises WHERE scenario_id=?", (scenario_id,)).fetchone()
        if row is None:
            chosen = c.execute("SELECT value FROM flags WHERE scenario_id=?", (scenario_id,)).fetchone()
            if chosen is not None and chosen["value"]:
                c.execute("INSERT INTO exercises(scenario_id,title,flag,difficulty,description,flag_source,proof_id,"
                          "created_at,updated_at,auto_created) VALUES(?,?,?,'medium','','value',NULL,?,?,1)",
                          (scenario_id, (title or "").strip() or scenario_id, chosen["value"], now, now))
            else:
                c.execute("INSERT INTO exercises(scenario_id,title,flag,difficulty,description,flag_source,proof_id,"
                          "created_at,updated_at,objective_id,placement_digest,auto_created,objective_kind) "
                          "VALUES(?,?,'','medium','',?,NULL,?,?,?,?,1,?)",
                          (scenario_id, (title or "").strip() or scenario_id, PLANTED, now, now, objective_id,
                           placement_digest, objective_kind))
        elif row["flag_source"] == PLANTED and (row["objective_id"], row["placement_digest"], row["objective_kind"]) != (
                objective_id, placement_digest, objective_kind):
            # A live lab keeps the placement it was deployed with; this only affects rounds opened later.
            c.execute("UPDATE exercises SET objective_id=?, placement_digest=?, objective_kind=?, updated_at=? "
                      "WHERE scenario_id=?", (objective_id, placement_digest, objective_kind, now, scenario_id))
        return _exercise(c.execute("SELECT * FROM exercises WHERE scenario_id=?", (scenario_id,)).fetchone())


def planted_scenario_ids() -> set[str]:
    """Scenarios whose exercise uses the planted flag: their plan, IaC and exports show where it goes."""
    with _LOCK, _conn() as c:
        return {row[0] for row in c.execute("SELECT scenario_id FROM exercises WHERE flag_source=?", (PLANTED,))}


def get_exercise(scenario_id: str) -> dict[str, Any] | None:
    with _LOCK, _conn() as c:
        return _exercise(c.execute("SELECT * FROM exercises WHERE scenario_id=?", (scenario_id,)).fetchone())


def list_exercises() -> list[dict[str, Any]]:
    with _LOCK, _conn() as c:
        rows = c.execute("SELECT * FROM exercises ORDER BY created_at, scenario_id").fetchall()
    return [_exercise(r) for r in rows]


def assigned_exercises(student_id: int) -> list[dict[str, Any]]:
    """The student's assigned scenarios that are exercises, oldest assignment first."""
    with _LOCK, _conn() as c:
        rows = c.execute("SELECT e.* FROM assignments a JOIN exercises e ON e.scenario_id = a.scenario_id "
                         "WHERE a.student_id=? ORDER BY a.id", (student_id,)).fetchall()
    return [_exercise(r) for r in rows]


def _score(c: sqlite3.Connection, student_id: int, scenario_id: str, round_id: str | None = None,
           *, by_round: bool = False, revision: int | None = None) -> dict[str, Any]:
    """Attempts and solved state under one exercise revision. ``by_round`` counts one flag round only
    (no round: nothing counted). Attempts made before a change of the flag source do not count after it."""
    q, args = "FROM flag_submissions WHERE student_id=? AND scenario_id=?", [student_id, scenario_id]
    if revision is not None:
        q += " AND COALESCE(exercise_revision, 1)=?"
        args.append(revision)
    if by_round:
        q += " AND round_id IS ?"
        args.append(round_id if round_id is not None else "\x00no-round")
    row = c.execute("SELECT COUNT(*) AS n, MIN(CASE WHEN correct=1 THEN ts END) AS solved_at, MAX(ts) AS last " + q,
                    args).fetchone()
    return {"attempts": row["n"], "solved": row["solved_at"] is not None, "solved_at": row["solved_at"],
            "last_attempt_at": row["last"]}


def _exercise_score(c: sqlite3.Connection, student_id: int, scenario_id: str) -> dict[str, Any]:
    """Score as shown to people, always under the exercise's current revision.

    A planted exercise is scored per lab round: the student's newest round (live or ended), so a solved
    earlier round does not solve a new lab; earlier rounds stay in the table as history. ``flag_state``
    says whether a flag can be submitted NOW, which is a different question from what was solved."""
    row = c.execute("SELECT flag_source, revision FROM exercises WHERE scenario_id=?", (scenario_id,)).fetchone()
    if row is None:
        return _score(c, student_id, scenario_id)
    if row["flag_source"] != PLANTED:
        return _score(c, student_id, scenario_id, revision=row["revision"])
    from app.flags import rounds
    current = rounds.current_round(c, scenario_id, student_id)
    mine = current if current and current["exercise_revision"] == row["revision"] else None
    return {**_score(c, student_id, scenario_id, mine["round_id"] if mine else None, by_round=True,
                     revision=row["revision"]),
            "flag_state": rounds.eligibility(current, student_id, row["revision"])}


def exercise_score(student_id: int, scenario_id: str) -> dict[str, Any]:
    with _LOCK, _conn() as c:
        return _exercise_score(c, student_id, scenario_id)


def submit_flag(student_id: int, scenario_id: str, submitted: str, *, rate_max: int | None = None,
                rate_window: float | None = None) -> dict[str, Any]:
    """Score one flag attempt against the exercise's flag (constant-time) and record it.

    Once solved, later submissions are checked but not recorded, so the attempt count stays the count to solve.
    Raises KeyError when the scenario has no exercise flag, RateLimited when the student sent too many attempts
    in the window, ValueError for an empty or oversized value. Check, count and insert run under one lock.

    A planted exercise is scored against the flag of the caller's OWN current lab round, and only while that
    round is planted and verified (else FlagNotReady, nothing recorded). Every attempt on it, right or wrong,
    is stored as digest + length + verdict: a wrong value may be another round's real flag."""
    value = (submitted or "").strip()
    if not value or len(value) > MAX_FLAG_LEN:
        raise ValueError(f"flag must be 1-{MAX_FLAG_LEN} characters")
    rate_max = FLAG_RATE_MAX if rate_max is None else rate_max
    rate_window = FLAG_RATE_WINDOW if rate_window is None else rate_window
    now = time.time()
    with _LOCK, _conn() as c:
        row = c.execute("SELECT flag, flag_source, revision FROM exercises WHERE scenario_id=?",
                        (scenario_id,)).fetchone()
        if row is None:
            raise KeyError(scenario_id)
        planted = row["flag_source"] == PLANTED
        round_id = None
        if planted:
            from app.flags import rounds
            round_id, expected = rounds.scoring_flag(c, scenario_id, student_id, row["revision"])
        else:
            expected = row["flag"]
        correct = bool(expected) and hmac.compare_digest(value.encode("utf-8"), expected.encode("utf-8"))
        del expected
        revision = row["revision"]
        score = _score(c, student_id, scenario_id, round_id, by_round=planted, revision=revision)
        if score["solved"]:
            return {"scenario_id": scenario_id, "correct": correct, "solved": True, "already_solved": True,
                    "attempts": score["attempts"], "solved_at": score["solved_at"]}
        recent = c.execute("SELECT ts FROM flag_submissions WHERE student_id=? AND scenario_id=? AND ts > ? "
                           "ORDER BY ts", (student_id, scenario_id, now - rate_window)).fetchall()
        if len(recent) >= rate_max:
            oldest = recent[len(recent) - rate_max]["ts"]
            raise RateLimited(max(1, int(oldest + rate_window - now + 0.999)))
        digest_only = planted or _digest_only(value)
        c.execute("INSERT INTO flag_submissions(student_id,scenario_id,submitted,correct,ts,round_id,"
                  "submitted_digest,submitted_len,exercise_revision) VALUES(?,?,?,?,?,?,?,?,?)",
                  (student_id, scenario_id, None if digest_only else value, int(correct), now, round_id,
                   hashlib.sha256(value.encode("utf-8")).hexdigest() if digest_only else None,
                   len(value) if digest_only else None, revision))
        score = _score(c, student_id, scenario_id, round_id, by_round=planted, revision=revision)
    return {"scenario_id": scenario_id, "correct": correct, "solved": score["solved"], "already_solved": False,
            "attempts": score["attempts"], "solved_at": score["solved_at"]}


def exercise_progress() -> list[dict[str, Any]]:
    """One row per (student, assigned exercise): who solved what, with attempt counts."""
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT u.id AS student_id, u.username, e.scenario_id, e.title, e.difficulty, e.flag_source, "
            "a.created_at AS assigned_at "
            "FROM assignments a JOIN users u ON u.id = a.student_id JOIN exercises e ON e.scenario_id = a.scenario_id "
            "WHERE u.role='student' ORDER BY u.username, a.id").fetchall()
        return [{**dict(r), **_exercise_score(c, r["student_id"], r["scenario_id"])} for r in rows]


def delete_exercise(scenario_id: str) -> dict[str, Any]:
    """Delete an exercise with its assignments and flag submissions, in one transaction. The scenario stays.

    Idempotent. When the scenario is not an exercise nothing is removed: assignments are shared with plain lab
    assignments (/api/auth/assign), which this must not wipe."""
    with _LOCK, _conn() as c:
        if c.execute("DELETE FROM exercises WHERE scenario_id=?", (scenario_id,)).rowcount == 0:
            return {"scenario_id": scenario_id, "deleted": False, "assignments": 0, "submissions": 0}
        assignments = c.execute("DELETE FROM assignments WHERE scenario_id=?", (scenario_id,)).rowcount
        submissions = c.execute("DELETE FROM flag_submissions WHERE scenario_id=?", (scenario_id,)).rowcount
        c.execute("DELETE FROM flag_rounds WHERE scenario_id=?", (scenario_id,))
    return {"scenario_id": scenario_id, "deleted": True, "assignments": assignments, "submissions": submissions}


def unassign(scenario_id: str, student_id: int | None = None) -> int:
    """Revoke a scenario from one student, or from every student when student_id is None. Returns the number of
    assignments removed. Submissions are kept, so assigning again restores the student's progress."""
    return _delete_for("assignments", scenario_id, student_id)


def reset_progress(scenario_id: str, student_id: int | None = None) -> int:
    """Delete the flag submissions of one student (or of every student) for a scenario. Returns the number removed."""
    return _delete_for("flag_submissions", scenario_id, student_id)


def _delete_for(table: str, scenario_id: str, student_id: int | None) -> int:
    q, args = f"DELETE FROM {table} WHERE scenario_id=?", [scenario_id]     # table is a literal from this module
    if student_id is not None:
        q += " AND student_id=?"
        args.append(student_id)
    with _LOCK, _conn() as c:
        return c.execute(q, args).rowcount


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
