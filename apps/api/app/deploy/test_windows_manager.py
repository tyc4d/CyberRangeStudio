"""manager routing for windows-target deploy/teardown/health (mock-only, no PVE)."""
from __future__ import annotations

import pytest

from app.deploy import manager
from app.deploy.backends import pve_access


class FakeBackend:
    def __init__(self):
        self.calls = []

    def up_windows_target(self, scenario_id, *, host_id, guest):
        assert guest == pve_access.WIN_GUEST_SPEC
        self.calls.append(("up", scenario_id, host_id))
        return {"ok": True, "state": "running", "vmid": 900100, "host_id": host_id,
                "generation_id": "g1", "isolation": {"isolated": True, "checked": True}}

    def down_windows_target(self, scenario_id, *, host_id):
        self.calls.append(("down", scenario_id, host_id))
        return {"ok": True, "state": "removed", "host_id": host_id}

    def windows_health_by_host(self, scenario_id, *, host_id):
        self.calls.append(("health", scenario_id, host_id))
        return {"qga_reachable": True, "checks": [{"id": "vm-running", "status": "PASS"}],
                "evidence": {"os-version": "10.0.17763", "hostname": "WIN-TARGET"}}


@pytest.fixture
def routed(monkeypatch):
    backend = FakeBackend()
    recorded: list[dict] = []
    monkeypatch.setattr(manager, "deploy_backend", lambda: "proxmox")
    monkeypatch.setattr(manager, "_proxmox_backend", lambda: backend)
    monkeypatch.setattr(manager, "_windows_vm_hosts",
                        lambda scenario_id: {"dc01": {"host_id": "dc01", "deployable": True,
                                                      "deploy_backend": "proxmox-windows-target",
                                                      "guest": dict(pve_access.WIN_GUEST_SPEC)}})
    monkeypatch.setattr(manager, "_lifecycle_records", lambda scenario_id: [])
    monkeypatch.setattr(manager, "record",
                        lambda scenario_id, action, state, details: recorded.append(
                            {"action": action, "state": state, "details": details}) or {"id": len(recorded)})
    return backend, recorded


def test_up_routes_to_backend_and_records(routed):
    backend, recorded = routed
    result = manager.do_up_windows_target("scn", "dc01")
    assert result["ok"] and result["state"] == "running" and result["vmid"] == 900100
    assert ("up", "scn", "dc01") in backend.calls
    assert recorded[-1]["details"]["deploy_mode"] == "windows-target"


def test_up_refuses_a_host_not_in_the_plan(routed):
    backend, _ = routed
    with pytest.raises(manager.PlanError):
        manager.do_up_windows_target("scn", "not-a-host")
    assert backend.calls == []


def test_down_routes_and_reports_removed(routed):
    backend, recorded = routed
    result = manager.do_down_windows_target("scn", "dc01")
    assert result["ok"] and result["state"] == "removed"
    assert ("down", "scn", "dc01") in backend.calls


def test_health_routes_read_only(routed):
    backend, _ = routed
    health = manager.windows_vm_health("scn", "dc01")
    assert health["qga_reachable"] is True
    assert ("health", "scn", "dc01") in backend.calls


def test_non_proxmox_backend_is_refused(monkeypatch):
    monkeypatch.setattr(manager, "deploy_backend", lambda: "local-docker")
    with pytest.raises(manager.PlanError):
        manager.do_up_windows_target("scn", "dc01")
    assert manager.windows_vm_health("scn", "dc01")["qga_reachable"] is False


def test_windows_records_do_not_count_as_a_compose_deployment(monkeypatch):
    # A windows-target up record must not be seen by the Compose-worker deployment resolver.
    records = [{"action": "up", "state": "running",
                "details": {"backend": "proxmox", "deploy_mode": "windows-target", "vmid": 900100,
                            "host_id": "dc01"}}]
    monkeypatch.setattr(manager, "_lifecycle_records", lambda scenario_id: records)
    assert manager._active_proxmox_deployment("scn") is None


def test_down_and_health_refuse_a_host_that_is_not_a_windows_vm_of_the_scenario(routed):
    backend, _ = routed
    with pytest.raises(manager.PlanError, match="not a windows-target VM"):
        manager.do_down_windows_target("scn", "lab-s1-kali")
    assert manager.windows_vm_health("scn", "lab-s1-kali")["qga_reachable"] is False
    assert backend.calls == []


def test_down_is_still_allowed_for_a_recorded_windows_vm_after_the_plan_changed(routed, monkeypatch):
    backend, _ = routed
    monkeypatch.setattr(manager, "_windows_vm_hosts", lambda scenario_id: {})
    monkeypatch.setattr(manager, "_lifecycle_records", lambda scenario_id: [
        {"action": "up", "state": "running", "details": {"deploy_mode": "windows-target", "host_id": "dc01"}}])
    assert manager.do_down_windows_target("scn", "dc01")["ok"]
    assert ("down", "scn", "dc01") in backend.calls
