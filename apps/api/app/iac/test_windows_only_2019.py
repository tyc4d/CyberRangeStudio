"""Owner decision: the ONLY deployable Windows target is Windows Server 2019 from template 80000 at the fixed
4 vCPU / 4096 MiB / 32 GiB spec. Catalogue, generation, the manifest and `up` all agree, and nothing else is
silently mapped to it. Mock-only."""
from __future__ import annotations

import pytest

from app.deploy import manager
from app.deploy.backends import pve_access
from app.iac.generator import inspect_plan
from app.iac.test_generator import WINDOWS_PLAN
from app.planner.catalogue import component_by_id, load_components
from app.planner.inventory import resolve
from app.planner.reproducibility import classify_action

GOOD = WINDOWS_PLAN["hosts"][0]


def plan_with(host_change=None, guest_change=None):
    host = {**GOOD, **(host_change or {}), "guest": {**GOOD["guest"], **(guest_change or {})}}
    return {**WINDOWS_PLAN, "hosts": [host, WINDOWS_PLAN["hosts"][1]]}


def vm_of(report):
    return {vm["host_id"]: vm for vm in report["vms"]}["dc01"]


def test_catalogue_marks_only_windows_server_2019_deployable_and_matches_the_backend_spec():
    deployable = [c["id"] for c in load_components() if c.get("os_family") == "windows" and c.get("deployable")]
    assert deployable == ["os-windows-server-2019-eval"]
    assert [c["id"] for c in load_components() if c.get("template_vmid") is not None] == deployable
    entry = component_by_id("os-windows-server-2019-eval")
    planned = {"os_family": entry["os_family"], "os_release": entry["os_release"],
               "template_vmid": entry["template_vmid"], **entry["vm_spec"]}
    assert planned == pve_access.WIN_GUEST_SPEC             # one source: catalogue == backend constants
    assert pve_access.WindowsTargetSettings(enabled=True).template_vmid == entry["template_vmid"]


def test_the_exact_2019_guest_is_deployable():
    _, report = inspect_plan(WINDOWS_PLAN, "win-ok")
    assert report["deployable"] and vm_of(report)["deployable"]
    assert vm_of(report)["guest"]["template_vmid"] == 80000


@pytest.mark.parametrize("host_change,guest_change", [
    ({"image_hint": "os-windows-server-2016-eval"}, {"os_release": "2016"}),          # other releases
    ({"image_hint": "os-windows-server-2022-eval"}, {"os_release": "2022"}),
    ({"image_hint": "os-windows-11-enterprise-eval"}, {"os_release": "11"}),
    ({"image_hint": "os-windows-legacy"}, {"os_release": "10"}),
    ({"image_hint": "windows-server-eval-vm"}, {"os_release": None}),                 # unspecified Windows Server
    ({}, {"os_release": "2022"}),                                                     # 2019 entry, other release
    ({}, {"template_vmid": 80001}),                                                   # other template
    ({}, {"template_vmid": 900000}),
    ({}, {"cpu": 1}), ({}, {"cpu": 8}), ({}, {"memory_mib": 1024}), ({}, {"memory_mib": 8192}),
    ({}, {"disk_gib": 1}), ({}, {"disk_gib": 50}),                                    # other spec
    ({"image_hint": "os-windows-server-2022-eval"}, {}),         # the 2019 spec under another catalogue entry
])
def test_generation_refuses_every_other_windows_release_template_or_spec(host_change, guest_change):
    _, report = inspect_plan(plan_with(host_change, guest_change), "win-refused")
    assert report["deployable"] is False
    vm = vm_of(report)
    assert vm["deployable"] is False and vm["deploy_backend"] is None
    assert "Only Windows Server 2019" in vm["reason"]
    assert any(b["code"] == "vm_host_not_deployable" and b.get("host") == "dc01" for b in report["blockers"])


def test_unspecified_windows_server_still_asks_which_release_and_is_not_mapped_to_2019():
    result = resolve("Windows Server")
    assert result["needs_question"] is True and result["component_id"] is None
    assert resolve("Windows Server 2019")["component_id"] == "os-windows-server-2019-eval"
    for other in ("Windows Server 2016", "Windows Server 2022", "Windows 11"):
        assert resolve(other)["component_id"] != "os-windows-server-2019-eval", other


@pytest.mark.parametrize("component", ["os-windows-server-2016-eval", "os-windows-server-2022-eval",
                                       "os-windows-11-enterprise-eval", "windows-server-eval-vm"])
def test_steps_on_other_windows_releases_stay_needs_vm_with_the_2019_only_reason(component):
    ir = {"hosts": [{"id": "h", "role": "windows server", "os": "windows"}],
          "services": [{"id": "s", "host_ref": "h", "name": "windows", "catalogue_component": component}],
          "evidence": []}
    status, reason = classify_action({"id": "a", "name": "Read the Windows OS version and hostname",
                                      "target_host_ref": "h"}, ir)
    assert status == "needs_vm" and "only windows server 2019" in reason.lower()


# ---- up: the manager refuses a manifest that is not the deployed guest, before any backend call

class Backend:
    def __init__(self):
        self.calls = []

    def up_windows_target(self, scenario_id, *, host_id, guest):
        self.calls.append(guest)
        return {"ok": True, "state": "running", "vmid": 900100, "host_id": host_id}


@pytest.fixture
def routed(monkeypatch):
    backend = Backend()
    monkeypatch.setattr(manager, "deploy_backend", lambda: "proxmox")
    monkeypatch.setattr(manager, "_proxmox_backend", lambda: backend)
    monkeypatch.setattr(manager, "record", lambda *args: {"id": 1})
    return backend


def manifest(monkeypatch, guest):
    monkeypatch.setattr(manager, "_windows_vm_hosts", lambda scenario_id: {
        "dc01": {"host_id": "dc01", "deployable": True, "deploy_backend": "proxmox-windows-target", "guest": guest}})


@pytest.mark.parametrize("change", [{"template_vmid": 80001}, {"os_release": "2022"}, {"os_release": "11"},
                                     {"os_release": None}, {"cpu": 1}, {"memory_mib": 1024}, {"disk_gib": 1}])
def test_up_refuses_a_manifest_that_is_not_windows_server_2019_at_the_fixed_spec(routed, monkeypatch, change):
    manifest(monkeypatch, {**pve_access.WIN_GUEST_SPEC, **change})
    with pytest.raises(manager.PlanError):
        manager.do_up_windows_target("scn", "dc01")
    assert routed.calls == []


def test_up_passes_the_approved_guest_to_the_backend(routed, monkeypatch):
    manifest(monkeypatch, dict(pve_access.WIN_GUEST_SPEC))
    assert manager.do_up_windows_target("scn", "dc01")["ok"]
    assert routed.calls == [pve_access.WIN_GUEST_SPEC]
