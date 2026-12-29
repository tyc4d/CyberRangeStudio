"""Live deployment stage events. No PVE, Docker or network calls."""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import config, main, net_guard
from app.deploy import events, manager
from app.deploy.backends import proxmox
from app.deploy.backends.proxmox import ProxmoxBackend, ProxmoxBackendError
from app.deploy.pve_client import PveError, PveSettings

SCENARIO = "events-scenario"
VMID = 900100
ISOLATED = {"checked": True, "isolated": True}
COMPOSE = yaml.safe_dump({
    "services": {"web": {"image": "nginx@sha256:" + "a" * 64, "networks": ["lab"]}},
    "networks": {"lab": {"internal": True, "driver_opts": proxmox._ISOLATED_BRIDGE_OPTIONS}}})


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(events, "_runs", type(events._runs)())
    monkeypatch.setattr(events, "_subscribers", {})
    monkeypatch.setattr(manager, "inventory_plan_blockers", lambda ir: [])
    monkeypatch.setattr(manager.store, "get", lambda sid: {"id": sid})


def history(scenario_id=SCENARIO):
    return [event for run in events._runs.get(scenario_id, []) for event in run.events]


def stages(scenario_id=SCENARIO):
    return [(event["stage"], event["status"]) for event in history(scenario_id) if event["type"] == "stage"]


def done(*names):
    return [(name, status) for name in names for status in ("started", "ok")]


@pytest.fixture
def pve(monkeypatch, tmp_path):
    """The real ``_up_locked`` / ``reset`` flow with every hypervisor call replaced."""
    monkeypatch.setenv("CR_DEPLOY_BACKEND", "proxmox")
    settings = PveSettings(base_url="https://192.0.2.1:8006", fingerprint="0" * 64, token_id="unit-test",
                           token_secret="unit-test", mode="live", reservation_db=str(tmp_path / "pve.db"))
    backend = ProxmoxBackend(settings, client=Mock(records=[]))
    digest = "b" * 64
    snapshot = "/api2/json/nodes/pve4-bbf/qemu/900100/snapshot"
    backend.client.request = lambda method, path, **_: {"data": (
        [{"name": "deployed"}] if path == snapshot else {"description": f"compose_sha256={digest}"})}
    ps = {"exitcode": 0, "stdout": json.dumps({"Service": "web", "State": "running", "Health": "healthy"})}
    for name, value in {
            "preflight": {"ok": True, "checks": {}}, "bridge_v1_report": {"checked": True, "ok": True},
            "_next_vmid": VMID, "_clone_worker": None, "_owned_write": None, "_wait_qga": None, "_wait_stopped": None,
            "_assert_owned": {"description": json.dumps({"compose_sha256": digest})}, "_get": {"status": "running"},
            "_training_reset_gate": None, "_guest_write": None, "_guest_exec": {"exitcode": 0},
            "isolation_report": ISOLATED, "_compose_ps": ps, "_shutdown_and_destroy_owned": None}.items():
        monkeypatch.setattr(backend, name, Mock(return_value=value))
    monkeypatch.setattr(manager, "_proxmox_backend", lambda: backend)
    monkeypatch.setattr(manager, "get_generated", lambda sid: {"compose": COMPOSE})
    monkeypatch.setattr(manager, "_backend_conflict", lambda *_: None)
    monkeypatch.setattr(manager, "_active_proxmox_deployment", lambda sid: None)
    monkeypatch.setattr(manager, "_proxmox_isolation_report", lambda *_, **__: ISOLATED)
    return backend


def test_proxmox_up_emits_every_stage_in_order(pve):
    assert manager.do_up(SCENARIO)["ok"] is True
    # This scenario has no planted exercise, so the planned "flag" stage is never reached.
    assert stages() == done(*events.STAGES[("proxmox", "up")][:-1]) and events.STAGES[("proxmox", "up")][-1] == "flag"
    first, last = history()[0], history()[-1]
    assert (first["type"], first["stages"]) == ("run_started", events.STAGES[("proxmox", "up")])
    assert (last["type"], last["ok"], last["state"]) == ("run_finished", True, "running")
    assert [event["seq"] for event in history()] == sorted(event["seq"] for event in history())


def test_compose_failure_emits_failed_then_cleanup_and_no_later_stage(pve):
    pve._guest_exec.side_effect = lambda vmid, command, **_: (
        {"exitcode": 1, "stderr": "no such image"} if "--detach" in command else {"exitcode": 0})
    assert manager.do_up(SCENARIO)["ok"] is False
    assert stages() == [*done("preflight", "vm_clone", "vm_start", "files"),
                        ("compose_up", "started"), ("compose_up", "failed"), *done("cleanup")]
    assert "no such image" in next(e["detail"] for e in history() if e.get("status") == "failed")
    assert history()[-1]["ok"] is False


def test_failed_cleanup_is_reported_as_failed(pve):
    pve._wait_qga.side_effect = PveError("agent timeout")
    pve._shutdown_and_destroy_owned.side_effect = ProxmoxBackendError("delete not confirmed")
    result = manager.do_up(SCENARIO)
    assert "recoverable_orphan" in result["deployment_record"]["details"]["result"]
    assert stages()[-3:] == [("vm_start", "failed"), ("cleanup", "started"), ("cleanup", "failed")]


def test_backend_isolation_failure_fails_the_isolation_stage(pve):
    pve.isolation_report.return_value = {"checked": True, "isolated": False}
    assert manager.do_up(SCENARIO)["ok"] is False
    assert ("isolation", "failed") in stages() and ("ready", "started") not in stages()


def test_final_isolation_failure_in_the_manager_fails_ready_and_cleans_up(pve, monkeypatch):
    monkeypatch.setattr(manager, "_proxmox_isolation_report", lambda *_, **__: {"checked": True, "isolated": False})
    monkeypatch.setattr(pve, "down", Mock(return_value={"ok": True}))
    assert manager.do_up(SCENARIO)["ok"] is False
    assert stages()[-4:] == [("ready", "started"), ("ready", "failed"), *done("cleanup")]


def test_unexpected_backend_error_fails_the_stage_in_progress(pve):
    pve._wait_qga.side_effect = RuntimeError("boom")
    assert manager.do_up(SCENARIO)["ok"] is False
    assert stages()[-1] == ("vm_start", "failed")


def test_failed_preflight_never_mentions_a_vm(pve):
    pve.preflight.return_value = {"ok": False, "error": "quota"}
    assert manager.do_up(SCENARIO)["ok"] is False
    assert stages() == [("preflight", "started"), ("preflight", "failed")]
    pve._clone_worker.assert_not_called()


def test_dry_run_does_not_claim_a_vm_was_created(pve):
    pve.settings = SimpleNamespace(mode="dry-run", reservation_db=pve.settings.reservation_db)
    assert manager.do_up(SCENARIO)["state"] == "planned"
    assert stages() == done("preflight")
    assert history()[-1]["state"] == "planned"


def test_refused_plan_is_raised_unchanged_and_reported(pve, monkeypatch):
    monkeypatch.setattr(manager, "_backend_conflict", lambda *_: "other backend active")
    with pytest.raises(manager.PlanError):
        manager.do_up(SCENARIO)
    assert stages() == [("preflight", "started"), ("preflight", "failed")]
    assert history()[-2]["detail"] == "other backend active"


def test_reset_emits_its_own_stages(pve, monkeypatch):
    monkeypatch.setattr(manager, "_active_proxmox_deployment", lambda sid: {"vmid": VMID, "host_id": "worker"})
    held = {"scenario_id": SCENARIO, "host_id": "worker", "vmid": VMID, "state": "active"}
    monkeypatch.setattr(proxmox, "_reservation", lambda *_: held)
    monkeypatch.setattr(proxmox, "_active_probe_for_worker", lambda *_: None)
    assert manager.do_reset(SCENARIO)["ok"] is True
    # This scenario has no planted exercise, so the planned "flag" stage is never reached.
    assert stages() == done(*events.STAGES[("proxmox", "reset")][:-1]) and events.STAGES[("proxmox", "reset")][-1] == "flag"
    pve._get.return_value = {"status": "stopped"}   # nothing to stop: the stage must not be claimed
    manager.do_reset(SCENARIO)
    assert "vm_stop" not in dict(stages())


def test_reset_failure_is_reported(pve):
    assert manager.do_reset(SCENARIO)["ok"] is False
    assert stages() == [("preflight", "started"), ("preflight", "failed")]


@pytest.fixture
def local(monkeypatch):
    monkeypatch.setenv("CR_DEPLOY_BACKEND", "local-docker")
    state = SimpleNamespace(up=[{"returncode": 0, "stdout": "", "stderr": ""}], live="not_created", clean=True)

    def compose(scenario_id, operation, *_, **__):
        result = state.up.pop(0)
        state.live = "running" if result["returncode"] == 0 else "partial"
        return result

    monkeypatch.setattr(manager, "isolation_preflight", lambda sid: {"ok": True, "vulnerable_hosts": []})
    monkeypatch.setattr(manager, "compose_fingerprint", lambda sid: "f")
    monkeypatch.setattr(manager, "_deployed_fingerprint", lambda sid: "f")
    monkeypatch.setattr(manager, "capacity_preflight", lambda sid: {"ok": True, "problems": []})
    monkeypatch.setattr(manager, "allocate_host_ports", lambda *_: {"P": "18080"})
    monkeypatch.setattr(manager, "_compose_command", compose)
    monkeypatch.setattr(manager, "live_containers", lambda sid: {
        "state": state.live, "containers": [] if state.live == "not_created" else [{"name": "c", "health": ""}],
        "published_ports": [], "error": None})
    monkeypatch.setattr(manager, "failure_diagnostics", lambda *_: {})
    monkeypatch.setattr(manager, "_cleanup_failed_up", lambda sid: {"clean": state.clean})
    monkeypatch.setattr(manager, "host_isolation_report", lambda sid: {"isolated": True})
    monkeypatch.setattr(manager, "get_generated", lambda sid: {"report": {}})
    return state


def test_local_up_emits_only_stages_that_exist_there(local):
    assert manager.do_up(SCENARIO)["ok"] is True
    # This scenario has no planted exercise, so the planned "flag" stage is never reached.
    assert stages() == done(*events.STAGES[("local-docker", "up")][:-1]) and events.STAGES[("local-docker", "up")][-1] == "flag"


def test_already_running_environment_claims_no_start(local):
    local.live = "running"
    assert manager.do_up(SCENARIO)["already_running"] is True
    assert stages() == done("preflight")
    assert history()[-1]["already_running"] is True


def test_local_failure_and_port_retry(local):
    local.up = [{"returncode": 1, "stdout": "", "stderr": "port is already allocated"},
                {"returncode": 0, "stdout": "", "stderr": ""}]
    assert manager.do_up(SCENARIO)["ok"] is True
    assert stages() == [*done("preflight"), ("compose_up", "started"), ("compose_up", "failed"), *done("cleanup"),
                        *done("compose_up", "isolation")]
    local.up, local.clean = [{"returncode": 1, "stdout": "", "stderr": "unhealthy"}], False
    local.live = "not_created"
    assert manager.do_up(SCENARIO)["ok"] is False
    assert stages()[-2:] == [("cleanup", "started"), ("cleanup", "failed")]


def test_events_can_never_break_a_deployment(local, monkeypatch):
    monkeypatch.setattr(events, "_publish", Mock(side_effect=RuntimeError("broken")))
    assert manager.do_up(SCENARIO)["ok"] is True


def test_calls_outside_a_run_do_nothing():
    events.stage("vm_clone")
    events.close(False)
    assert history() == []


# --- WebSocket -------------------------------------------------------------------------

URL = f"/api/deploy/{SCENARIO}/events"


def test_websocket_replays_then_streams_from_another_thread(local):
    manager.do_up(SCENARIO)
    before = history()
    with TestClient(main.app).websocket_connect(URL) as socket:
        assert socket.receive_json() == {"type": "replay", "events": before}
        local.live, local.up = "not_created", [{"returncode": 0, "stdout": "", "stderr": ""}]
        worker = threading.Thread(target=manager.do_up, args=(SCENARIO,))
        worker.start()
        live = [socket.receive_json()]
        while live[-1]["type"] != "run_finished":
            live.append(socket.receive_json())
        worker.join()
    assert live == history() and live[0]["run_id"] != before[0]["run_id"]
    assert events._subscribers == {}


def test_websocket_only_carries_its_own_scenario(local):
    with TestClient(main.app).websocket_connect(URL) as socket:
        assert socket.receive_json()["events"] == []
        manager.do_up("another-scenario")
        local.live, local.up = "not_created", [{"returncode": 0, "stdout": "", "stderr": ""}]
        manager.do_up(SCENARIO)
        assert socket.receive_json()["run_id"] == history()[0]["run_id"]


def refused(url=URL, client=("testclient", 50000), **headers):
    with pytest.raises(WebSocketDisconnect):
        with TestClient(main.app, client=client).websocket_connect(url, headers=headers):
            pass


def test_websocket_has_the_same_source_address_rule_as_rest():
    blocked = ("203.0.113.9", 50000)
    assert TestClient(main.app, client=blocked).get(f"/api/deploy/{SCENARIO}/records").status_code == 403
    refused(client=blocked)
    refused(client=("::ffff:203.0.113.9", 50000))
    for allowed in ("127.0.0.1", "192.168.1.20"):
        with TestClient(main.app, client=(allowed, 50000)).websocket_connect(URL) as socket:
            assert socket.receive_json()["type"] == "replay"


def test_websocket_refuses_pages_of_other_sites_and_bad_ids():
    refused(origin="https://evil.example")
    refused(origin="null")
    refused(origin="http://203.0.113.9")
    refused(url="/api/deploy/..%20bad/events")


@pytest.mark.parametrize("origin,host,allowed", [
    (None, "api:8077", True), ("http://localhost:5174", "0.0.0.0:8077", True),
    ("http://192.168.16.5:5174", "0.0.0.0:8077", True), ("https://range.example", "range.example", True),
    ("https://range.example.evil.test", "range.example", False), ("http://evil.test", None, False)])
def test_origin_rule(origin, host, allowed):
    assert net_guard.origin_allowed(origin, host) is allowed


def test_extra_origin_must_be_configured(monkeypatch):
    assert net_guard.origin_allowed("https://demo.example", "x") is False
    monkeypatch.setattr(config, "WS_ALLOWED_ORIGINS", ("https://demo.example",))
    assert net_guard.origin_allowed("https://demo.example", "x") is True
