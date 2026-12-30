"""Stage records of long requests: reached stages only, fixed words only."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import main, progress
from app.cti import analysis
from app.cti.analysis import AnalysisError


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(progress, "_records", type(progress._records)())


def states(record):
    return [(s["id"], s["state"]) for s in record["stages"]]


def test_only_reached_stages_are_done_and_the_stage_in_progress_is_running():
    with progress.track("k1", ["a", "b", "c"]):
        progress.stage("a")
        progress.stage("b")
        during = progress.read("k1")
    assert during["state"] == "running" and states(during) == [("a", "done"), ("b", "running"), ("c", "not_reached")]
    assert states(progress.read("k1")) == [("a", "done"), ("b", "done"), ("c", "not_reached")]   # c was never reached
    assert progress.read("k1")["state"] == "done"


def test_a_failure_names_the_stage_and_a_code_and_later_stages_stay_not_reached():
    with pytest.raises(ValueError):
        with progress.track("k2", ["a", "b", "c"]):
            progress.stage("a")
            progress.stage("b")
            progress.fail("model_call_failed")
            raise ValueError("stderr: secret text")
    record = progress.read("k2")
    assert states(record) == [("a", "done"), ("b", "failed"), ("c", "not_reached")]
    assert (record["state"], record["failed_stage"], record["error_code"]) == ("failed", "b", "model_call_failed")
    assert "secret" not in repr(record)


def test_no_key_and_unknown_key_record_nothing():
    with progress.track(None, ["a"]):
        progress.stage("a")
    assert progress._records == {} and progress.read("nobody") == {"state": "none", "stages": []}
    progress.fail("free text is refused")   # outside a run: no effect, no error
    with pytest.raises(ValueError):          # a key that cannot be recorded is an error, never a silent skip
        with progress.track("x" * (progress.MAX_KEY + 1), ["a"]):
            pass


def test_an_analysis_that_fails_in_the_model_call_says_where(monkeypatch):
    client = TestClient(main.app)

    def refuse(*args, **kwargs):
        raise AnalysisError("model refused")

    monkeypatch.setattr(analysis, "_call_json", refuse)
    body = {"input_kind": "text", "content": "The actor exploited Apache Struts on the web server.",
            "method": "staged", "progress_id": "abcd1234"}
    assert client.post("/api/ingest/analyze", json=body).status_code == 502
    record = client.get("/api/ingest/analyze/progress/abcd1234").json()
    assert states(record) == [("parse", "done"), ("extract", "failed"), ("synthesis", "not_reached"),
                              ("context", "not_reached"), ("build", "not_reached"), ("check", "not_reached"),
                              ("store", "not_reached")]
    assert record["error_code"] == "analysis_refused" and "refused" not in record["error_code"].replace("analysis_refused", "")
    # an unreadable source stops at the first stage
    assert client.post("/api/ingest/analyze", json={**body, "input_kind": "stix2.1", "content": "{", "progress_id": "abcd5678"}).status_code == 422
    record = client.get("/api/ingest/analyze/progress/abcd5678").json()
    assert (record["failed_stage"], record["error_code"]) == ("parse", "source_unreadable")
    assert client.get("/api/ingest/analyze/progress/never-used-id").json()["state"] == "none"
    assert client.get("/api/ingest/analyze/progress/x").status_code == 422      # refused, not answered "none"


def test_a_validation_with_no_deployment_stops_at_its_precondition(monkeypatch):
    from app.routers import validate

    client = TestClient(main.app)
    monkeypatch.setattr(validate.store, "get", lambda sid: {"id": sid})
    monkeypatch.setattr(validate.manager, "do_status", lambda sid: {"state": "not_created"})
    assert client.post("/api/validate/s1/run?progress_id=run00001").status_code == 400
    record = client.get("/api/validate/s1/progress/run00001").json()
    assert states(record) == [("precondition", "failed"), ("environment", "not_reached"), ("probes", "not_reached"),
                              ("rollup", "not_reached")]
    assert record["error_code"] == "not_deployed"
    # a run with no id records nothing, and no id reads another run
    assert client.post("/api/validate/s1/run").status_code == 400
    assert client.get("/api/validate/s1/progress/run00002").json() == {"state": "none", "stages": []}
    assert client.get("/api/validate/s1/progress/x").status_code == 422


def test_two_overlapping_runs_of_one_scenario_keep_their_own_stages(monkeypatch):
    """Review P1: B starts after A and ends first. A must still read as running, at its own stage."""
    import threading
    from app.routers import validate

    client = TestClient(main.app)
    monkeypatch.setattr(validate.store, "get", lambda sid: {"id": sid})
    monkeypatch.setattr(validate.manager, "do_status", lambda sid: {"state": "running"})
    a_in_environment, release_a = threading.Event(), threading.Event()
    calls = []

    def fake_run(sid):
        first = not calls
        calls.append(1)
        progress.stage("environment")
        if first:                      # run A stops here until B has started and ended
            a_in_environment.set()
            assert release_a.wait(5)
        progress.stage("probes")
        progress.stage("rollup")
        return {"ok": True}

    monkeypatch.setattr(validate.runner, "run", fake_run)
    a = threading.Thread(target=lambda: client.post("/api/validate/s1/run?progress_id=runAAAAA"))
    a.start()
    assert a_in_environment.wait(5)
    assert client.post("/api/validate/s1/run?progress_id=runBBBBB").status_code == 200     # B, whole run
    read = lambda run: client.get(f"/api/validate/s1/progress/{run}").json()
    assert read("runBBBBB")["state"] == "done"
    during = read("runAAAAA")
    assert during["state"] == "running" and states(during) == [
        ("precondition", "done"), ("environment", "running"), ("probes", "not_reached"), ("rollup", "not_reached")]
    release_a.set()
    a.join()
    assert read("runAAAAA")["state"] == "done" and {s["state"] for s in read("runAAAAA")["stages"]} == {"done"}
    # An id that was used before is never written again: the old record stays as it ended.
    monkeypatch.setattr(validate.manager, "do_status", lambda sid: {"state": "not_created"})
    assert client.post("/api/validate/s1/run?progress_id=runAAAAA").status_code == 400
    assert read("runAAAAA")["state"] == "done"


def test_a_reused_key_records_nothing_and_touches_no_other_record():
    with progress.track("outer", ["a", "b"]):
        progress.stage("a")
        with progress.track("outer", ["x"]):     # the same id again
            progress.stage("x")
        assert states(progress.read("outer")) == [("a", "running"), ("b", "not_reached")]


def test_a_running_record_is_never_evicted_and_an_old_request_cannot_write_to_a_newer_record(monkeypatch):
    """Third review P1. A holds an id and is still running while the table fills; B then asks for the same id."""
    import threading

    monkeypatch.setattr(progress, "_MAX", 5)
    a_started, a_go, a_done = threading.Event(), threading.Event(), threading.Event()

    def run_a():
        with progress.track("validation:s1:run00001", ["precondition", "environment"]):
            progress.stage("precondition")
            a_started.set()
            assert a_go.wait(5)
            progress.stage("environment")
        a_done.set()

    thread = threading.Thread(target=run_a)
    thread.start()
    assert a_started.wait(5)
    for n in range(20):                                   # far more ended runs than the table holds
        with progress.track(f"other:{n}", ["a"]):
            progress.stage("a")
    assert len(progress._records) == 5 and "validation:s1:run00001" in progress._records      # A was not dropped
    assert progress.read("validation:s1:run00001")["state"] == "running"
    # B reuses A's id while A runs: B records nothing, and reads show A, still running at its own stage.
    with progress.track("validation:s1:run00001", ["precondition", "environment"]):
        progress.stage("precondition")
        progress.stage("environment")
        during = progress.read("validation:s1:run00001")
    assert states(during) == [("precondition", "running"), ("environment", "not_reached")] and during["state"] == "running"
    a_go.set()
    thread.join()
    assert progress.read("validation:s1:run00001")["state"] == "done"


def test_a_request_writes_only_to_the_record_it_opened_even_when_its_id_names_a_newer_one(monkeypatch):
    """The write is bound to the opener's record object. Force the worst case by hand: A's record leaves the
    table while A still runs, and B opens a record under the same id."""
    key = "validation:s1:run00001"
    with progress.track(key, ["precondition", "environment"]):                 # A
        progress.stage("precondition")
        a_record = progress._current.get()
        del progress._records[key]                                             # cannot happen by eviction any more
        with progress.track(key, ["precondition", "environment"]):             # B, same id, a new record
            progress.stage("precondition")
            b_record = progress._current.get()
            assert b_record is progress._records[key] and b_record is not a_record
            # A goes on and ends while B runs (A's own handle, as A's thread would hold it).
            token = progress._current.set(a_record)
            progress.stage("environment")
            progress._end(a_record, True, None)
            progress._current.reset(token)
            during_b = progress.read(key)
            assert during_b["state"] == "running"
            assert states(during_b) == [("precondition", "running"), ("environment", "not_reached")]
        assert progress.read(key)["state"] == "done" and a_record["state"] == "done"


def test_when_every_record_is_running_a_new_run_records_nothing_and_drops_none(monkeypatch):
    from contextlib import ExitStack

    monkeypatch.setattr(progress, "_MAX", 3)
    with ExitStack() as stack:
        for n in range(3):
            stack.enter_context(progress.track(f"busy:{n}", ["a"]))
        with progress.track("late:1", ["a"]):
            progress.stage("a")                         # writes nowhere
        assert sorted(progress._records) == ["busy:0", "busy:1", "busy:2"]
        assert all(progress.read(f"busy:{n}")["state"] == "running" for n in range(3))
        assert states(progress.read("busy:2")) == [("a", "not_reached")]      # the late run did not write to it
        assert progress.read("late:1") == {"state": "none", "stages": []}
    # ended records leave oldest first
    with progress.track("next:1", ["a"]):
        pass
    assert sorted(progress._records) == ["busy:1", "busy:2", "next:1"]


def test_the_longest_ids_the_routes_accept_are_recorded(monkeypatch):
    from app.routers import validate

    client = TestClient(main.app)
    scenario, run = "s" * 48, "r" * 64                       # the longest of each
    monkeypatch.setattr(validate.store, "get", lambda sid: {"id": sid})
    monkeypatch.setattr(validate.manager, "do_status", lambda sid: {"state": "not_created"})
    assert client.post(f"/api/validate/{scenario}/run?progress_id={run}").status_code == 400
    record = client.get(f"/api/validate/{scenario}/progress/{run}").json()
    assert (record["state"], record["failed_stage"], record["error_code"]) == ("failed", "precondition", "not_deployed")
    assert len(f"validation:{scenario}:{run}") <= progress.MAX_KEY
    # one character more is refused with 422 by both routes; nothing is silently dropped
    assert client.post(f"/api/validate/{scenario}/run?progress_id={run}x").status_code == 422
    assert client.get(f"/api/validate/{scenario}/progress/{run}x").status_code == 422
    # analysis: the longest id is recorded, a longer one is refused before any work
    body = {"input_kind": "stix2.1", "content": "{", "progress_id": "p" * 64}
    assert client.post("/api/ingest/analyze", json=body).status_code == 422          # the source is unreadable
    assert client.get(f"/api/ingest/analyze/progress/{'p' * 64}").json()["error_code"] == "source_unreadable"
    assert client.post("/api/ingest/analyze", json={**body, "progress_id": "p" * 65}).status_code == 422
    assert client.get(f"/api/ingest/analyze/progress/{'p' * 65}").status_code == 422
