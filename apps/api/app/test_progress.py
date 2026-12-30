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
    assert client.post("/api/validate/s1/run").status_code == 400
    record = client.get("/api/validate/s1/progress").json()
    assert states(record)[:2] == [("precondition", "failed"), ("environment", "not_reached")]
    assert record["error_code"] == "not_deployed"
    # a run that gets through records every stage it reached, from the runner itself
    monkeypatch.setattr(validate.manager, "do_status", lambda sid: {"state": "running"})

    def fake_run(sid):
        for name in ("environment", "behavior"):
            progress.stage(name)
        mid.update(progress.read(f"validation:{sid}"))
        for name in ("paths", "rollup"):
            progress.stage(name)
        return {"ok": True}

    mid: dict = {}
    monkeypatch.setattr(validate.runner, "run", fake_run)
    assert client.post("/api/validate/s1/run").status_code == 200
    assert states(mid) == [("precondition", "done"), ("environment", "done"), ("behavior", "running"),
                           ("paths", "not_reached"), ("rollup", "not_reached")]
    assert {s["state"] for s in client.get("/api/validate/s1/progress").json()["stages"]} == {"done"}
