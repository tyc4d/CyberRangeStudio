"""The windows-target routes need a logged-in instructor, an existing scenario and a valid host id, and keep
the test-approval and topology-approval gates (review H3). In-process app with a fake manager; no PVE."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import config, store, store_auth
from app.deploy import manager
from app.main import app
from app.routers import deploy as deploy_router
from app.validator.runner import windows_os_identity, windows_service_up

SCN = "win-routes"
BASE = f"/api/deploy/{SCN}/windows/dc01"


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(store_auth, "_DB", tmp_path / "auth.db")
    monkeypatch.setattr(store, "_DB", tmp_path / "scenarios.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    store.create({"id": SCN, "title": "t", "hosts": [], "services": [], "actions": []})
    for name, role in (("teacher", "instructor"), ("pupil", "student")):
        store_auth.create_user(name, f"{name}-pass", role)
    calls: list[tuple] = []
    approval = {"approved": True, "deployable": True, "message": ""}
    monkeypatch.setattr(deploy_router, "topology_approval_state", lambda ir: dict(approval))
    monkeypatch.setattr(manager, "record", lambda *args: calls.append(("record", *args[1:3])) or {"id": 1})
    monkeypatch.setattr(manager, "do_up_windows_target",
                        lambda s, h: calls.append(("up", s, h)) or {"ok": True, "state": "running"})
    monkeypatch.setattr(manager, "do_down_windows_target",
                        lambda s, h: calls.append(("down", s, h)) or {"ok": True, "state": "removed"})
    monkeypatch.setattr(manager, "is_windows_vm_host", lambda s, h: h == "dc01")
    monkeypatch.setattr(manager, "windows_vm_health",
                        lambda s, h: calls.append(("health", s, h)) or {"qga_reachable": True, "checks": []})
    return calls, approval


def client_for(name=None):
    client = TestClient(app)
    if name:
        token = client.post("/api/auth/login", json={"username": name, "password": f"{name}-pass"}).json()["token"]
        client.headers["Authorization"] = f"Bearer {token}"
    return client


def all_three(client, base=BASE):
    return [client.post(f"{base}/up", json={"test_approved": True}).status_code,
            client.post(f"{base}/down").status_code, client.get(f"{base}/health").status_code]


def test_no_login_is_401_and_nothing_runs(api):
    calls, _ = api
    assert all_three(client_for()) == [401, 401, 401]
    bad = TestClient(app)
    bad.headers["Authorization"] = "Bearer not-a-session"
    assert all_three(bad) == [401, 401, 401]
    assert calls == []


def test_a_student_is_403_and_nothing_runs(api):
    calls, _ = api
    assert all_three(client_for("pupil")) == [403, 403, 403]
    assert calls == []


def test_an_instructor_can_run_all_three(api):
    calls, _ = api
    assert all_three(client_for("teacher")) == [200, 200, 200]
    assert [c[0] for c in calls] == ["up", "down", "health"]


def test_unknown_scenario_is_404_and_bad_ids_are_422(api):
    calls, _ = api
    teacher = client_for("teacher")
    assert all_three(teacher, "/api/deploy/no-such-scenario/windows/dc01") == [404, 404, 404]
    assert all_three(teacher, f"/api/deploy/{SCN}/windows/Bad.Host") == [422, 422, 422]
    assert teacher.get(f"/api/deploy/{SCN}/windows/other-host/health").status_code == 404
    assert calls == []


def test_up_still_needs_explicit_test_approval(api):
    calls, _ = api
    teacher = client_for("teacher")
    assert teacher.post(f"{BASE}/up", json={}).status_code == 400
    assert teacher.post(f"{BASE}/up", json={"test_approved": False}).status_code == 400
    assert not [c for c in calls if c[0] == "up"]


@pytest.mark.parametrize("state", [{"approved": False, "deployable": False, "message": "no"},
                                   {"approved": True, "deployable": False, "message": "stale"}])
def test_up_still_needs_a_current_topology_approval(api, state):
    calls, approval = api
    approval.update(state)
    assert client_for("teacher").post(f"{BASE}/up", json={"test_approved": True}).status_code == 409
    assert not [c for c in calls if c[0] == "up"]


def test_a_refused_host_is_400(api, monkeypatch):
    def refuse(scenario_id, host_id):
        raise manager.PlanError(["host is not a windows-target VM of this scenario; nothing was touched"])
    monkeypatch.setattr(manager, "do_down_windows_target", refuse)
    assert client_for("teacher").post(f"{BASE}/down").status_code == 400


# ---- review L1: the validator never describes "running" as "guest agent reachable"

def health(**checks):
    return {"qga_reachable": checks.get("qga-reachable") == "PASS",
            "checks": [{"id": key, "status": value} for key, value in checks.items()],
            "evidence": {"os-version": "10.0.17763", "hostname": "WIN-TARGET"}}


def test_running_without_an_agent_answer_is_not_described_as_reachable():
    status, observed = windows_service_up(health(**{"vm-running": "PASS", "qga-reachable": "FAIL"}))
    assert status == "PASS" and "did NOT answer" in observed and "reachable" not in observed
    status, observed = windows_service_up(health(**{"vm-running": "PASS"}))
    assert "not checked" in observed
    status, observed = windows_service_up(health(**{"vm-running": "PASS", "qga-reachable": "PASS"}))
    assert "guest agent answered" in observed


@pytest.mark.parametrize("checks", [
    {"vm-running": "PASS", "qga-reachable": "FAIL", "os-version": "PASS", "hostname": "PASS"},
    {"vm-running": "PASS", "qga-reachable": "PASS", "os-version": "PASS"},                     # no hostname
    {"vm-running": "PASS", "qga-reachable": "PASS", "os-version": "PASS", "hostname": "NOT_TESTED"},
    {"vm-running": "PASS", "qga-reachable": "PASS", "os-version": "NOT_TESTED", "hostname": "PASS"}])
def test_identity_is_not_tested_unless_agent_version_and_hostname_all_pass(checks):
    assert windows_os_identity(health(**checks))[0] == "NOT_TESTED"


def test_identity_passes_only_with_all_three():
    status, observed = windows_os_identity(health(**{"vm-running": "PASS", "qga-reachable": "PASS",
                                                     "os-version": "PASS", "hostname": "PASS"}))
    assert status == "PASS" and "WIN-TARGET" in observed
