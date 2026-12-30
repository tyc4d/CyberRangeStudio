"""Where a long request stands: the stage it is in now, the stages it finished, the one that failed.

Analysis and validation each run inside one HTTP request, so a page that only waits for the
answer cannot say what is in progress or where it stopped. The code that does the work calls
``stage`` at the points where one part ends and the next begins; a second request reads the
record. A stage is recorded when the code reaches it, never from a timer or from an expected
order, and a stage that was not reached stays "not reached".

One record belongs to one run: the caller gives each request its own id, and a request writes
only to the record object it opened itself, never to "the record with this id". An id that is in
the table records nothing new. A running record is never dropped to make room. So two runs
never share or overwrite stages, also when ids repeat or the table is full.

The record holds fixed words only (stage ids, a state, an error code). It is kept in this
process, for the newest runs only. It decides nothing.
"""
from __future__ import annotations

import contextvars
import re
import threading
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

# A key is "<kind>:<ids>". The longest one the routes can make is "validation:" + a scenario id
# (48) + ":" + a progress id (64) = 124 characters. MAX_KEY is above that, and the routes refuse
# (422) an id whose key would not fit, so no accepted request is silently left unrecorded.
MAX_KEY = 160
_KEY = re.compile(r"[A-Za-z0-9_:-]{1,%d}\Z" % MAX_KEY)
_CODE = re.compile(r"[a-z0-9_]{1,48}\Z")
_MAX = 200
_lock = threading.Lock()
_records: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
# The record THIS request opened (the object, not its id). Every write goes to this object only,
# so a request can never write to a record that another request opened under the same id.
_current: contextvars.ContextVar["dict[str, Any] | None"] = contextvars.ContextVar("progress_record", default=None)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def valid_key(key: Any) -> bool:
    return isinstance(key, str) and _KEY.match(key) is not None


def _open(key: str, planned: list[str]) -> dict[str, Any] | None:
    """A new record under ``key``, or None when none may be opened. Caller holds the lock.

    - An id that names a record in the table (running or ended) is never reused.
    - Room is made only by dropping ENDED records, oldest first. A running record is never dropped.
    - If every record in the table is running, nothing is opened.
    """
    if key in _records:
        return None
    if len(_records) >= _MAX:
        ended = next((k for k, r in _records.items() if r["state"] != "running"), None)
        if ended is None:
            return None
        del _records[ended]
    record = {"state": "running", "planned": list(planned), "reached": [], "stage": None,
              "failed_stage": None, "error_code": None, "started_at": _now(), "ended_at": None}
    _records[key] = record
    return record


@contextmanager
def track(key: str | None, planned: list[str]) -> Iterator[None]:
    """Record the stages of the work done inside. ``planned`` is the list of stages this run can
    reach, in the order of the code. With no key (the caller did not ask) nothing is recorded.

    A key that is not valid raises ValueError: a caller must refuse such an id, not drop it.
    """
    if key is not None and not valid_key(key):
        raise ValueError("progress key is not valid")
    with _lock:
        record = _open(key, planned) if key is not None else None
    # With no record of its own this request writes nowhere, also not to a record an outer run opened.
    token = _current.set(record)
    try:
        yield
    except BaseException as exc:
        _end(record, False, getattr(exc, "progress_code", None) or "error")
        raise
    else:
        _end(record, True, None)
    finally:
        _current.reset(token)


def stage(name: str) -> None:
    """The work reached ``name``: the stage before it is complete."""
    record = _current.get()
    if record is None:
        return
    with _lock:
        if record["state"] == "running":
            record["stage"] = name
            record["reached"].append(name)


def fail(code: str) -> None:
    """Name why the stage in progress fails, before the error is raised. A fixed word, never free text."""
    record = _current.get()
    if record is None:
        return
    with _lock:
        if record["state"] == "running" and _CODE.match(code):
            record["error_code"] = code


def _end(record: dict[str, Any] | None, ok: bool, code: str | None) -> None:
    if record is None:
        return
    with _lock:
        if record["state"] != "running":
            return
        record.update(state="done" if ok else "failed", ended_at=_now())
        if not ok:
            record["failed_stage"] = record["stage"]
            record["error_code"] = record["error_code"] or (code if code and _CODE.match(code) else "error")
        record["stage"] = None


def read(key: str) -> dict[str, Any]:
    """The record as a list of stages with one state each: done, running, failed or not_reached."""
    with _lock:
        record = dict(_records[key], reached=list(_records[key]["reached"])) if key in _records else None
    if record is None:
        return {"state": "none", "stages": []}
    order = record["planned"] + [name for name in record["reached"] if name not in record["planned"]]
    stages = []
    for name in order:
        if name not in record["reached"]:
            state = "not_reached"
        elif name == record["stage"]:
            state = "running"
        elif name == record["failed_stage"]:
            state = "failed"
        else:
            state = "done"
        stages.append({"id": name, "state": state})
    out = {"state": record["state"], "stages": stages, "started_at": record["started_at"]}
    for field in ("ended_at", "failed_stage", "error_code"):
        if record[field]:
            out[field] = record[field]
    return out
