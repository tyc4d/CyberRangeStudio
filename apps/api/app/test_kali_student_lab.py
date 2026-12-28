"""kali-lab student layer: the terminal reaches only the caller's Kali VM; the brief shows only their own lab."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from app import config, provisioning, store, store_auth
from app.iac import generator
from app.main import app

SCN = "scn-kali"
KALI_ENV = ("CR_PVE_ACCESS_BRIDGE", "CR_PVE_KALI_SUBNET_BASE", "CR_PVE_KALI_TEMPLATE_VMID",
            "CR_PVE_TRAINING_ENABLED", "CR_LAB_QUEUE")
COMPOSE = yaml.safe_dump({"services": {n: {"image": "x"} for n in ("attacker", "web", "api", "db")}})
IR = {"id": SCN, "name": "Web to DB", "objective": "Read the customer table",
      "actions": [{"id": "a1", "name": "Scan"}, {"id": "a2", "name": "Exploit", "description": "Get a shell"}],
      "hosts": [{"id": "web", "name": "Shop server", "role": "victim-web"}],
      "services": [{"id": "s1", "name": "nginx", "version": "1.24"}],
      "environment_plan": {
          "hosts": [{"id": "attacker", "role": "attacker", "networks": ["external"]},
                    {"id": "web", "role": "victim-web", "networks": ["external", "internal"],
                     "services": [{"name": "nginx", "port": 8080, "protocol": "tcp"}]},
                    {"id": "api", "role": "victim-api", "networks": ["external"],
                     "services": [{"name": "api", "port": 8080, "protocol": "tcp"}]},
                    {"id": "db", "role": "database", "networks": ["internal"],
                     "services": [{"name": "postgres", "port": 5432, "protocol": "tcp"}]}],
          "networks": [{"id": "external"}, {"id": "internal"}],
          "connections": [{"from_host": "attacker", "to_host": "web", "port": 8080, "protocol": "tcp"},
                          {"from_host": "attacker", "to_host": "api", "port": 8080, "protocol": "tcp"},
                          {"from_host": "web", "to_host": "db", "port": 5432, "protocol": "tcp"}]}}


class Backend:
    def __init__(self):
        self.settings = SimpleNamespace(mode="live")
        self.labs, self.calls, self.bad_target, self.down_ok = {}, [], False, True

    def up(self, scenario_id, compose_yaml, *, host_id, attach_lab_network, compose_sha256, deploy_mode, target_ports):
        assert deploy_mode == "kali-lab" and attach_lab_network is False
        self.calls.append(("up", host_id, target_ports))
        n = len(self.labs)
        self.labs[host_id] = (900100 + 2 * n, 900101 + 2 * n)
        return {"ok": True, "state": "running", "vmid": 900100 + 2 * n, "target_vmid": 900101 + 2 * n,
                "target_ip": f"10.66.0.{4 * n + 2}", "generation_id": "g"}

    def isolation_report(self, scenario_id, *, vmid, host_id):
        self.calls.append(("isolation", vmid, host_id))
        return {"checked": True, "isolated": not (self.bad_target and host_id.endswith("-target")),
                "evidence": {"vmid": vmid}}

    def guest_exec(self, scenario_id, *, vmid, host_id, command, timeout):
        self.calls.append(("exec", vmid, host_id, command[-1], timeout))
        return {"stdout": "ok", "stderr": "", "exitcode": 0}

    def down_kali_lab(self, scenario_id, *, host_id):
        self.calls.append(("down", host_id))
        if not self.down_ok:
            return {"ok": False, "error": "target not confirmed"}
        self.labs.pop(host_id, None)
        return {"ok": True}

    def kinds(self, kind):
        return [c for c in self.calls if c[0] == kind]


@pytest.fixture
def backend(tmp_path, monkeypatch):
    monkeypatch.setattr(store_auth, "_DB", tmp_path / "auth.db")
    monkeypatch.setattr(store, "_DB", tmp_path / "scenarios.db")
    monkeypatch.setattr(provisioning, "_DB", tmp_path / "labs.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(generator, "get_generated", lambda sid: {"compose": COMPOSE, "report": {}})
    monkeypatch.setattr(generator, "inventory_plan_blockers", lambda ir: [])
    monkeypatch.setenv("CR_LAB_SWEEPER", "false")
    monkeypatch.setenv("CR_PVE_KALI_ENABLED", "true")
    monkeypatch.setenv("CR_MAX_CONCURRENT_LABS", "5")
    for name in KALI_ENV:
        monkeypatch.delenv(name, raising=False)
    store.create(dict(IR))
    fake = Backend()
    provisioning.set_backend_factory(lambda: fake)
    yield fake
    provisioning.wait_idle(20)
    provisioning.set_backend_factory(None)


def student(name):
    uid = store_auth.create_user(name, f"{name}-pass", "student")["id"]
    store_auth.assign(uid, SCN)
    store_auth.create_session(uid)
    return uid


def start(uid):
    provisioning.start_lab(uid)
    assert provisioning.wait_idle(20)
    return provisioning.lab_view(uid)["state"]


def test_terminal_targets_the_callers_kali_vm(backend):
    a, b = student("a"), student("b")
    assert start(a) == start(b) == "ready"
    provisioning.exec_in_lab(a, "nmap 10.66.0.2")
    provisioning.exec_in_lab(b, "id")
    assert backend.kinds("exec") == [
        ("exec", 900100, f"lab-s{a}-kali", "nmap 10.66.0.2", provisioning.EXEC_TIMEOUT),
        ("exec", 900102, f"lab-s{b}-kali", "id", provisioning.EXEC_TIMEOUT)]


def test_only_attacker_reachable_ports_are_published(backend):
    start(student("a"))
    assert backend.kinds("up")[0][2] == [
        {"service": "web", "port": 8080, "published": 8080, "protocol": "tcp"},
        {"service": "api", "port": 8080, "published": 20000, "protocol": "tcp"}]


def test_both_vms_must_pass_the_independent_isolation_check(backend):
    backend.bad_target = True
    uid = student("a")
    assert start(uid) == "error"
    assert {c[2] for c in backend.kinds("isolation")} == {f"lab-s{uid}-kali", f"lab-s{uid}-target"}
    assert backend.kinds("down") == [("down", f"lab-s{uid}")] and backend.labs == {}


def test_teardown_uses_the_stored_mode_and_retries_until_confirmed(backend, monkeypatch):
    uid = student("a")
    start(uid)
    monkeypatch.setenv("CR_PVE_KALI_ENABLED", "false")          # switched off while the lab runs
    backend.down_ok = False
    provisioning.stop_lab(uid)
    provisioning.wait_idle(20)
    assert provisioning.list_live()[0]["state"] == "teardown_failed"
    backend.down_ok = True
    provisioning.sweep(reap=False)
    provisioning.wait_idle(20)
    assert provisioning.list_live() == [] and backend.labs == {}


def test_two_vms_per_lab_halve_the_capacity(backend, monkeypatch):
    assert provisioning.max_concurrent_labs() == 2
    monkeypatch.setenv("CR_PVE_KALI_ENABLED", "false")
    assert provisioning.max_concurrent_labs() == 5


def test_unsafe_settings_make_the_service_unavailable(backend, monkeypatch):
    monkeypatch.setenv("CR_PVE_ACCESS_BRIDGE", "vmbr0")
    with pytest.raises(provisioning.LabError) as error:
        provisioning.start_lab(student("a"))
    assert error.value.code == "service_unavailable" and backend.calls == []


def client_for(name):
    client = TestClient(app)
    response = client.post("/api/auth/login", json={"username": name, "password": f"{name}-pass"})
    client.headers["Authorization"] = f"Bearer {response.json()['token']}"
    return client


def test_brief_shows_exactly_the_callers_own_lab(backend):
    a, _ = student("a"), student("b")
    start(a)
    response = client_for("a").get("/api/student/lab/brief")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "briefing": {"title": "Web to DB", "scenario": "Web to DB", "objective": "Read the customer table",
                     "difficulty": "medium"},
        "attacker": {"kind": "kali", "label": "Kali Linux", "access": "web-terminal", "note": ""},
        "targets": [
            {"id": "web", "name": "Shop server", "role": "victim-web", "ip": "10.66.0.2", "status": "up",
             "ports": [{"port": 8080, "proto": "tcp", "service": "nginx", "version": "1.24"}]},
            {"id": "api", "name": "api", "role": "victim-api", "ip": "10.66.0.2", "status": "up",
             "ports": [{"port": 20000, "proto": "tcp", "service": "api"}]}],
        "hints": [{"step": 1, "text": "Scan"}, {"step": 2, "text": "Exploit"}]}
    other = client_for("b").get("/api/student/lab/brief").json()        # same scenario, but no lab of their own
    assert other["briefing"] is None and other["targets"] == [] and "hints" not in other
    assert TestClient(app).get("/api/student/lab/brief").status_code == 401


def test_brief_uses_the_exercise_and_never_its_flag(backend):
    uid = student("a")
    store_auth.upsert_exercise(SCN, title="Shop heist", difficulty="hard", description="A shop was hit.", flag="FLAG{x}")
    start(uid)
    brief = provisioning.lab_brief(uid)
    assert (brief["briefing"]["title"], brief["briefing"]["scenario"], brief["briefing"]["difficulty"]) == (
        "Shop heist", "A shop was hit.", "hard")
    assert "FLAG{x}" not in str(brief)


def test_brief_has_no_address_until_ready_and_none_for_an_analysis_lab(backend, monkeypatch):
    uid = student("a")
    start(uid)
    lab_id = provisioning.list_live()[0]["lab_id"]
    for state, status in (("provisioning", "provisioning"), ("stopping", "down")):
        provisioning._update(lab_id, state=state)
        assert {(t["ip"], t["status"]) for t in provisioning.lab_brief(uid)["targets"]} == {(None, status)}
    provisioning._update(lab_id, state="ready", deploy_mode="analysis")
    with pytest.raises(provisioning.LabError) as error:
        provisioning.lab_brief(uid)
    assert error.value.status == 404
