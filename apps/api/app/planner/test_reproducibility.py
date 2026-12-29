"""Honest per-action fidelity for Windows/VM steps (B4 design 6)."""
from __future__ import annotations

from app.planner.reproducibility import classify_action


def _ir():
    return {
        "hosts": [{"id": "dc01", "role": "windows server", "os": "windows", "os_version": "2019"}],
        "services": [{"id": "s1", "host_ref": "dc01", "name": "windows server",
                      "catalogue_component": "os-windows-server-2019-eval"}],
        "evidence": [],
    }


def test_windows_os_step_is_reproducible_when_the_template_backs_the_host():
    status, reason = classify_action(
        {"id": "a1", "name": "Sign in to the Windows server and read the OS version",
         "target_host_ref": "dc01"}, _ir())
    assert status == "reproducible"
    assert "OS-level Windows behavior only" in reason
    assert "not any exploit" in reason          # never over-claims


def test_windows_exploit_step_stays_needs_vm_not_reproducible():
    status, _ = classify_action(
        {"id": "a2", "name": "Exploit the Windows server over SMB", "attack_technique": "T1210",
         "target_host_ref": "dc01"}, _ir())
    assert status == "needs_vm"


def test_active_directory_step_needs_vm_even_with_a_windows_template():
    status, _ = classify_action(
        {"id": "a3", "name": "Query the Active Directory domain controller and apply a GPO",
         "target_host_ref": "dc01"}, _ir())
    assert status == "needs_vm"


def test_horizon_step_is_not_reproducible():
    status, reason = classify_action(
        {"id": "a4", "name": "Provision a VMware Horizon desktop pool", "target_host_ref": "dc01"}, _ir())
    assert status == "not_reproducible"
    assert "Horizon" in reason
