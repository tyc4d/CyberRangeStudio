"""The key file that per-round flags are derived from.

One JSON file beside the auth database (0600): ``{"active": key_id, "keys": {key_id: hex}}``.
A round stores the ``key_id`` it was planted with, so a later rotation keeps old rounds
verifiable. The file is created exactly once, atomically, and only while no round exists yet;
after that a missing or damaged file fails closed. A key never goes into a guest, an export,
a record or an error message.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import threading
from pathlib import Path

_KEY_ID_RE = re.compile(r"^k[0-9a-f]{12}$")
_KEY_RE = re.compile(r"^[0-9a-f]{64}$")
FLAG_RE = re.compile(r"^CR\{[0-9a-f]{32}\}$")
_PURPOSE = "cyberrange-flag-v1"
_lock = threading.Lock()


class KeyUnavailable(Exception):
    """The key for a round cannot be used. The message never carries key material."""


def _path() -> Path:
    # Beside the auth database: the rounds that name a key id live there, and the two are backed up together.
    from app import store_auth
    return Path(store_auth._DB).parent / "flag-keys.json"


def _load(path: Path) -> dict[str, object] | None:
    """The key document, None when there is no file. Anything else that is wrong raises."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError:
        raise KeyUnavailable("the flag key file cannot be opened safely") from None
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode) or status.st_mode & 0o077 or status.st_uid != os.getuid():
            raise KeyUnavailable("the flag key file has unsafe ownership or permissions")
        raw = os.read(descriptor, 65536)
    finally:
        os.close(descriptor)
    try:
        document = json.loads(raw)
        keys = document["keys"]
        if (not isinstance(keys, dict) or not keys or document["active"] not in keys
                or any(not _KEY_ID_RE.fullmatch(str(k)) or not _KEY_RE.fullmatch(str(v)) for k, v in keys.items())):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise KeyUnavailable("the flag key file is damaged") from None
    return document


def _create(path: Path) -> None:
    """Write a new key file without ever replacing an existing one (another process may win)."""
    key_id = "k" + secrets.token_hex(6)
    body = json.dumps({"active": key_id, "keys": {key_id: secrets.token_hex(32)}}).encode()
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(descriptor, body)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    try:
        os.link(temporary, path)             # fails if the file exists: never overwrites
    except FileExistsError:
        pass
    finally:
        os.unlink(temporary)


def active_key(*, may_create: bool) -> tuple[str, bytes]:
    """The key new rounds use. ``may_create`` is true only while no round exists anywhere."""
    with _lock:
        path = _path()
        document = _load(path)
        if document is None:
            if not may_create:
                raise KeyUnavailable("the flag key file is missing although flag rounds exist")
            _create(path)
            document = _load(path)
            if document is None:
                raise KeyUnavailable("the flag key file could not be created")
        key_id = str(document["active"])
        return key_id, bytes.fromhex(document["keys"][key_id])       # type: ignore[index]


def key(key_id: str) -> bytes:
    """The key of an existing round. Never creates one."""
    with _lock:
        document = _load(_path())
    if document is None or key_id not in document["keys"]:           # type: ignore[operator]
        raise KeyUnavailable("the key of this flag round is not available")
    return bytes.fromhex(document["keys"][key_id])                   # type: ignore[index]


def derive_flag(secret: bytes, *, key_id: str, scenario_id: str, owner_kind: str, owner_id: int | None,
                round_id: str, objective_id: str) -> str:
    """HMAC-SHA256 over a versioned, purpose-tagged canonical tuple. All inputs are server records."""
    message = json.dumps([_PURPOSE, key_id, scenario_id, owner_kind, owner_id, round_id, objective_id],
                         separators=(",", ":"), ensure_ascii=True).encode()
    return "CR{" + hmac.new(secret, message, hashlib.sha256).hexdigest()[:32] + "}"


def submission_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
