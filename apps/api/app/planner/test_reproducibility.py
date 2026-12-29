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
        {"id": "a1", "name": "Read the Windows Server OS version and hostname",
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


# ---- review M3: only OS readiness/identity is reproducible; every attack step stays needs_vm

import pytest


@pytest.mark.parametrize("action", [
    {"name": "在 Windows 利用漏洞取得系統權限"},
    {"name": "Dump Windows LSASS credentials", "attack_technique": "T1003.001"},
    {"name": "Windows CVE-2024-0001 RCE"},
    {"name": "Read Windows OS version", "attack_technique": "T1082"},          # discovery is still an attack step
    {"name": "Read Windows OS version", "attack_tactic": "discovery"},
    {"name": "Run a PowerShell payload on the Windows server"},
    {"name": "Move laterally to the Windows server over SMB"},
    {"name": "Use the Windows server"},                                         # not a readiness check
])
def test_windows_attack_or_non_readiness_steps_are_never_reproducible(action):
    status, reason = classify_action({"id": "a", "target_host_ref": "dc01", **action}, _ir())
    assert status == "needs_vm", (action, status)
    assert "not reproduced" in reason


@pytest.mark.parametrize("service_change", [{"lab_enabled": False}, {"placement": "conflict"}])
def test_readiness_step_is_not_reproducible_when_the_windows_service_is_disabled_or_in_conflict(service_change):
    ir = _ir()
    ir["services"][0].update(service_change)
    status, _ = classify_action({"id": "a", "name": "Read Windows OS version", "target_host_ref": "dc01"}, ir)
    assert status != "reproducible"


@pytest.mark.parametrize("name", ["Read the Windows OS version", "Check the hostname of the Windows server",
                                  "Windows Server boots and the guest agent answers", "確認 Windows 主機名稱"])
def test_only_os_readiness_and_identity_steps_are_reproducible(name):
    status, reason = classify_action({"id": "a", "name": name, "target_host_ref": "dc01"}, _ir())
    assert status == "reproducible" and "OS-level Windows behavior only" in reason


# ---- re-review M3: a step is reproducible only when ALL of it is OS readiness/identity

@pytest.mark.parametrize("name", [
    "Disable Windows Defender and read OS version",                  # the reviewer's failing examples
    "Stop the security service and read Windows OS version",
    "Sign in to the Windows server and read the OS version",
    "Read the Windows OS version and create a local administrator",
    "Read Windows OS version, then delete the event logs",
    "Check the hostname and open a remote desktop session",
    "Read OS version and upload a file to the Windows server",
    "Boot the Windows server from attacker media",
    "讀取 Windows 系統版本並關閉防毒",
    "確認 Windows 主機名稱後建立帳號",
])
def test_a_mixed_step_with_any_non_readiness_part_is_needs_vm(name):
    status, reason = classify_action({"id": "a", "name": name, "target_host_ref": "dc01"}, _ir())
    assert status == "needs_vm", name
    assert "not reproduced" in reason


def test_the_description_counts_as_part_of_the_step():
    status, _ = classify_action({"id": "a", "name": "Read Windows OS version",
                                 "description": "Then disable the firewall.", "target_host_ref": "dc01"}, _ir())
    assert status == "needs_vm"


# ---- review 3, M3-A: every technique/tactic field is an attack marker

@pytest.mark.parametrize("label", [
    {"attack_technique": "T1082"}, {"technique_id": "T1082"}, {"technique_id": "T1190"},
    {"attack_tactic": "discovery"}, {"tactic_id": "TA0007"},
    {"technique_ids": ["T1082"]}, {"tactic_ids": ["TA0007"]}, {"techniques": ["T1082"]}, {"tactics": ["TA0007"]},
    {"attack_techniques": [{"id": "T1082"}]}, {"attack_technique": ["T1082"]}, {"technique_id": ["T1082"]},
    {"attack_technique": "", "technique_id": "T1082"},          # conflicting: one empty, one set
    {"attack_tactic": None, "tactic_id": "TA0007"},
])
def test_a_readiness_titled_step_with_any_attack_label_is_needs_vm(label):
    status, _ = classify_action({"id": "a", "name": "Read the Windows OS version", "target_host_ref": "dc01",
                                 **label}, _ir())
    assert status == "needs_vm", label


@pytest.mark.parametrize("label", [{}, {"attack_technique": "", "technique_id": None, "tactic_id": " ",
                                        "technique_ids": [], "attack_tactic": None}])
def test_an_unlabelled_readiness_step_is_still_reproducible(label):
    status, _ = classify_action({"id": "a", "name": "Read the Windows OS version", "target_host_ref": "dc01",
                                 **label}, _ir())
    assert status == "reproducible"
