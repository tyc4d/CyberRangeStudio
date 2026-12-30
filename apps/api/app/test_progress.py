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
