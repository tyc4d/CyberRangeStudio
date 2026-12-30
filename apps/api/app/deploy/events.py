"""Live stage events for a deployment run: an in-process observer, never part of the deploy logic.

``manager.do_up`` and ``manager.do_reset`` open a run; the code they call marks the stages it really
reaches. Outside a run (for example a student lab) every call here does nothing, and a fault in this
module is swallowed, so watching a deployment can never change its outcome.

History is in memory only: it holds the unfinished and the latest finished run of a scenario and is
gone after an API restart. The durable record stays ``deployment_records``.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import itertools
import logging
import re
import threading
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

log = logging.getLogger(__name__)

# The stages each path can reach, in order. "cleanup" is not listed: it only happens after a failure.
STAGES: dict[tuple[str, str], list[str]] = {
    ("proxmox", "up"): ["preflight", "vm_clone", "vm_start", "files", "compose_up", "isolation", "ready", "flag"],
    ("proxmox", "reset"): ["preflight", "vm_stop", "rollback", "vm_start", "isolation", "compose_up", "ready", "flag"],
    ("local-docker", "up"): ["preflight", "compose_up", "isolation", "flag"],
}
# "flag" is the automatic flag planting: it starts only when the scenario has a planted exercise, and it
# ends "ok" only after the flag was read back from the lab. A lab without one never reaches the stage.
_MAX_SCENARIOS = 200
_MAX_DETAIL = 500

_lock = threading.Lock()
_runs: "OrderedDict[str, list[_Run]]" = OrderedDict()
_subscribers: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]]] = {}
_sequence = itertools.count(1)
_current: contextvars.ContextVar["_Run | None"] = contextvars.ContextVar("deploy_run", default=None)


class _Run:
    def __init__(self, scenario_id: str, action: str, backend: str) -> None:
        self.scenario_id, self.action, self.backend = scenario_id, action, backend
        self.run_id = uuid.uuid4().hex[:12]
        self.events: list[dict[str, Any]] = []
        self.stage: str | None = None
        self.finished = False


def _never_raises(function: Callable[..., None]) -> Callable[..., None]:
    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        try:
            function(*args, **kwargs)
        except Exception:
            log.exception("deploy event was not published")
    return wrapper


def _publish(run: _Run, kind: str, **fields: Any) -> None:
    if fields.get("detail"):
        fields["detail"] = str(fields["detail"])[:_MAX_DETAIL]
    with _lock:
        event = {"type": kind, "seq": next(_sequence), "run_id": run.run_id, "action": run.action,
                 "backend": run.backend, "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **fields}
        run.events.append(event)
        for loop, queue in list(_subscribers.get(run.scenario_id, ())):
            try:
                loop.call_soon_threadsafe(queue.put_nowait, event)
            except RuntimeError:  # that client's event loop is closed
                _subscribers[run.scenario_id].discard((loop, queue))


@_never_raises
def _begin(run: _Run) -> None:
    with _lock:
        _runs[run.scenario_id] = [item for item in _runs.get(run.scenario_id, []) if not item.finished] + [run]
        _runs.move_to_end(run.scenario_id)
        while len(_runs) > _MAX_SCENARIOS:
            _runs.popitem(last=False)
    _publish(run, "run_started", stages=STAGES.get((run.backend, run.action), []))


@_never_raises
def stage(name: str, detail: str | None = None) -> None:
    """The previous stage is complete and ``name`` starts now."""
    run = _current.get()
    if run is None:
        return
    _close(run, "ok", None)
    run.stage = name
    _publish(run, "stage", stage=name, status="started", detail=detail)


@_never_raises
def close(ok: bool, detail: str | None = None) -> None:
    """End the stage in progress, if there is one."""
    run = _current.get()
    if run is not None:
        _close(run, "ok" if ok else "failed", detail)


def _close(run: _Run, status: str, detail: str | None) -> None:
    if run.stage is not None:
        name, run.stage = run.stage, None
        _publish(run, "stage", stage=name, status=status, detail=detail)


@_never_raises
def _finish(run: _Run, ok: bool, state: str, error: str | None, already_running: bool = False) -> None:
    _close(run, "ok" if ok else "failed", None if ok else error)
    run.finished = True
    _publish(run, "run_finished", ok=ok, state=state, already_running=already_running)


@contextmanager
def run(scenario_id: str, action: str, backend: str) -> Iterator[Callable[[dict[str, Any]], None]]:
    """Observe one deployment run. Call the yielded function with its result; exceptions pass through."""
    current = _Run(scenario_id, action, backend)
    token = _current.set(current)
    _begin(current)
    stage("preflight")

    def finish(result: dict[str, Any]) -> None:
        try:
            ok = result.get("ok") is True
            _finish(current, ok, str(result.get("state") or ""),
                    str(result.get("error") or (result.get("result") or {}).get("error") or "") or None,
                    already_running=result.get("already_running") is True)
        except Exception:
            log.exception("deploy result event was not published")

    try:
        yield finish
    except Exception as exc:
        errors = getattr(exc, "errors", None)
        _finish(current, False, "failed", "; ".join(map(str, errors)) if isinstance(errors, list) else type(exc).__name__)
        raise
    finally:
        if not current.finished:
            _finish(current, False, "failed", "the deployment ended without a result")
        _current.reset(token)


# Put on a subscriber's queue to wake an idle socket whose session is gone.
REVOKED: dict[str, Any] = {"type": "session_revoked"}
# How often an idle socket checks that its session still stands (a session can expire with no event).
SESSION_CHECK_SECONDS = 15.0
# How long a revoke waits for a socket to confirm that its sender has ended. Nothing depends on the
# answer: before the wait starts the socket is marked revoked (its gate to the transport refuses
# every further frame), it is off the subscriber list, its sender is cancelled and its transport
# is aborted. The wait only lets an orderly close finish first.
REVOKE_CONFIRM_SECONDS = 2.0


# ---- what a socket may carry -------------------------------------------------------------
# A frame on the deploy-events socket carries state and codes ONLY: fixed words, short
# identifiers, numbers, booleans and a time. It never carries free text (a failure detail can
# hold command output). The detail of a stage stays in this process and is read over HTTP by a
# signed-in instructor (``details``). ``wire`` builds such a frame from a stored event and
# ``is_wire_frame`` is the check the socket's single gate applies to every frame it hands over.
_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|[+-]\d{2}:\d{2})\Z")
_token = lambda v: isinstance(v, str) and _TOKEN.match(v) is not None
_flag = lambda v: isinstance(v, bool)
_WIRE: dict[str, Callable[[Any], bool]] = {
    "type": lambda v: v in ("run_started", "stage", "run_finished"),
    "seq": lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0,
    "run_id": _token, "action": _token, "backend": _token, "stage": _token, "state": _token,
    "ts": lambda v: isinstance(v, str) and _TIME.match(v) is not None,
    "status": lambda v: v in ("started", "ok", "failed"),
    "stages": lambda v: isinstance(v, list) and len(v) <= 64 and all(_token(item) for item in v),
    "ok": _flag, "already_running": _flag, "has_detail": _flag,
}
_WIRE_REQUIRED = ("type", "seq", "run_id", "action", "backend", "ts")


def wire(event: dict[str, Any]) -> dict[str, Any]:
    """The part of a stored event a socket may send: state and codes only.

    A field that is not on the list, or whose value is not a fixed word, a short identifier, a
    number, a boolean or a time, is left out. The detail is replaced by ``has_detail``.
    """
    out = {key: value for key, value in event.items() if key in _WIRE and _WIRE[key](value)}
    if event.get("type") == "stage":
        out["has_detail"] = bool(event.get("detail"))
    return out


def _is_wire_event(event: Any) -> bool:
    return (isinstance(event, dict) and all(key in event for key in _WIRE_REQUIRED)
            and all(key in _WIRE and _WIRE[key](value) for key, value in event.items()))


def is_wire_frame(frame: Any) -> bool:
    """True for a frame that holds state and codes only: one event, or the replay list of events."""
    if isinstance(frame, dict) and frame.get("type") == "replay":
        return set(frame) == {"type", "events"} and isinstance(frame["events"], list) and all(
            _is_wire_event(event) for event in frame["events"])
    return _is_wire_event(frame)


def details(scenario_id: str) -> list[dict[str, Any]]:
    """The stage details kept for a scenario's runs, for an HTTP read by a signed-in instructor."""
    with _lock:
        stored = [event for item in _runs.get(scenario_id, []) for event in item.events]
    return [{"run_id": e["run_id"], "seq": e["seq"], "stage": e.get("stage"), "status": e.get("status"), "detail": e["detail"]}
            for e in sorted(stored, key=lambda e: e["seq"]) if e.get("type") == "stage" and e.get("detail")]


class _Socket:
    """What a revoke needs to end one socket for good."""

    def __init__(self, loop: asyncio.AbstractEventLoop, session: str | None) -> None:
        self.loop, self.session = loop, session
        self.revoked = False                 # set first by a revoke: every later send is refused
        self.cancel: Callable[[], None] | None = None   # stops the sender, also in the middle of a send
        self.abort: Callable[[], None] | None = None    # closes the connection hard, with no graceful send
        self.stopped = threading.Event()     # set by the socket once its sender has ended


_sockets: dict[int, _Socket] = {}   # id(queue) -> its socket record


def subscribe(scenario_id: str, session: str | None = None) -> tuple[asyncio.Queue, list[dict[str, Any]]]:
    """Register the calling event loop and return its queue with the events so far. No event is lost or doubled.

    ``session`` is the session token the socket was opened with, so the socket can be ended when
    that session is revoked.
    """
    queue: asyncio.Queue = asyncio.Queue()
    with _lock:
        loop = asyncio.get_running_loop()
        _subscribers.setdefault(scenario_id, set()).add((loop, queue))
        _sockets[id(queue)] = _Socket(loop, session)
        replay = [event for item in _runs.get(scenario_id, []) for event in item.events]
    return queue, sorted(replay, key=lambda event: event["seq"])


def on_revoke(queue: asyncio.Queue, cancel: Callable[[], None], abort: Callable[[], None] | None = None) -> None:
    """Give the socket's ways to stop: ``cancel`` its sender and ``abort`` its transport.

    Both are called on the socket's own event loop.
    """
    record = _sockets.get(id(queue))
    if record is not None:
        record.cancel, record.abort = cancel, abort


def is_revoked(queue: asyncio.Queue) -> bool:
    record = _sockets.get(id(queue))
    return record is None or record.revoked


def stopped(queue: asyncio.Queue) -> None:
    """The socket's sender has ended. Nothing more will be sent on it."""
    record = _sockets.get(id(queue))
    if record is not None:
        record.stopped.set()


def revoke_session(session: str) -> int:
    """End every socket opened with this session. When this returns, none of them sends anything more.

    Order, for each socket: (1) it is marked revoked and taken off the subscriber list. From
    that instant the socket's gate to the transport refuses every frame, so a sender that
    cannot be cancelled still cannot hand anything over; (2) on the socket's own event loop
    its sender is cancelled and its transport is aborted (closed hard, no graceful send);
    (3) this call waits a short time for the sender to confirm it has ended, and returns
    either way. The result does not depend on that confirmation: step 1 already made a
    later delivery impossible.

    Called when a session ends (logout). A socket also checks its session before the replay,
    before each event and while idle, which covers a session that expires with no logout.
    """
    if not session:
        return 0
    with _lock:
        targets = []
        for scenario_id, entries in list(_subscribers.items()):
            for entry in list(entries):
                record = _sockets.get(id(entry[1]))
                if record is not None and record.session == session:
                    record.revoked = True
                    entries.discard(entry)
                    targets.append((entry[1], record))
            if not entries:
                _subscribers.pop(scenario_id, None)
    for queue, record in targets:
        def stop(queue: asyncio.Queue = queue, record: _Socket = record) -> None:
            if record.cancel is not None:
                record.cancel()
            if record.abort is not None:
                record.abort()
            queue.put_nowait(REVOKED)   # wakes a sender that has not registered a cancel yet
        try:
            record.loop.call_soon_threadsafe(stop)
        except RuntimeError:            # that socket's event loop is closed: nothing can be sent on it
            record.stopped.set()
    for _, record in targets:
        record.stopped.wait(REVOKE_CONFIRM_SECONDS)
    return len(targets)


def unsubscribe(scenario_id: str, queue: asyncio.Queue) -> None:
    with _lock:
        record = _sockets.pop(id(queue), None)
        if record is not None:
            record.stopped.set()
        left = {entry for entry in _subscribers.get(scenario_id, set()) if entry[1] is not queue}
        if left:
            _subscribers[scenario_id] = left
        else:
            _subscribers.pop(scenario_id, None)
