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


# Put on a subscriber's queue to tell its socket to close: the session it was opened with is gone.
REVOKED: dict[str, Any] = {"type": "session_revoked"}
_sessions: dict[int, str] = {}   # id(queue) -> the session token the socket was opened with
# One gate per socket. The socket holds it while it checks its session AND sends; a revoke takes it
# to mark the socket revoked. So once a revoke has returned, that socket sends nothing more: an
# event that was queued, or already checked, before the revoke cannot slip out after it.
_gates: dict[int, threading.Lock] = {}
_revoked: set[int] = set()
# How often an idle socket checks that its session still stands (a session can expire with no event).
SESSION_CHECK_SECONDS = 15.0


def subscribe(scenario_id: str, session: str | None = None) -> tuple[asyncio.Queue, list[dict[str, Any]]]:
    """Register the calling event loop and return its queue with the events so far. No event is lost or doubled.

    ``session`` is the session token the socket was opened with, so the socket can be closed when
    that session is revoked.
    """
    queue: asyncio.Queue = asyncio.Queue()
    with _lock:
        _subscribers.setdefault(scenario_id, set()).add((asyncio.get_running_loop(), queue))
        _gates[id(queue)] = threading.Lock()
        if session:
            _sessions[id(queue)] = session
        replay = [event for item in _runs.get(scenario_id, []) for event in item.events]
    return queue, sorted(replay, key=lambda event: event["seq"])


def revoke_session(session: str) -> int:
    """Tell every socket opened with this session to close. Returns how many were told.

    Called when a session ends (logout). Thread-safe; never raises. A socket also checks its
    session before each event it sends, which covers a session that expires or is deleted
    without this call.
    """
    told = 0
    if not session:
        return told
    with _lock:
        targets = [(loop, queue) for entries in _subscribers.values() for loop, queue in entries
                   if _sessions.get(id(queue)) == session]
    for loop, queue in targets:
        gate = _gates.get(id(queue))
        # Wait for a send that is in flight, then shut the gate for good. (Bounded: a socket
        # that never returns must not hang a logout; its own session check still stops it.)
        held = gate.acquire(timeout=5) if gate else False
        try:
            _revoked.add(id(queue))
        finally:
            if held:
                gate.release()
        try:
            loop.call_soon_threadsafe(queue.put_nowait, REVOKED)   # wake an idle socket so it closes now
            told += 1
        except RuntimeError:  # that client's event loop is closed
            pass
    return told


def gate(queue: asyncio.Queue) -> threading.Lock:
    """The socket's gate. Hold it across "is the session still good?" and the send that follows."""
    return _gates.get(id(queue)) or threading.Lock()


def is_revoked(queue: asyncio.Queue) -> bool:
    return id(queue) in _revoked


def unsubscribe(scenario_id: str, queue: asyncio.Queue) -> None:
    with _lock:
        _sessions.pop(id(queue), None)
        _gates.pop(id(queue), None)
        _revoked.discard(id(queue))
        left = {entry for entry in _subscribers.get(scenario_id, set()) if entry[1] is not queue}
        if left:
            _subscribers[scenario_id] = left
        else:
            _subscribers.pop(scenario_id, None)
