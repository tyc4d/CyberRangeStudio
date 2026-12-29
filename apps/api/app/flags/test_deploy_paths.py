"""The real ProxmoxBackend fence and the instructor deploy path. PVE's HTTP transport and QGA are fakes."""
from __future__ import annotations

import json
import threading
import time
from unittest.mock import Mock

import pytest
import yaml

from app import config, store, store_auth
from app.deploy import events, manager
from app.deploy.backends import proxmox, pve_access
from app.deploy.backends.proxmox import ProxmoxBackend, ProxmoxBackendError, _placement_lock, _reservation
from app.deploy.backends.test_kali_lab import KALI, LAB, SCN, Farm, up
from app.deploy.pve_client import PROTECTED_VMIDS, PveSettings, _request_summary
from app.flags import planter, profiles, rounds
from app.flags.test_planter import FakeGuest, host, plan_with
from app.planner.topology import connections_digest

TARGET_HOST = pve_access.kali_vm_host_ids(LAB)[pve_access.ROLE_TARGET]
KALI_HOST = pve_access.kali_vm_host_ids(LAB)[pve_access.ROLE_ATTACKER]
WRITE = ["sh", "-c", planter._FILE_WRITE, "cr-flag", "CR{" + "ab" * 16 + "}"]


class FlagFarm(Farm):
    """Farm whose guests also run the planter's ``docker compose exec`` commands, per VM."""

    def __init__(self, settings):
        super().__init__(settings)
        self.guests: dict[int, FakeGuest] = {}

    def guest(self, vmid, vm, command):
        if command[:2] == ["/usr/bin/docker", "compose"] and "exec" in command:
            at = command.index("exec")
            assert command[at + 1] == "-T"
            code, out, _ = self.guests.setdefault(vmid, FakeGuest()).run(command[at + 2], command[at + 3:])
            return code, out
        return super().guest(vmid, vm, command)

    def flag_execs(self):
        return [vmid for vmid, command in self.execs if "exec" in command]


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setattr(proxmox, "_LAB_NETWORK_CHECKS", 2)
    settings = PveSettings(base_url="https://192.0.2.1:8006", fingerprint="0" * 64, token_id="t", token_secret="s",
                           mode="live", reservation_db=str(tmp_path / "r.db"), task_poll_interval=0.0,
                           pool_memory_mib=65536)
    farm = FlagFarm(settings)
    backend = ProxmoxBackend(settings, client=farm, kali=KALI)
    result = up(backend)
    assert result["ok"], result
    return backend, farm, result


def identity(result, **changes):
    return {"vmid": result["target_vmid"], "host_id": TARGET_HOST, "generation_id": result["target_generation_id"],
            "lab_host_id": LAB, "lab_nonce": result["lab_nonce"], **changes}


# ----------------------------------------------------------------------------- kali-lab: the Target VM only

def test_kali_up_returns_the_targets_own_generation_and_the_lab_nonce(lab):
    backend, _, result = lab
    with _placement_lock(backend.settings.reservation_db) as db:
        assert result["target_generation_id"] == _reservation(db, result["target_vmid"])["generation_id"]
        assert result["generation_id"] == _reservation(db, result["vmid"])["generation_id"]
        assert result["lab_nonce"] == pve_access.kali_lab(db, SCN, LAB)["lab_nonce"]
    assert result["target_generation_id"] != result["generation_id"]


def test_fence_runs_compose_exec_in_the_target_vm_only(lab):
    backend, farm, result = lab
    with backend.fenced_guest_session(SCN, **identity(result)) as run:
        assert run("web", WRITE, 30)["exitcode"] == 0
        assert run("web", ["sh", "-c", planter._FILE_READ, "cr-flag"], 30)["stdout"] == WRITE[-1] + "\n"
    assert farm.flag_execs() == [result["target_vmid"]] * 2 and list(farm.guests) == [result["target_vmid"]]
    command = next(command for _, command in farm.execs if "exec" in command)
    assert command[:2] == ["/usr/bin/docker", "compose"] and command[command.index("exec"):][:3] == ["exec", "-T", "web"]
    # The PVE request journal keeps a hash and a length of the command, never the flag.
    assert WRITE[-1] not in json.dumps(farm.records)


@pytest.mark.parametrize("change", [
    {"vmid": "kali"},                                        # the student's Kali VM is never a flag target
    {"lab_nonce": "0" * 32}, {"lab_nonce": None}, {"lab_host_id": None}, {"lab_host_id": "lab-s999"},
    {"generation_id": "0" * 32}, {"generation_id": ""}, {"generation_id": "kali"},
    {"host_id": "kali"}, {"vmid": 900000}, {"vmid": 501}, {"vmid": 900998}])
def test_fence_refuses_any_identity_that_is_not_this_labs_target_before_running_anything(lab, change):
    backend, farm, result = lab
    for key, value in change.items():
        if value == "kali":
            change = {**change, key: {"vmid": result["vmid"], "host_id": KALI_HOST,
                                      "generation_id": result["generation_id"]}[key]}
    with pytest.raises(ProxmoxBackendError):
        with backend.fenced_guest_session(SCN, **identity(result, **change)) as run:
            run("web", WRITE, 30)
    assert farm.flag_execs() == [] and farm.guests == {}
    assert 501 in PROTECTED_VMIDS


def test_fence_refuses_a_lab_whose_isolation_is_not_confirmed_or_that_is_gone(lab):
    backend, farm, result = lab
    farm.default_route.add(result["target_vmid"])            # the guest gained a default route
    with pytest.raises(ProxmoxBackendError, match="isolation"):
        with backend.fenced_guest_session(SCN, **identity(result)) as run:
            run("web", WRITE, 30)
    farm.default_route.clear()

    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"] is True
    with pytest.raises(ProxmoxBackendError):                 # no active reservation any more
        with backend.fenced_guest_session(SCN, **identity(result)) as run:
            run("web", WRITE, 30)
    assert farm.flag_execs() == []


def test_teardown_waits_for_the_fence_so_write_and_read_back_are_one_operation(lab):
    backend, farm, result = lab
    outcome = {}
    stopper = threading.Thread(target=lambda: outcome.update(backend.down_kali_lab(SCN, host_id=LAB)))
    with backend.fenced_guest_session(SCN, **identity(result)) as run:
        run("web", WRITE, 30)
        stopper.start()
        time.sleep(0.4)
        assert stopper.is_alive() and result["target_vmid"] in farm.vms        # the stop is held off
        assert run("web", ["sh", "-c", planter._FILE_READ, "cr-flag"], 30)["stdout"].strip() == WRITE[-1]
    stopper.join(30)
    assert outcome.get("ok") is True and result["target_vmid"] not in farm.vms


def test_a_kali_lab_flag_is_planted_in_the_target_and_reset_is_reported_unsupported(lab, tmp_path, monkeypatch):
    backend, farm, result = lab
    _install_planted_scenario(tmp_path, monkeypatch, SCN)
    store_auth.create_user("alice", "pw", "student")
    context = planter.LabContext(
        backend="proxmox", scenario_id=SCN, lab_id="lab-k", owner_kind="student", owner_id=1, deploy_mode="kali-lab",
        role="target", transport=backend, **identity(result))
    planted = planter.plant_lab(context)
    assert planted["state"] == "planted" and list(farm.guests) == [result["target_vmid"]]
    assert rounds.for_lab("lab-k")["reset_supported"] is False

    # The generic worker reset refuses a kali-lab VM; nothing pretends that it worked.
    with pytest.raises(ProxmoxBackendError):
        backend.reset(SCN, vmid=result["target_vmid"], host_id=TARGET_HOST)
    # The Kali VM as "target" is refused by the planter and by the backend.
    wrong = planter.plant_lab(planter.LabContext(
        backend="proxmox", scenario_id=SCN, lab_id="lab-k2", owner_kind="student", owner_id=1,
        deploy_mode="kali-lab", role="target", transport=backend,
        **identity(result, vmid=result["vmid"], host_id=KALI_HOST, generation_id=result["generation_id"])))
    assert (wrong["state"], wrong["error_code"]) == ("failed", planter.E_CONTEXT)
    assert result["vmid"] not in farm.guests


def test_pve_journal_summary_never_holds_a_flag_command():
    flag = "CR{" + "cd" * 16 + "}"
    summary = _request_summary("POST", "/api2/json/nodes/pve4-bbf/qemu/900100/agent/exec", {},
                               {"command": ["docker", "compose", "exec", "-T", "db", "psql", "-c", f"... '{flag}'"]},
                               "execute inside owned guest via QGA")
    assert flag not in json.dumps(summary) and summary["payload"]["byte_length"] > len(flag)


# ----------------------------------------------------------------------------- instructor deploy path

SCENARIO = "flag-events"
VMID = 900100
ISOLATED = {"checked": True, "isolated": True}
COMPOSE = yaml.safe_dump({
    "services": {"web": {"image": "nginx@sha256:" + "a" * 64, "networks": ["lab"]}},
    "networks": {"lab": {"internal": True, "driver_opts": proxmox._ISOLATED_BRIDGE_OPTIONS}}})


def _install_planted_scenario(tmp_path, monkeypatch, scenario_id):
    monkeypatch.setattr(store_auth, "_DB", tmp_path / "auth.db")
    monkeypatch.setattr(store, "_DB", tmp_path / "scenarios.db")
    plan = plan_with(host("web", "oss-nginx"))
    plan["approval"] = {"approved": True, "connections_digest": connections_digest(plan),
                        "placement_digest": profiles.placement_digest(plan)}
    store.create({"id": scenario_id, "name": "events", "ir_version": 1, "actions": [], "relations": [],
                  "services": [], "environment_plan": plan})
    store_auth.ensure_planted_exercise(scenario_id, title="events", objective_id=plan["scoring_objective_id"],
                                       placement_digest=profiles.placement_digest(plan))


@pytest.fixture
def pve(monkeypatch, tmp_path):
    """The real ``_up_locked`` / ``reset`` / fence flow on a real reservation database, hypervisor calls replaced."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(events, "_runs", type(events._runs)())
    monkeypatch.setattr(events, "_subscribers", {})
    monkeypatch.setattr(manager, "inventory_plan_blockers", lambda ir: [])
    _install_planted_scenario(tmp_path, monkeypatch, SCENARIO)
    monkeypatch.setenv("CR_DEPLOY_BACKEND", "proxmox")
    settings = PveSettings(base_url="https://192.0.2.1:8006", fingerprint="0" * 64, token_id="unit-test",
                           token_secret="unit-test", mode="live", reservation_db=str(tmp_path / "pve.db"))
    backend = ProxmoxBackend(settings, client=Mock(records=[]))
    digest = "b" * 64
    snapshot = f"/api2/json/nodes/pve4-bbf/qemu/{VMID}/snapshot"
    backend.client.request = lambda method, path, **_: {"data": (
        [{"name": "deployed"}] if path == snapshot else {"description": f"compose_sha256={digest}"})}
    backend.guest = FakeGuest()

    def guest_exec(vmid, command, **_):
        if "exec" in command:
            at = command.index("exec")
            code, out, err = backend.guest.run(command[at + 2], command[at + 3:])
            return {"exitcode": code, "stdout": out, "stderr": err}
        return {"exitcode": 0}

    ps = {"exitcode": 0, "stdout": json.dumps({"Service": "web", "State": "running", "Health": "healthy"})}
    for name, value in {
            "preflight": {"ok": True, "checks": {}}, "bridge_v1_report": {"checked": True, "ok": True},
            "_next_vmid": VMID, "_clone_worker": None, "_owned_write": None, "_wait_qga": None, "_wait_stopped": None,
            "_assert_owned": {"description": json.dumps({"compose_sha256": digest})}, "_get": {"status": "running"},
            "_training_reset_gate": None, "_guest_write": None, "isolation_report": ISOLATED, "_compose_ps": ps,
            "_shutdown_and_destroy_owned": None}.items():
        monkeypatch.setattr(backend, name, Mock(return_value=value))
    monkeypatch.setattr(backend, "_guest_exec", Mock(side_effect=guest_exec))
    monkeypatch.setattr(manager, "_proxmox_backend", lambda: backend)
    monkeypatch.setattr(manager, "get_generated", lambda sid: {"compose": COMPOSE})
    monkeypatch.setattr(manager, "_backend_conflict", lambda *_: None)
    monkeypatch.setattr(manager, "_proxmox_isolation_report", lambda *_, **__: ISOLATED)
    return backend


def stages():
    return [(event["stage"], event["status"]) for run in events._runs.get(SCENARIO, []) for event in run.events
            if event["type"] == "stage"]


def test_instructor_up_plants_in_the_worker_it_just_created_as_a_real_stage(pve, tmp_path):
    result = manager.do_up(SCENARIO)
    assert result["ok"] is True and result["flag"]["state"] == "planted"
    assert stages()[-4:] == [("ready", "started"), ("ready", "ok"), ("flag", "started"), ("flag", "ok")]
    (flag,) = pve.guest.planted

    details = result["deployment_record"]["details"]
    assert details["flag"] == result["flag"] and details["flag_lab_id"] == f"inst-{details['generation_id']}"
    for kept in (json.dumps(result), json.dumps(manager.records(SCENARIO)),
                 json.dumps([run.events for run in events._runs[SCENARIO]])):
        assert flag not in kept
    assert flag.encode() not in b"".join(p.read_bytes() for p in tmp_path.iterdir()
                                         if p.is_file() and p.name != "flag-keys.json")
    round_ = rounds.for_lab(details["flag_lab_id"])
    assert (round_["owner_kind"], round_["owner_id"], round_["reset_supported"]) == ("instructor", None, True)
    # An instructor round is never a student's: no student can score with it.
    store_auth.create_user("alice", "pw", "student")
    with pytest.raises(store_auth.FlagNotReady):
        store_auth.submit_flag(1, SCENARIO, flag)


def test_a_failed_read_back_leaves_the_deployment_running_with_a_failed_flag_stage(pve):
    pve.guest.fault = "wrong_value"
    result = manager.do_up(SCENARIO)
    assert (result["ok"], result["state"]) == (True, "running")
    assert (result["flag"]["state"], result["flag"]["error_code"]) == ("failed", "readback_mismatch")
    assert stages()[-2:] == [("flag", "started"), ("flag", "failed")]
    failed = [event for run in events._runs[SCENARIO] for event in run.events if event.get("status") == "failed"]
    assert failed[-1]["detail"] == "failed: readback_mismatch"
    assert events._runs[SCENARIO][-1].events[-1]["ok"] is True          # the run itself succeeded


def test_reset_plants_again_in_the_same_round_and_down_ends_it(pve):
    first = manager.do_up(SCENARIO)
    (flag,) = pve.guest.planted
    pve.guest.files.clear()                                   # the rollback: the flag is not in the snapshot

    reset = manager.do_reset(SCENARIO)
    assert reset["ok"] is True and reset["flag"]["round_id"] == first["flag"]["round_id"]
    assert reset["flag"]["state"] == "planted" and pve.guest.planted == [flag]       # same round, same flag
    assert stages()[-2:] == [("flag", "started"), ("flag", "ok")]
    assert rounds.get(first["flag"]["round_id"])["plant_count"] == 2

    pve.recover_down = Mock(return_value={"found": True, "ok": True, "state": "removed", "vmid": VMID})
    assert manager.do_down(SCENARIO)["ok"] is True
    assert rounds.get(first["flag"]["round_id"])["ended_at"] is not None


def test_a_reservation_of_another_generation_is_refused_before_any_write(pve):
    real = pve.fenced_guest_session

    def moved(scenario_id, **identity_):
        with _placement_lock(pve.settings.reservation_db) as db:        # the worker was replaced meanwhile
            db.execute("UPDATE pve_worker_reservations SET generation_id=? WHERE vmid=?", ("9" * 32, VMID))
            db.commit()
        return real(scenario_id, **identity_)

    pve.fenced_guest_session = moved
    result = manager.do_up(SCENARIO)
    assert result["ok"] is True
    assert (result["flag"]["state"], result["flag"]["error_code"]) == ("failed", planter.E_CONTEXT)
    assert pve.guest.calls == []


def test_planting_is_not_a_poc_pass_and_does_not_touch_validation(pve, tmp_path, monkeypatch):
    from app.poc import store as poc_store
    monkeypatch.setattr(poc_store, "_DB", tmp_path / "poc.db")
    result = manager.do_up(SCENARIO)
    assert result["flag"]["state"] == "planted" and result["flag"]["acquisition_verified"] is None
    assert poc_store.get_runs(SCENARIO) == [] and not (poc_store.get_chain(SCENARIO) or {}).get("objective_reached")
    assert "PASS" not in json.dumps(result["flag"])
