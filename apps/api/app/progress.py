"""Where a long request stands: the stage it is in now, the stages it finished, the one that failed.

Analysis and validation each run inside one HTTP request, so a page that only waits for the
answer cannot say what is in progress or where it stopped. The code that does the work calls
``stage`` at the points where one part ends and the next begins; a second request reads the
record. A stage is recorded when the code reaches it, never from a timer or from an expected
order, and a stage that was not reached stays "not reached".

One record belongs to one run: the caller gives each request its own id, a record is written
only by the request that opened it, and an id that was used before records nothing. So two
runs of the same scenario at the same time never share or overwrite stages.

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

_KEY = re.compile(r"[A-Za-z0-9_:-]{1,96}\Z")
_MAX = 200
_lock = threading.Lock()
_records: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
_current: contextvars.ContextVar[str | None] = contextvars.ContextVar("progress_key", default=None)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def valid_key(key: Any) -> bool:
    return isinstance(key, str) and _KEY.match(key) is not None


@contextmanager
def track(key: str | None, planned: list[str]) -> Iterator[None]:
    """Record the stages of the work done inside. ``planned`` is the list of stages this run can
    reach, in the order of the code. With no key (the caller did not ask) nothing is recorded."""
    if not valid_key(key):
        yield
        return
    with _lock:
        if key in _records:
            key = None      # this id already names a run: its record is never overwritten or shared
        else:
            _records[key] = {"state": "running", "planned": list(planned), "reached": [], "stage": None,
                             "failed_stage": None, "error_code": None, "started_at": _now(), "ended_at": None}
            while len(_records) > _MAX:
                _records.popitem(last=False)
    if key is None:
        token = _current.set(None)      # also keeps this run from writing to a record an outer run opened
        try:
            yield
        finally:
            _current.reset(token)
        return
    token = _current.set(key)
    try:
        yield
    except BaseException as exc:
        _end(key, False, getattr(exc, "progress_code", None) or "error")
        raise
    else:
        _end(key, True, None)
    finally:
        _current.reset(token)


def stage(name: str) -> None:
    """The work reached ``name``: the stage before it is complete."""
    key = _current.get()
    if key is None:
        return
    with _lock:
        record = _records.get(key)
        if record is not None and record["state"] == "running":
            record["stage"] = name
            record["reached"].append(name)


def fail(code: str) -> None:
    """Name why the stage in progress fails, before the error is raised. A fixed word, never free text."""
    key = _current.get()
    with _lock:
        record = _records.get(key) if key else None
        if record is not None and record["state"] == "running" and _KEY.match(code):
            record["error_code"] = code


def _end(key: str, ok: bool, code: str | None) -> None:
    with _lock:
        record = _records.get(key)
        if record is None or record["state"] != "running":
            return
        record.update(state="done" if ok else "failed", ended_at=_now())
        if not ok:
            record["failed_stage"] = record["stage"]
            record["error_code"] = record["error_code"] or (code if code and _KEY.match(code) else "error")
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
