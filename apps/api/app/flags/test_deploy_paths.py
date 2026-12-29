"""The real ProxmoxBackend fence and the instructor deploy path. PVE's HTTP transport and QGA are fakes."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from app import config, store, store_auth
from app.deploy import events, manager, pve_client
from app.deploy.backends import proxmox, pve_access
from app.deploy.backends.proxmox import (FlagOperationUnresolved, ProxmoxBackend, ProxmoxBackendError,
                                         _active_flag_operation, _placement_lock, _reservation)
from app.deploy.backends.test_kali_lab import KALI, LAB, SCN, Farm, up
from app.deploy.pve_client import PROTECTED_VMIDS, PveClient, PveError, PveSettings, _request_summary
from app.flags import planter, profiles, rounds
from app.flags.test_planter import FLAG_RE, SOURCE, FakeGuest, host, plan_with, prepared
from app.planner.topology import connections_digest

TARGET_HOST = pve_access.kali_vm_host_ids(LAB)[pve_access.ROLE_TARGET]
KALI_HOST = pve_access.kali_vm_host_ids(LAB)[pve_access.ROLE_ATTACKER]
FLAG = "CR{" + "ab" * 16 + "}"
WRITE = ["sh", "-c", planter._FILE_WRITE, "cr-flag", "101"]
READ = ["sh", "-c", planter._FILE_READ, "cr-flag", "101"]


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


class FlagFarm(Farm):
    """Farm whose guests also answer the planter's guest commands, per VM.

    ``hang``: the next flag command never reports an exit (PVE stops answering for its pid).
    ``alive``: operation markers of processes that still run in a guest (what the process scan finds).
    ``cut``: QGA marks output as truncated. ``no_pid``: the next flag command gets a reply without a pid.
    ``before_write``: runs right before a flag command's last ownership read (a change in that instant)."""

    def __init__(self, settings):
        super().__init__(settings)
        self.guests: dict[int, FakeGuest] = {}
        self.stdin: str | None = None
        self.hang, self.cut, self.no_pid, self.scan_fails = False, False, False, False
        self.hung: set[int] = set()
        self.alive: set[str] = set()
        self.flag_pids: set[int] = set()
        self.scan_says = "gone 57\n"
        self.still_running: set[int] = set()
        self.status_patch: dict[str, object] = {}
        self.before_write = None
        self.exit_codes: dict[int, int] = {}

    def is_flag_command(self, command):
        return command[:1] == ["/usr/bin/timeout"] and "exec" in command

    def request_owned(self, method, path, *, data=None, **kwargs):
        if path.endswith("/agent/exec") and self.is_flag_command((data or {}).get("command", [])) and self.before_write:
            hook, self.before_write = self.before_write, None
            hook()
        return super().request_owned(method, path, data=data, **kwargs)

    def answer(self, method, path, params, data, record):
        flag_command = path.endswith("/agent/exec") and self.is_flag_command(data["command"])
        if path.endswith("/agent/exec"):
            self.stdin = data.get("input-data")
        if path.endswith("/agent/exec-status") and int(params["pid"]) in self.hung:
            raise PveError("PVE request failed: timed out")
        result = super().answer(method, path, params, data, record)
        if flag_command and self.no_pid:
            self.no_pid = False
            return {}
        if flag_command:
            self.flag_pids.add(result["pid"])
        if flag_command and self.hang:
            self.hang = False
            self.hung.add(result["pid"])
            self.alive.add(data["command"][data["command"].index("-e") + 1].split("=", 1)[1])
        if path.endswith("/agent/exec-status"):
            if int(params["pid"]) in self.still_running:
                return {"exited": 0}
            if int(params["pid"]) in self.flag_pids:
                result.update(self.status_patch)
            if self.cut and int(params["pid"]) in self.flag_pids:
                result["out-truncated"] = True
            if int(params["pid"]) in self.exit_codes:
                result["exitcode"] = self.exit_codes[int(params["pid"])]
        return result

    def guest(self, vmid, vm, command):
        guest = self.guests.get(vmid) or FakeGuest()          # a guest is only recorded once a flag command ran in it
        if command[:1] == ["/usr/bin/sha256sum"]:
            return 0, hashlib.sha256(vm["files"][command[1]].encode()).hexdigest() + "  " + command[1] + "\n"
        if command[:2] == ["/usr/bin/docker", "compose"] and command[-3:-1] == ["ps", "-q"]:
            return 0, guest.container_id(command[-1]) + "\n"
        if command[:2] == ["/usr/bin/docker", "inspect"]:
            service = next((name for name in ("web", "api", "db", "attacker", "portal", "composed_pii_db")
                            if guest.container_id(name) == command[-1]), None)
            project = json.loads(vm["config"]["description"])["scenario_id"]
            return (0, f"cr-demo-{project}|{service}|true\n") if service else (1, "")
        if command[:3] == ["/bin/sh", "-c", proxmox._FLAG_PROCESS_SCAN]:
            if self.scan_fails:
                return 1, ""
            return 0, ("alive\n" if command[4] + command[5] in self.alive else self.scan_says)
        if self.is_flag_command(command):
            assert command[1] == "-k" and command[4:8] == ["/usr/bin/docker", "exec", "-i", "-e"], command[:8]
            assert command[8].startswith("CR_FLAG_OP=")
            service = next(name for name in ("web", "api", "db", "attacker", "portal", "composed_pii_db")
                           if guest.container_id(name) == command[9])
            code, out, _ = self.guests.setdefault(vmid, guest).run(service, command[10:], self.stdin)
            return code, out
        return super().guest(vmid, vm, command)

    def flag_execs(self):
        return [vmid for vmid, command in self.execs if self.is_flag_command(command)]


def settings_for(tmp_path):
    return PveSettings(base_url="https://192.0.2.1:8006", fingerprint="0" * 64, token_id="t", token_secret="s",
                       mode="live", reservation_db=str(tmp_path / "r.db"), task_poll_interval=0.0,
                       pool_memory_mib=65536)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setattr(proxmox, "_LAB_NETWORK_CHECKS", 2)
    settings = settings_for(tmp_path)
    farm = FlagFarm(settings)
    backend = ProxmoxBackend(settings, client=farm, kali=KALI)
    result = up(backend)
    assert result["ok"], result
    return backend, farm, result


def identity(result, **changes):
    return {"vmid": result["target_vmid"], "host_id": TARGET_HOST, "generation_id": result["target_generation_id"],
            "role": "target", "nonce_sha256": sha(result["lab_nonce"]), "compose_sha256": result["compose_sha256"],
            "lab_host_id": LAB, **changes}


def describe(farm, vmid, **changes):
    """Rewrite fields of a VM's description in the fake farm (what an attacker of the farm could do)."""
    config_ = farm.vms[vmid]["config"]
    config_["description"] = json.dumps({**json.loads(config_["description"]), **changes})


# ----------------------------------------------------------------------------- kali-lab: the Target VM only

def test_kali_up_returns_the_targets_own_generation_and_the_lab_nonce(lab):
    backend, _, result = lab
    with _placement_lock(backend.settings.reservation_db) as db:
        assert result["target_generation_id"] == _reservation(db, result["target_vmid"])["generation_id"]
        assert result["generation_id"] == _reservation(db, result["vmid"])["generation_id"]
        assert result["lab_nonce"] == pve_access.kali_lab(db, SCN, LAB)["lab_nonce"]
    assert result["target_generation_id"] != result["generation_id"]


def test_fence_runs_compose_exec_in_the_target_vm_only_and_the_flag_travels_on_stdin(lab):
    backend, farm, result = lab
    with backend.fenced_guest_session(SCN, **identity(result)) as guest:
        assert guest.container_id("web") == hashlib.sha256(b"web").hexdigest()
        assert guest.run("web", WRITE, 30, input_data=FLAG)["exitcode"] == 0
        answer = guest.run("web", READ, 30)
        assert (answer["stdout"], answer["truncated"]) == (FLAG + "\n", False)
    assert farm.flag_execs() == [result["target_vmid"]] * 2 and list(farm.guests) == [result["target_vmid"]]
    command = next(command for _, command in farm.execs if farm.is_flag_command(command))
    assert command[:4] == ["/usr/bin/timeout", "-k", "5", "30"]            # a time limit on the client in the guest
    # One container, by its id, with the operation's marker in the command's environment.
    assert command[4:8] == ["/usr/bin/docker", "exec", "-i", "-e"] and command[8].startswith("CR_FLAG_OP=")
    assert command[9] == farm.guests[result["target_vmid"]].container_id("web")
    # No command line holds the flag, and the PVE request journal keeps a hash and a length only.
    assert FLAG not in json.dumps(farm.execs) and FLAG not in json.dumps(farm.records)
    assert _active_flag_operation(backend.settings.reservation_db, result["target_vmid"]) is None


@pytest.mark.parametrize("change", [
    {"vmid": "kali"},                                        # the student's Kali VM is never a flag target
    {"nonce_sha256": "0" * 64}, {"nonce_sha256": ""}, {"nonce_sha256": "raw-nonce"},
    {"compose_sha256": "0" * 64}, {"compose_sha256": ""},
    {"lab_host_id": None}, {"lab_host_id": "lab-s999"}, {"role": "worker"}, {"role": "attacker"},
    {"generation_id": "0" * 32}, {"generation_id": ""}, {"generation_id": "kali"},
    {"host_id": "kali"}, {"vmid": 900000}, {"vmid": 501}, {"vmid": 900998}])
def test_fence_refuses_any_identity_that_is_not_this_labs_target_before_running_anything(lab, change):
    backend, farm, result = lab
    for key, value in change.items():
        if value == "kali":
            change = {**change, key: {"vmid": result["vmid"], "host_id": KALI_HOST,
                                      "generation_id": result["generation_id"]}[key]}
    if change.get("nonce_sha256") == "raw-nonce":
        change = {"nonce_sha256": result["lab_nonce"]}        # the nonce itself instead of its digest
    with pytest.raises(ProxmoxBackendError):
        with backend.fenced_guest_session(SCN, **identity(result, **change)) as guest:
            guest.run("web", WRITE, 30, input_data=FLAG)
    assert farm.flag_execs() == [] and farm.guests == {}
    assert 501 in PROTECTED_VMIDS


def test_fence_proves_the_identity_again_before_every_command(lab):
    """The lab changes between the write and the read-back: the read-back is refused, not sent."""
    backend, farm, result = lab
    for change in ({"lab_nonce": "f" * 32}, {"compose_sha256": "f" * 64}, {"scenario_id": "someone-else"}):
        original = farm.vms[result["target_vmid"]]["config"]["description"]
        with pytest.raises(ProxmoxBackendError):
            with backend.fenced_guest_session(SCN, **identity(result)) as guest:
                assert guest.run("web", WRITE, 30, input_data=FLAG)["exitcode"] == 0
                sent = len(farm.flag_execs())
                describe(farm, result["target_vmid"], **change)
                guest.run("web", READ, 30)
        assert len(farm.flag_execs()) == sent, change
        farm.vms[result["target_vmid"]]["config"]["description"] = original


def test_fence_refuses_a_lab_whose_isolation_is_not_confirmed_or_that_is_gone(lab):
    backend, farm, result = lab
    farm.default_route.add(result["target_vmid"])            # the guest gained a default route
    with pytest.raises(ProxmoxBackendError, match="isolation"):
        with backend.fenced_guest_session(SCN, **identity(result)) as guest:
            guest.run("web", WRITE, 30, input_data=FLAG)
    farm.default_route.clear()

    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"] is True
    with pytest.raises(ProxmoxBackendError):                 # no active reservation any more
        with backend.fenced_guest_session(SCN, **identity(result)) as guest:
            guest.run("web", WRITE, 30, input_data=FLAG)
    assert farm.flag_execs() == []


def test_teardown_waits_for_the_fence_so_write_and_read_back_are_one_operation(lab):
    backend, farm, result = lab
    outcome = {}
    stopper = threading.Thread(target=lambda: outcome.update(backend.down_kali_lab(SCN, host_id=LAB)))
    with backend.fenced_guest_session(SCN, **identity(result)) as guest:
        guest.run("web", WRITE, 30, input_data=FLAG)
        stopper.start()
        time.sleep(0.4)
        assert stopper.is_alive() and result["target_vmid"] in farm.vms        # the stop is held off
        assert guest.run("web", READ, 30)["stdout"].strip() == FLAG
    stopper.join(30)
    assert outcome.get("ok") is True and result["target_vmid"] not in farm.vms


def kali_context(backend, result, lab_id="lab-k", **changes):
    return planter.LabContext(
        backend="proxmox", scenario_id=SCN, lab_id=lab_id, owner_kind="student", owner_id=1, deploy_mode="kali-lab",
        transport=backend, services=frozenset({"web", "attacker"}), ir_version=1, compose_source_sha256=SOURCE,
        **identity(result, **changes))


def test_a_kali_lab_flag_is_planted_in_the_target_and_reset_is_reported_unsupported(lab, tmp_path, monkeypatch):
    backend, farm, result = lab
    install_planted_scenario(tmp_path, monkeypatch, SCN)
    planted = planter.plant_lab(kali_context(backend, result), prepared(SCN))
    assert planted["state"] == "planted" and list(farm.guests) == [result["target_vmid"]]
    assert rounds.for_lab("lab-k")["reset_supported"] is False

    # The generic worker reset refuses a kali-lab VM; nothing pretends that it worked.
    with pytest.raises(ProxmoxBackendError):
        backend.reset(SCN, vmid=result["target_vmid"], host_id=TARGET_HOST)
    # The Kali VM as "target" is refused by the backend; nothing is written into it.
    wrong = planter.plant_lab(
        kali_context(backend, result, "lab-k2", vmid=result["vmid"], host_id=KALI_HOST,
                     generation_id=result["generation_id"]), prepared(SCN))
    assert (wrong["state"], wrong["error_code"]) == ("failed", planter.E_CONTEXT)
    assert result["vmid"] not in farm.guests


# ----------------------------------------------------------------------------- critical 2: unfinished commands

def hung_lab(lab, tmp_path, monkeypatch):
    """A kali-lab whose flag write was sent and never answered. Returns (backend, farm, result, operation)."""
    backend, farm, result = lab
    install_planted_scenario(tmp_path, monkeypatch, SCN)
    farm.hang = True
    unknown = planter.plant_lab(kali_context(backend, result), prepared(SCN))
    assert (unknown["state"], unknown["placement_verified"]) == ("unknown", False)
    operation = _active_flag_operation(backend.settings.reservation_db, result["target_vmid"])
    assert operation["state"] == "uncertain" and operation["pid"] in farm.hung
    return backend, farm, result, operation


def lab_is_untouched(backend, farm, result):
    with _placement_lock(backend.settings.reservation_db) as db:
        return (result["vmid"] in farm.vms and result["target_vmid"] in farm.vms
                and _reservation(db, result["vmid"]) is not None and _reservation(db, result["target_vmid"]) is not None
                and pve_access.kali_lab(db, SCN, LAB)["state"] == "active")


def test_an_unfinished_command_blocks_every_way_to_reuse_or_remove_the_lab(lab, tmp_path, monkeypatch):
    backend, farm, result, _ = hung_lab(lab, tmp_path, monkeypatch)
    target, writes = result["target_vmid"], len(farm.flag_execs())

    again = planter.replant_lab("lab-k", transport=backend)   # no retry
    assert (again["state"], again["error_code"]) == ("unknown", planter.E_UNRESOLVED)
    with pytest.raises(FlagOperationUnresolved):               # no new session
        with backend.fenced_guest_session(SCN, **identity(result)):
            pass
    stopped = backend.down_kali_lab(SCN, host_id=LAB)         # no teardown: BOTH VMs, the lab and its subnet stay
    assert stopped["ok"] is False and "flag operation" in json.dumps(stopped)
    assert lab_is_untouched(backend, farm, result)
    with pytest.raises(ProxmoxBackendError, match="flag operation"):       # no single-VM teardown
        backend.down(SCN, vmid=target, host_id=TARGET_HOST)
    assert backend.recover_down(SCN, host_id=TARGET_HOST)["ok"] is False
    with pytest.raises(ProxmoxBackendError, match="flag operation"):       # nor the path every reaper ends in
        backend._shutdown_and_destroy_owned(target, SCN, TARGET_HOST, creation_nonce="any")
    with pytest.raises(ProxmoxBackendError):                   # no reset
        backend.reset(SCN, vmid=target, host_id=TARGET_HOST)
    assert len(farm.flag_execs()) == writes and lab_is_untouched(backend, farm, result)

    # A new API process sees the same block (the record is on disk).
    reborn = ProxmoxBackend(backend.settings, client=farm, kali=KALI)
    assert reborn.down_kali_lab(SCN, host_id=LAB)["ok"] is False and lab_is_untouched(reborn, farm, result)


def test_time_alone_never_releases_an_operation(lab, tmp_path, monkeypatch):
    """The reply to the command was lost (no pid), or its status can never be read again. A day later the
    lab is still blocked: waiting proves nothing."""
    backend, farm, result = lab
    install_planted_scenario(tmp_path, monkeypatch, SCN)
    farm.no_pid, farm.scan_fails = True, True                 # the reply had no pid; the guest cannot be asked
    outcome = planter.plant_lab(kali_context(backend, result), prepared(SCN))
    assert (outcome["state"], outcome["placement_verified"]) == ("unknown", False)
    operation = _active_flag_operation(backend.settings.reservation_db, result["target_vmid"])
    assert operation["state"] == "uncertain" and operation["pid"] is None

    real_time = time.time
    monkeypatch.setattr(time, "time", lambda: real_time() + 86400)
    assert backend.resolve_flag_operation(result["target_vmid"]) is not None
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"] is False and lab_is_untouched(backend, farm, result)


def test_a_command_ended_by_the_time_limit_or_by_a_signal_is_not_finished(lab, tmp_path, monkeypatch):
    """The wrapper returned 124: the docker client was stopped, the work in the container may go on."""
    backend, farm, result = lab
    install_planted_scenario(tmp_path, monkeypatch, SCN)
    real = farm.answer

    def limit_hit(method, path, params, data, record):
        answer = real(method, path, params, data, record)
        if path.endswith("/agent/exec") and farm.is_flag_command(data["command"]):
            farm.exit_codes[answer["pid"]] = 124
            farm.alive.add(data["command"][8].split("=", 1)[1])
        return answer

    farm.answer = limit_hit
    outcome = planter.plant_lab(kali_context(backend, result), prepared(SCN))
    assert (outcome["state"], outcome["error_code"]) == ("unknown", planter.E_TIMEOUT)
    assert _active_flag_operation(backend.settings.reservation_db, result["target_vmid"])["state"] == "uncertain"
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"] is False and lab_is_untouched(backend, farm, result)


def test_an_operation_is_released_only_by_positive_proof_from_its_own_vm(lab, tmp_path, monkeypatch):
    backend, farm, result, operation = hung_lab(lab, tmp_path, monkeypatch)
    target, pid = result["target_vmid"], operation["pid"]

    def blocked():
        with _placement_lock(backend.settings.reservation_db) as db:
            return backend.resolve_flag_operation(target, db) is not None

    assert blocked()                                           # the status cannot be read at all
    farm.hung.clear()
    farm.alive.clear()
    farm.still_running.add(pid)                               # QGA: not exited. An empty scan changes nothing.
    assert blocked()
    farm.still_running.clear()
    farm.alive.add(operation["operation_id"])                 # exited, but a process still carries the marker
    assert blocked()
    farm.alive.clear()
    for answer in ("gone\n", "gone 0\n", "unreadable\n", "", "gone 57\nalive\n"):       # no countable "gone"
        farm.scan_says = answer
        assert blocked(), answer
    farm.scan_says = "gone 57\n"
    farm.scan_fails = True
    assert blocked()
    farm.scan_fails = False
    for patch in ({"exited": "1"}, {"exited": "0"}, {"exitcode": 124}, {"exitcode": "0"}, {"signal": 9}):
        farm.status_patch = patch                             # a status that is not a clean, well-formed exit
        assert blocked(), patch
    farm.status_patch = {}
    assert backend.resolve_flag_operation(target) is not None  # without the reservation lock nothing is judged

    # Everything is in order, but the VM behind the VMID is another one: no release.
    original = farm.vms[target]["config"]["description"]
    for change in ({"lab_nonce": "f" * 32}, {"creation_nonce": "0" * 12}, {"lab_role": "attacker"}):
        describe(farm, target, **change)
        assert blocked(), change
        farm.vms[target]["config"]["description"] = original

    assert not blocked()
    rows = proxmox._flag_operation_rows(backend.settings.reservation_db, "operation_id=?", (operation["operation_id"],))
    assert (rows[0]["state"], rows[0]["resolution"]) == ("done", "process_exited_and_no_marker")
    assert planter.replant_lab("lab-k", transport=backend)["state"] == "planted"
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"] is True and target not in farm.vms


def test_a_command_whose_reply_was_lost_is_never_proven_finished_by_an_empty_scan(lab, tmp_path, monkeypatch):
    """The POST went out and no pid came back: the command may still be on its way. Finding no marker now
    proves nothing; when the command arrives later, the lab must still be blocked."""
    backend, farm, result = lab
    install_planted_scenario(tmp_path, monkeypatch, SCN)
    farm.no_pid = True
    assert planter.plant_lab(kali_context(backend, result), prepared(SCN))["state"] == "unknown"
    target = result["target_vmid"]
    with _placement_lock(backend.settings.reservation_db) as db:
        assert backend.resolve_flag_operation(target, db) is not None      # scan says "gone 57": still blocked
    assert backend.recover_flag_operation(_active_flag_operation(backend.settings.reservation_db, target)[
        "operation_id"])["reason"] == "no_proof"
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"] is False and lab_is_untouched(backend, farm, result)


def test_operator_recovery_releases_on_proof_or_after_a_proven_teardown_and_never_otherwise(lab, tmp_path,
                                                                                         monkeypatch):
    backend, farm, result, operation = hung_lab(lab, tmp_path, monkeypatch)
    target, op_id = result["target_vmid"], operation["operation_id"]
    farm.scan_fails = True                                    # nothing in the guest can be proven any more
    assert [o["operation_id"] for o in backend.unresolved_flag_operations()] == [op_id]

    refused = backend.recover_flag_operation(op_id)           # no proof, no teardown asked: nothing happens
    assert (refused["released"], refused["removed"], refused["reason"]) == (False, False, "no_proof")
    assert lab_is_untouched(backend, farm, result)
    assert backend.recover_flag_operation("0" * 32) == {"found": False, "released": False}

    real_destroy = backend._shutdown_and_destroy_owned

    def target_will_not_stop(vmid, *args, **kwargs):          # the teardown itself cannot be confirmed
        if vmid == target:
            raise ProxmoxBackendError("owned worker did not stop")
        return real_destroy(vmid, *args, **kwargs)

    monkeypatch.setattr(backend, "_shutdown_and_destroy_owned", target_will_not_stop)
    stuck = backend.recover_flag_operation(op_id, destroy=True)
    assert (stuck["released"], stuck["reason"]) == (False, "removal_not_confirmed")
    assert _active_flag_operation(backend.settings.reservation_db, target) is not None and target in farm.vms
    assert backend._flag_teardown_authorized == {}            # the permission never outlives the one call

    monkeypatch.setattr(backend, "_shutdown_and_destroy_owned", real_destroy)
    done = backend.recover_flag_operation(op_id, destroy=True)
    assert (done["released"], done["removed"], done["proof"]) == (True, True, "own_vm_destroyed")
    assert target not in farm.vms and result["vmid"] not in farm.vms
    with _placement_lock(backend.settings.reservation_db) as db:           # capacity and the subnet are free again
        assert proxmox._reservations(db) == [] and pve_access.kali_labs(db) == []
    assert backend.unresolved_flag_operations() == []


# ----------------------------------------------------------------------------- high 6 / high 4: transport

def test_output_that_qga_cut_off_is_reported_and_never_counts_as_a_read_back(lab, tmp_path, monkeypatch):
    backend, farm, result = lab
    install_planted_scenario(tmp_path, monkeypatch, SCN)
    farm.cut = True
    with backend.fenced_guest_session(SCN, **identity(result)) as guest:
        guest.run("web", WRITE, 30, input_data=FLAG)
        assert guest.run("web", READ, 30)["truncated"] is True
    farm.guests.clear()
    outcome = planter.plant_lab(kali_context(backend, result), prepared(SCN))
    assert (outcome["state"], outcome["placement_verified"], outcome["error_code"]) == (
        "failed", False, planter.E_TRUNCATED)


def test_pve_journal_and_errors_never_hold_a_flag(tmp_path, monkeypatch):
    summary = _request_summary("POST", "/api2/json/nodes/pve4-bbf/qemu/900100/agent/exec", {},
                               {"command": ["docker", "compose", "exec", "-T", "db", "psql"], "input-data": FLAG},
                               "execute inside owned guest via QGA")
    assert FLAG not in json.dumps(summary) and summary["payload"]["byte_length"] > len(FLAG)

    # A real HTTP error path: PVE answers 500 and echoes guest output that holds a flag.
    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return SimpleNamespace(status=500, read=lambda limit: f'{{"errors":"agent said {FLAG} then died"}}'.encode())

        def close(self):
            pass

    monkeypatch.setattr(pve_client, "_PinnedHTTPSConnection", Connection)
    # The connection class is replaced above: nothing is contacted.
    client = PveClient(PveSettings(base_url="https://192.168.16.214:8006", fingerprint=pve_client.APPROVED_FINGERPRINT,
                                   token_id="t", token_secret="s", mode="probe",
                                   reservation_db=str(tmp_path / "r.db")))
    with pytest.raises(PveError) as failure:
        client.request("GET", "/api2/json/nodes/pve4-bbf/qemu/900100/agent/exec-status", params={"pid": 7})
    assert FLAG not in str(failure.value) and FLAG not in json.dumps(client.records)
    assert "HTTP 500" in client.records[-1]["error"] and "REDACTED" in client.records[-1]["error"]
    assert FLAG not in str(pve_client.redact({"detail": [f"x {FLAG}", FLAG[:20]]}))


# ----------------------------------------------------------------------------- instructor deploy path

SCENARIO = "flag-events"
VMID = 900100
ISOLATED = {"checked": True, "isolated": True}
COMPOSE = yaml.safe_dump({
    "services": {"web": {"image": "nginx@sha256:" + "a" * 64, "networks": ["lab"]}},
    "networks": {"lab": {"internal": True, "driver_opts": proxmox._ISOLATED_BRIDGE_OPTIONS}}})


def install_planted_scenario(tmp_path, monkeypatch, scenario_id, plan=None):
    """An approved plan with a file placement on ``web``, approved by an instructor, with its planted exercise."""
    monkeypatch.setattr(store_auth, "_DB", tmp_path / "auth.db")
    monkeypatch.setattr(store, "_DB", tmp_path / "scenarios.db")
    monkeypatch.setattr(rounds, "live_lab_id", lambda student_id: None)
    plan = plan or plan_with(host("web", "oss-nginx"))
    plan["approval"] = {"approved": True, "connections_digest": connections_digest(plan),
                        "placement_digest": profiles.placement_digest(plan)}
    ir = {"id": scenario_id, "name": "events", "ir_version": 1, "actions": [], "relations": [],
          "services": [], "environment_plan": plan}
    if store.get(scenario_id) is None:
        store.create(ir)
    else:
        store.update(scenario_id, ir, note="test")
    store_auth.record_flag_approval(scenario_id, placement_digest=profiles.placement_digest(plan),
                                    connections_digest=connections_digest(plan), ir_version=1, approved_by=1)
    store_auth.ensure_planted_exercise(scenario_id, title="events", objective_id=plan["scoring_objective_id"],
                                       placement_digest=profiles.placement_digest(plan),
                                       objective_kind="capture_artifact")


@pytest.fixture
def pve(monkeypatch, tmp_path):
    """The real ``_up_locked`` / ``reset`` / fence flow on a real reservation database, hypervisor calls replaced.

    The VM "description" is built from the durable reservation, so the worker's creation nonce is the real
    one; ``pve.describe`` lets a test change what the live VM claims."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(events, "_runs", type(events._runs)())
    monkeypatch.setattr(events, "_subscribers", {})
    monkeypatch.setattr(manager, "inventory_plan_blockers", lambda ir: [])
    install_planted_scenario(tmp_path, monkeypatch, SCENARIO)
    monkeypatch.setenv("CR_DEPLOY_BACKEND", "proxmox")
    settings = PveSettings(base_url="https://192.0.2.1:8006", fingerprint="0" * 64, token_id="unit-test",
                           token_secret="unit-test", mode="live", reservation_db=str(tmp_path / "pve.db"))
    backend = ProxmoxBackend(settings, client=Mock(records=[]))
    backend.guest, backend.describe, backend.exited, backend.hang = FakeGuest(), {}, False, False
    backend.alive, backend.held_compose = False, None
    digest = hashlib.sha256(proxmox._normalize_compose(COMPOSE, SCENARIO)[0].encode()).hexdigest()

    durable = {}
    real_persist = proxmox._persist_reservation

    def persist(connection, **fields):
        if fields.get("recovery_identity"):
            durable["nonce"] = fields["recovery_identity"]["creation_nonce"]
        return real_persist(connection, **fields)

    monkeypatch.setattr(proxmox, "_persist_reservation", persist)

    def description():
        return {"description": json.dumps({"compose_sha256": digest, "creation_nonce": durable.get("nonce"),
                                           **backend.describe})}

    snapshot = f"/api2/json/nodes/pve4-bbf/qemu/{VMID}/snapshot"
    backend.client.request = lambda method, path, **_: {"data": (
        [{"name": "deployed"}] if path == snapshot else
        {"exited": 1, "exitcode": 0} if path.endswith("exec-status") and backend.exited else
        {"exited": 0} if path.endswith("exec-status") else
        {"description": f"compose_sha256={digest}"})}

    def guest_exec(vmid, command, input_data=None, on_pid=None, **_):
        quiet = {"exitcode": 0, "stderr": "", "truncated": False, "finished": True, "signalled": False}
        if command[:1] == ["/usr/bin/sha256sum"]:
            return {**quiet, "stdout": f"{backend.held_compose or digest}  {command[1]}\n"}
        if command[:2] == ["/usr/bin/docker", "compose"] and command[-3:-1] == ["ps", "-q"]:
            return {**quiet, "stdout": backend.guest.container_id(command[-1]) + "\n"}
        if command[:2] == ["/usr/bin/docker", "inspect"]:
            return {**quiet, "stdout": f"cr-demo-{SCENARIO}|web|true\n"}
        if command[:3] == ["/bin/sh", "-c", proxmox._FLAG_PROCESS_SCAN]:
            return {**quiet, "stdout": "alive\n" if backend.alive else "gone 41\n"}
        if command[:1] != ["/usr/bin/timeout"]:
            return {"exitcode": 0}
        if backend.hang:
            backend.hang, backend.alive = False, True
            if on_pid is not None:
                on_pid(4242)
            raise ProxmoxBackendError("guest process exceeded timeout")
        if on_pid is not None:
            on_pid(4242)
        code, out, err = backend.guest.run("web", command[10:], input_data)
        return {"exitcode": code, "stdout": out, "stderr": err, "truncated": False, "finished": True,
                "signalled": False}

    ps = {"exitcode": 0, "stdout": json.dumps({"Service": "web", "State": "running", "Health": "healthy"})}
    for name, value in {
            "preflight": {"ok": True, "checks": {"template_source": {
                "source_sha256": "a" * 64, "source_commit": "c", "host_id": "h"}}},
            "bridge_v1_report": {"checked": True, "ok": True},
            "_next_vmid": VMID, "_clone_worker": None, "_owned_write": None, "_wait_qga": None, "_wait_stopped": None,
            "_get": {"status": "running"}, "_training_reset_gate": None, "_guest_write": None,
            "isolation_report": ISOLATED, "_compose_ps": ps, "_shutdown_and_destroy_owned": None,
            "_verify_worker_absent": None}.items():
        monkeypatch.setattr(backend, name, Mock(return_value=value))
    monkeypatch.setattr(backend, "_assert_owned", Mock(side_effect=lambda *a, **k: description()))
    monkeypatch.setattr(backend, "_guest_exec", Mock(side_effect=guest_exec))
    monkeypatch.setattr(manager, "_proxmox_backend", lambda: backend)
    monkeypatch.setattr(manager, "get_generated", lambda sid: {"compose": COMPOSE})
    monkeypatch.setattr(manager, "_backend_conflict", lambda *_: None)
    monkeypatch.setattr(manager, "_proxmox_isolation_report", lambda *_, **__: ISOLATED)
    return backend


def stages():
    return [(event["stage"], event["status"]) for run in events._runs.get(SCENARIO, []) for event in run.events
            if event["type"] == "stage"]


def flag_commands(backend):
    return [call.args[1] for call in backend._guest_exec.call_args_list
            if call.args[1][:1] == ["/usr/bin/timeout"] and "exec" in call.args[1]]


def expected_identities(backend):
    """What each flag command carried into the backend's last ownership read."""
    return [call.kwargs.get("expected_description") for call in backend._guest_exec.call_args_list
            if call.args[1][:1] == ["/usr/bin/timeout"]]


def everything_kept(tmp_path, *extra):
    disk = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and p.name != "flag-keys.json")
    return disk + json.dumps(extra, default=str).encode()


def test_instructor_up_plants_in_the_worker_it_just_created_as_a_real_stage(pve, tmp_path):
    result = manager.do_up(SCENARIO)
    assert result["ok"] is True and result["flag"]["state"] == "planted"
    assert stages()[-4:] == [("ready", "started"), ("ready", "ok"), ("flag", "started"), ("flag", "ok")]
    (flag,) = pve.guest.planted

    details = result["deployment_record"]["details"]
    assert details["flag"] == result["flag"] and details["flag_lab_id"] == f"inst-{details['generation_id']}"
    kept = everything_kept(tmp_path, result, manager.records(SCENARIO), [run.events for run in events._runs[SCENARIO]],
                           [call.args for call in pve._guest_exec.call_args_list])
    assert flag.encode() not in kept
    # Neither the worker's nonce nor its digest is recorded outside the flag round itself.
    record_text = json.dumps([result, manager.records(SCENARIO)])
    assert "creation_nonce" not in record_text
    round_ = rounds.for_lab(details["flag_lab_id"])
    assert (round_["owner_kind"], round_["owner_id"], round_["reset_supported"]) == ("instructor", None, True)
    # An instructor round is never a student's: no student can score with it.
    store_auth.create_user("alice", "pw", "student")
    with pytest.raises(store_auth.FlagNotReady):
        store_auth.submit_flag(1, SCENARIO, flag)


def test_zero_nic_worker_with_another_creation_nonce_gets_no_flag_command_at_all(pve):
    """Critical 1: the reservation generation is unchanged, isolation still passes, only the nonce in the
    live VM's description differs from the durable reservation. Nothing may be written."""
    pve.describe = {"creation_nonce": "0" * 12}
    result = manager.do_up(SCENARIO)
    assert result["ok"] is True                                # the deployment itself is not the planter's to fail
    assert (result["flag"]["state"], result["flag"]["placement_verified"], result["flag"]["error_code"]) == (
        "failed", False, planter.E_CONTEXT)
    assert flag_commands(pve) == [] and pve.guest.calls == []
    assert stages()[-2:] == [("flag", "started"), ("flag", "failed")]


@pytest.mark.parametrize("claim", [{"creation_nonce": None}, {"compose_sha256": "0" * 64},
                                   {"deploy_mode": "kali-lab"}])
def test_zero_nic_worker_that_misses_or_changes_part_of_its_identity_is_refused(pve, claim):
    pve.describe = claim
    result = manager.do_up(SCENARIO)
    assert (result["flag"]["state"], result["flag"]["error_code"]) == ("failed", planter.E_CONTEXT)
    assert flag_commands(pve) == []


def test_a_nonce_that_changes_between_write_and_read_back_stops_the_read_back(pve):
    real = pve.guest.run

    def swap_after_write(service, argv, stdin=None):
        answer = real(service, argv, stdin)
        if stdin is not None:
            pve.describe = {"creation_nonce": "0" * 12}
        return answer

    pve.guest.run = swap_after_write
    result = manager.do_up(SCENARIO)
    assert result["flag"]["state"] == "unknown" and result["flag"]["placement_verified"] is False
    assert len(flag_commands(pve)) == 1                       # the write only; the read-back was never sent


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


def test_a_reset_that_fails_after_the_rollback_leaves_no_planted_state_behind(pve):
    """High 3: the snapshot was rolled back (the flag is gone) and then the guest agent never came back."""
    first = manager.do_up(SCENARIO)
    assert first["flag"]["state"] == "planted"

    def rolled_back_then_dead(*args, **kwargs):
        pve.guest.files.clear()
        raise PveError("agent timeout")

    pve._wait_qga.side_effect = rolled_back_then_dead
    reset = manager.do_reset(SCENARIO)
    assert reset["ok"] is False and reset["flag"] is None
    round_ = rounds.get(first["flag"]["round_id"])
    assert (round_["state"], round_["placement_verified"], round_["error_code"]) == ("unknown", 0, planter.E_RESET)
    assert rounds.for_lab(first["deployment_record"]["details"]["flag_lab_id"])["placement_verified"] is False

    pve._wait_qga.side_effect = None                          # the next reset works and proves the flag again
    again = manager.do_reset(SCENARIO)
    assert again["flag"]["state"] == "planted" and again["flag"]["round_id"] == first["flag"]["round_id"]


def test_after_a_planting_timeout_reset_and_down_are_refused_until_the_command_is_finished(pve):
    """Critical 2 on the instructor path: unknown, not planted; reset and down do not go ahead."""
    pve.hang = True
    up_result = manager.do_up(SCENARIO)
    assert (up_result["flag"]["state"], up_result["flag"]["placement_verified"]) == ("unknown", False)
    assert _active_flag_operation(pve.settings.reservation_db, VMID)["state"] == "uncertain"
    writes = pve._owned_write.call_count

    reset = manager.do_reset(SCENARIO)
    assert reset["ok"] is False and "flag operation" in reset["result"]["error"]
    assert pve._owned_write.call_count == writes               # no stop, no rollback, no start was sent
    down = manager.do_down(SCENARIO)
    assert down["ok"] is False and "flag operation" in json.dumps(down)
    pve._shutdown_and_destroy_owned.assert_not_called()
    # Only the write that hung was ever sent; nothing retried it.
    assert len(flag_commands(pve)) == 1 and rounds.get(up_result["flag"]["round_id"])["state"] == "unknown"

    # Only proof releases it: QGA reports the process ended AND a scan finds no process of that operation.
    pve.alive = False
    assert manager.do_reset(SCENARIO)["ok"] is False           # the scan alone is not enough
    pve.exited = True
    reset = manager.do_reset(SCENARIO)
    assert reset["ok"] is True and reset["flag"]["state"] == "planted"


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


def test_a_plan_approved_after_up_started_is_not_what_gets_planted(pve, tmp_path, monkeypatch):
    """High 1 on the instructor path: the approval changes while the worker is being built."""
    real_up = pve.up

    def up_then_reapprove(*args, **kwargs):
        outcome = real_up(*args, **kwargs)
        install_planted_scenario(tmp_path, monkeypatch, SCENARIO, plan_with(host("shop", "oss-nginx")))
        return outcome

    pve.up = up_then_reapprove
    result = manager.do_up(SCENARIO)
    assert result["flag"]["state"] == "planted"
    assert {command[9] for command in flag_commands(pve)} == {pve.guest.container_id("web")}
    assert profiles.scoring_objective(store.get(SCENARIO)["environment_plan"])["flag_placement"]["host"] == "shop"


def test_planting_is_not_a_poc_pass_and_does_not_touch_validation(pve, tmp_path, monkeypatch):
    from app.poc import store as poc_store
    monkeypatch.setattr(poc_store, "_DB", tmp_path / "poc.db")
    result = manager.do_up(SCENARIO)
    assert result["flag"]["state"] == "planted" and result["flag"]["acquisition_verified"] is None
    assert poc_store.get_runs(SCENARIO) == [] and not (poc_store.get_chain(SCENARIO) or {}).get("objective_reached")
    assert "PASS" not in json.dumps(result["flag"])


def test_records_results_and_progress_never_keep_a_flag_from_diagnostics(pve):
    """High 4: an old container log tail or a guest error that holds a flag reaches the record path."""
    leak = f"psql: ERROR at statement: INSERT ... '{FLAG}' ; partial CR{{abcdef0123"
    saved = manager.record(SCENARIO, "up", "failed", {"stderr": leak, "diagnostics": {"logs": [leak], leak: 1}})
    assert not FLAG_RE.search(json.dumps(saved)) and "abcdef0123" not in json.dumps(saved)
    assert not FLAG_RE.search(json.dumps(manager.records(SCENARIO)))

    pve.up = Mock(return_value={"ok": False, "state": "failed", "error": leak, "vmid": VMID})
    result = manager.do_up(SCENARIO)
    progress = json.dumps([run.events for run in events._runs[SCENARIO]])
    for text in (json.dumps(result), json.dumps(manager.records(SCENARIO)), progress):
        assert not FLAG_RE.search(text) and "abcdef0123" not in text
    assert "FLAG REDACTED" in json.dumps(result)


# ----------------------------------------------------------------------------- medium 2: local QA

@pytest.fixture
def local(monkeypatch, tmp_path):
    """The local Docker path with every Docker call replaced."""
    from app.deploy.backends import local_docker
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(events, "_runs", type(events._runs)())
    monkeypatch.setattr(events, "_subscribers", {})
    monkeypatch.setattr(manager, "inventory_plan_blockers", lambda ir: [])
    install_planted_scenario(tmp_path, monkeypatch, SCENARIO)
    monkeypatch.setenv("CR_DEPLOY_BACKEND", "local-docker")
    state = SimpleNamespace(live="not_created", guest=FakeGuest(), isolation={"isolated": True, "checked": True},
                            downs=[], held=[])

    def compose(scenario_id, operation, extra=None, timeout=60, **kwargs):
        if operation == "down":
            state.downs.append(planter.local_lock(scenario_id)._is_owned())
        state.live = "running" if operation == "up" else "not_created"
        return {"returncode": 0, "stdout": "", "stderr": ""}

    def exec_in_service(scenario_id, service_id, command, timeout=10, input_text=None):
        state.held.append(planter.local_lock(scenario_id)._is_owned())
        code, out, err = state.guest.run(service_id, command, input_text)
        return {"returncode": code, "stdout": out, "stderr": err}

    monkeypatch.setattr(manager, "isolation_preflight", lambda sid: {"ok": True, "vulnerable_hosts": []})
    monkeypatch.setattr(manager, "compose_fingerprint", lambda sid: "f" * 64)
    monkeypatch.setattr(manager, "_deployed_fingerprint", lambda sid: "f" * 64)
    monkeypatch.setattr(manager, "capacity_preflight", lambda sid: {"ok": True, "problems": []})
    monkeypatch.setattr(manager, "allocate_host_ports", lambda *_: {"P": "18080"})
    monkeypatch.setattr(manager, "_compose_command", compose)
    monkeypatch.setattr(manager, "_remove_local_images", lambda sid: [])
    monkeypatch.setattr(manager, "live_containers", lambda sid: {
        "state": state.live, "containers": [] if state.live == "not_created" else [{"name": "c", "health": ""}],
        "published_ports": [], "error": None})
    monkeypatch.setattr(manager, "host_isolation_report", lambda sid: dict(state.isolation))
    monkeypatch.setattr(manager, "get_generated", lambda sid: {"report": {}, "compose": COMPOSE})
    monkeypatch.setattr(local_docker, "exec_in_service", exec_in_service)
    monkeypatch.setattr(local_docker, "_compose_command", lambda sid, op, extra=None, timeout=60, **_: {
        "returncode": 0, "stdout": state.guest.container_id(extra[-1]) + "\n", "stderr": ""})
    return state


def test_local_qa_plants_only_after_isolation_is_confirmed(local):
    for report in ({"isolated": False, "checked": False}, {"isolated": True, "checked": False}, {"isolated": True}):
        local.isolation, local.live = report, "not_created"
        result = manager.do_up(SCENARIO)
        assert result["ok"] is True                            # a harmless image may run unisolated locally
        assert (result["flag"]["state"], result["flag"]["error_code"]) == ("unsupported", planter.E_ISOLATION)
        assert local.guest.calls == [], report
        manager.do_down(SCENARIO)

    local.isolation, local.live = {"isolated": True, "checked": True}, "not_created"
    result = manager.do_up(SCENARIO)
    assert result["flag"]["state"] == "planted" and local.held == [True, True]      # under the scenario's lock


def test_local_re_entry_with_lost_isolation_writes_nothing_and_voids_the_read_back(local):
    first = manager.do_up(SCENARIO)
    assert first["flag"]["state"] == "planted"
    calls = len(local.guest.calls)
    local.isolation = {"isolated": False, "checked": True}
    again = manager.do_up(SCENARIO)
    assert again["already_running"] is True and len(local.guest.calls) == calls
    assert (again["flag"]["state"], again["flag"]["placement_verified"], again["flag"]["error_code"]) == (
        "unknown", False, planter.E_ISOLATION)
    local.isolation = {"isolated": True, "checked": True}
    assert manager.do_up(SCENARIO)["flag"]["state"] == "planted"


def test_local_teardown_takes_the_same_lock_as_planting(local):
    manager.do_up(SCENARIO)
    assert manager.do_down(SCENARIO)["ok"] is True and local.downs == [True]


# ----------------------------------------------------------------------------- second review

@pytest.mark.parametrize("change", [{"creation_nonce": "0" * 12}, {"lab_nonce": "f" * 32}, {"lab_role": "attacker"},
                                    {"compose_sha256": "f" * 64}, {"lab_host_id": "lab-s999"}])
def test_a_change_seen_only_by_the_last_ownership_read_still_sends_nothing(lab, change):
    """Critical 1: every earlier check passed; the VM changes just before the write's last read of it.
    That read carries the pinned identity, so the write is refused: zero writes, no flag in the guest."""
    backend, farm, result = lab
    target = result["target_vmid"]
    farm.before_write = lambda: describe(farm, target, **change)
    with pytest.raises((ProxmoxBackendError, PveError)):
        with backend.fenced_guest_session(SCN, **identity(result)) as guest:
            guest.run("web", WRITE, 30, input_data=FLAG)
    assert farm.flag_execs() == [] and farm.guests == {}
    # A write that was refused before it was sent leaves nothing to wait for.
    assert _active_flag_operation(backend.settings.reservation_db, target)["pid"] is None


def test_every_flag_command_carries_the_pinned_identity_to_the_last_read(pve):
    manager.do_up(SCENARIO)
    carried = expected_identities(pve)
    assert len(carried) == 2 and all(item["creation_nonce"] and item["compose_sha256"] for item in carried)
    assert all(item["lab_role"] is None and item["lab_nonce"] is None for item in carried)    # a plain worker


def test_the_compose_file_the_guest_really_holds_must_be_the_pinned_one(lab, pve):
    """Critical 1: the VM description still names the approved digest; the file in the guest was changed."""
    backend, farm, result = lab
    farm.vms[result["target_vmid"]]["files"]["/opt/cr-runtime/docker-compose.yml"] += "\n# one more line\n"
    with pytest.raises(ProxmoxBackendError, match="Compose file"):
        with backend.fenced_guest_session(SCN, **identity(result)) as guest:
            guest.run("web", WRITE, 30, input_data=FLAG)
    assert farm.flag_execs() == []

    pve.held_compose = "e" * 64                               # the same on the instructor path
    outcome = manager.do_up(SCENARIO)
    assert (outcome["flag"]["state"], outcome["flag"]["error_code"]) == ("failed", planter.E_CONTEXT)
    assert flag_commands(pve) == []


def test_identity_queries_with_an_abnormal_reply_are_refused(lab, tmp_path, monkeypatch):
    """High 6: the container lookup comes back truncated, noisy, or in the wrong shape."""
    backend, farm, result = lab
    install_planted_scenario(tmp_path, monkeypatch, SCN)
    real = Farm.answer

    def noisy_lookup(self, method, path, params, data, record):
        answer = real(self, method, path, params, data, record)
        if path.endswith("/agent/exec-status") and self.lookup_pids and int(params["pid"]) in self.lookup_pids:
            answer.update(self.lookup_reply)
        if path.endswith("/agent/exec") and data["command"][-3:-1] == ["ps", "-q"]:
            self.lookup_pids.add(answer["pid"])
        return answer

    monkeypatch.setattr(Farm, "answer", noisy_lookup)
    farm.lookup_pids = set()
    for index, reply in enumerate(({"out-truncated": True}, {"err-data": "warning: something"}, {"exitcode": 1},
                                   {"out-data": "abc\n"}, {"out-data": "a" * 64 + "\n" + "b" * 64 + "\n"},
                                   {"signal": 9})):
        farm.lookup_reply = reply
        outcome = planter.plant_lab(kali_context(backend, result, f"lab-noisy-{index}"), prepared(SCN))
        assert outcome["state"] != "planted" and outcome["placement_verified"] is False, reply
        assert farm.flag_execs() == [], reply


def test_a_plant_that_slips_in_before_a_reset_cannot_leave_planted_behind(pve):
    """High 3: the review's order of events. A re-plant proves the flag, the reset then rolls back and
    fails. The reset voids the read-back under the backend's own lock, after the re-plant, so the round
    ends unknown; and nothing can plant between the void and the rollback (same lock)."""
    first = manager.do_up(SCENARIO)
    lab_id = first["deployment_record"]["details"]["flag_lab_id"]
    real_reset, order = pve.reset, []

    def replant_then_reset(scenario_id, **kwargs):
        order.append(planter.replant_lab(lab_id, transport=pve)["state"])     # the plant that slipped in
        hook = kwargs["before_rollback"]

        def void_and_note():
            hook()
            order.append(rounds.for_lab(lab_id)["state"])
        return real_reset(scenario_id, **{**kwargs, "before_rollback": void_and_note})

    def rolled_back_then_dead(*args, **kwargs):
        pve.guest.files.clear()
        raise PveError("agent timeout")

    pve.reset = replant_then_reset
    pve._wait_qga.side_effect = rolled_back_then_dead
    assert manager.do_reset(SCENARIO)["ok"] is False
    assert order == ["planted", "unknown"]
    assert rounds.for_lab(lab_id)["state"] == "unknown" and pve.guest.planted == []


def test_the_void_runs_inside_the_backend_lock_and_not_when_the_reset_is_refused(pve, monkeypatch):
    first = manager.do_up(SCENARIO)
    lab_id = first["deployment_record"]["details"]["flag_lab_id"]
    locked = []
    real_invalidate = planter.invalidate

    def invalidate(*args, **kwargs):
        import sqlite3
        probe = sqlite3.connect(pve.settings.reservation_db, timeout=0.1)
        try:
            probe.execute("BEGIN IMMEDIATE")
            locked.append(False)
        except sqlite3.OperationalError:
            locked.append(True)                               # the placement lock is held around the void
        finally:
            probe.close()
        return real_invalidate(*args, **kwargs)

    monkeypatch.setattr(planter, "invalidate", invalidate)
    assert manager.do_reset(SCENARIO)["flag"]["state"] == "planted" and locked == [True]

    monkeypatch.setattr(proxmox, "_active_probe_for_worker", lambda *_: {"state": "running", "operation_id": "p"})
    assert manager.do_reset(SCENARIO)["ok"] is False          # refused before anything changed
    assert locked == [True] and rounds.for_lab(lab_id)["state"] == "planted"


def test_instructor_re_entry_with_unconfirmed_isolation_voids_the_read_back(pve, monkeypatch):
    first = manager.do_up(SCENARIO)
    lab_id = first["deployment_record"]["details"]["flag_lab_id"]
    monkeypatch.setattr(manager, "host_isolation_report", lambda sid: {"checked": True, "isolated": False,
                                                                       "error": "bridge has an address"})
    again = manager.do_up(SCENARIO)
    assert again["ok"] is False
    assert (rounds.for_lab(lab_id)["state"], rounds.for_lab(lab_id)["placement_verified"]) == ("unknown", False)


def test_the_deploy_events_socket_follows_the_role_rules(pve, tmp_path, monkeypatch):
    """High 5: failure text can name where the flag is. A planted scenario's events are for an instructor
    session; anyone else, on any scenario, gets no failure text."""
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    from app import main, net_guard
    monkeypatch.setattr(net_guard, "source_allowed", lambda host: True)
    for name, role in (("teach", "instructor"), ("alice", "student")):
        store_auth.create_user(name, "pw", role)
    tokens = {name: store_auth.create_session(store_auth.get_user_by_username(name)["id"])["token"]
              for name in ("teach", "alice")}
    place = "/tmp/.cr-exercise/flag.txt"
    pve.up = Mock(return_value={"ok": False, "state": "failed", "vmid": VMID,
                                "error": f"psql: could not read {place}: {FLAG}"})
    manager.do_up(SCENARIO)                                   # SCENARIO has a planted exercise
    manager.record("plain", "up", "failed", {})
    with events.run("plain", "up", "proxmox") as finish:      # a scenario without any exercise
        events.close(False, f"cannot open {place}; table customer_records")
        finish({"ok": False, "state": "failed", "error": "see above"})

    client = TestClient(main.app)

    def replay(scenario_id, token=None):
        protocols = ["cr-events"] + ([f"cr.bearer.{token}"] if token else [])
        with client.websocket_connect(f"/api/deploy/{scenario_id}/events", subprotocols=protocols) as socket:
            assert socket.accepted_subprotocol == "cr-events"
            return json.dumps(socket.receive_json())

    for token in (None, tokens["alice"], "not-a-session"):
        with pytest.raises(WebSocketDisconnect):
            replay(SCENARIO, token)
        text = replay("plain", token)
        assert "cr-exercise" not in text and "cannot open" not in text and '"stage"' in text
    seen = replay(SCENARIO, tokens["teach"])
    assert '"failed"' in seen and FLAG not in seen and "cr-exercise" not in seen      # scrubbed for everyone
    assert "cannot open" in replay("plain", tokens["teach"])                          # an instructor keeps the text


def test_local_lab_first_refused_for_isolation_is_planted_once_isolation_is_confirmed(local):
    """Medium 2: nothing was written while isolation was unconfirmed; the same lab is planted on re-entry
    after it is confirmed, with the placement that was approved when it was deployed."""
    local.isolation = {"isolated": False, "checked": False}
    first = manager.do_up(SCENARIO)
    assert (first["flag"]["state"], first["flag"]["error_code"]) == ("unsupported", planter.E_ISOLATION)
    assert local.guest.calls == []
    local.isolation = {"isolated": True, "checked": True}
    again = manager.do_up(SCENARIO)
    assert again["already_running"] is True and again["flag"]["state"] == "planted"
    assert again["flag"]["round_id"] == first["flag"]["round_id"]



# ----------------------------------------------------------------------------- third review

def test_an_old_operation_never_removes_a_new_worker_that_reuses_its_vmid(pve, monkeypatch):
    """Critical 2.1, the review's sequence on the zero-NIC instructor worker: the operation's own worker is
    removed, the release cannot be written, a new worker comes up at the SAME VMID, and the operator tries
    the old operation again. The new worker is not this operation's to remove."""
    pve.hang = True
    first = manager.do_up(SCENARIO)
    assert first["flag"]["state"] == "unknown"
    op_id = _active_flag_operation(pve.settings.reservation_db, VMID)["operation_id"]
    pve.recover_down = Mock(return_value={"found": True, "ok": True, "state": "removed", "vmid": VMID})

    real_release = pve._release_flag_operation
    monkeypatch.setattr(pve, "_release_flag_operation",
                        Mock(side_effect=__import__("sqlite3").OperationalError("disk I/O error")))
    half = pve.recover_flag_operation(op_id, destroy=True)
    assert (half["removed"], half["released"], half["reason"]) == (True, False, "release_not_recorded")
    assert pve._shutdown_and_destroy_owned.call_count == 1
    monkeypatch.setattr(pve, "_release_flag_operation", real_release)
    manager.flag_instance_removed(SCENARIO, vmid=VMID, host_id="worker", generation_id=half["generation_id"])

    # The real allocator does not hand this VMID out while the operation is unresolved (see the farm test
    # below). Here it is forced, as in the review: a new worker, same VMID, new generation and nonce.
    pve.guest.files.clear()
    second = manager.do_up(SCENARIO)
    new_generation = second["deployment_record"]["details"]["generation_id"]
    assert second["ok"] is True and new_generation != half["generation_id"]

    # Bringing the new worker up already settled the old operation, on proof: its own VM is gone, the VMID
    # is reserved under another generation. It was released without touching anything.
    old = proxmox._flag_operation_rows(pve.settings.reservation_db, "operation_id=?", (op_id,))[0]
    assert (old["state"], old["resolution"]) == ("done", "own_vm_replaced")
    again = pve.recover_flag_operation(op_id, destroy=True)   # the operator repeats the old recovery
    assert (again["already_released"], again["proof"]) == (True, "own_vm_replaced")
    assert again["generation_id"] == half["generation_id"]    # it still speaks of the OLD instance only
    assert pve._shutdown_and_destroy_owned.call_count == 1    # nothing more was removed
    with _placement_lock(pve.settings.reservation_db) as db:
        assert _reservation(db, VMID)["generation_id"] == new_generation      # the new worker and its reservation stay
    assert pve.unresolved_flag_operations() == []


def test_a_vmid_with_an_unresolved_operation_is_not_given_to_a_new_vm(lab, tmp_path, monkeypatch):
    backend, farm, result, _ = hung_lab(lab, tmp_path, monkeypatch)
    target = result["target_vmid"]
    farm.vms.pop(target)                                      # even if the VMID looked free on the farm
    assert backend._next_vmid() != target and backend._next_vmid(exclude={result["vmid"]}) != target


@pytest.mark.parametrize("change", [{"lab_nonce": "f" * 32}, {"creation_nonce": "0" * 12}, {"lab_role": "attacker"}])
def test_operator_teardown_refuses_a_lab_that_is_not_provably_the_operations_own(lab, tmp_path, monkeypatch, change):
    """Critical 2.1 on a kali-lab: only the live nonce or role of the Target differs. Zero deletions."""
    backend, farm, result, operation = hung_lab(lab, tmp_path, monkeypatch)
    describe(farm, result["target_vmid"], **change)
    refused = backend.recover_flag_operation(operation["operation_id"], destroy=True)
    assert (refused["released"], refused["removed"], refused["reason"]) == (False, False, "not_the_operations_vm")
    with _placement_lock(backend.settings.reservation_db) as db:
        assert (result["vmid"] in farm.vms and result["target_vmid"] in farm.vms
                and _reservation(db, result["vmid"]) and _reservation(db, result["target_vmid"])
                and pve_access.kali_lab(db, SCN, LAB)["state"] == "active")
    assert backend._flag_teardown_authorized == {}


def test_the_destroy_permission_is_for_one_vm_instance_not_for_a_vmid(lab, tmp_path, monkeypatch):
    backend, farm, result, operation = hung_lab(lab, tmp_path, monkeypatch)
    target = result["target_vmid"]
    backend._flag_teardown_authorized[target] = "0" * 64      # a permission for some other instance at this VMID
    with pytest.raises(ProxmoxBackendError, match="flag operation"):
        backend._shutdown_and_destroy_owned(target, SCN, TARGET_HOST, creation_nonce="whatever")
    assert target in farm.vms


@pytest.mark.parametrize("patch, state", [
    ({"exited": "0"}, "unknown"), ({"exited": "1"}, "unknown"), ({"exited": "yes"}, "unknown"),
    ({"exitcode": "0"}, "unknown"), ({"exitcode": True}, "unknown"), ({"signal": 9}, "unknown")])
def test_a_flag_command_with_a_malformed_or_contradictory_end_state_is_never_planted(lab, tmp_path, monkeypatch,
                                                                                    patch, state):
    """High 6: `exited` as a string, an exit code that is no number, exit 0 together with a signal. The
    result and the block agree: not planted, and the operation stays unresolved."""
    backend, farm, result = lab
    install_planted_scenario(tmp_path, monkeypatch, SCN)
    monkeypatch.setattr(backend.settings, "task_timeout", 1, raising=False)
    monkeypatch.setattr(proxmox, "FLAG_GUEST_KILL_GRACE", -65)           # do not wait a minute for a status that never ends
    farm.status_patch = patch
    outcome = planter.plant_lab(kali_context(backend, result), prepared(SCN))
    assert outcome["state"] == state and outcome["placement_verified"] is False, patch
    assert _active_flag_operation(backend.settings.reservation_db, result["target_vmid"])["state"] == "uncertain"


def test_the_instructor_deployment_and_round_are_closed_after_an_operator_removal(pve):
    """Critical 2.3 at the backend/manager level: after the worker was removed nothing lists it as active."""
    pve.hang = True
    first = manager.do_up(SCENARIO)
    op_id = _active_flag_operation(pve.settings.reservation_db, VMID)["operation_id"]
    done = pve.recover_flag_operation(op_id, destroy=True)
    assert (done["released"], done["removed"]) == (True, True)
    assert [row["lab_id"] for row in rounds.end_instance(done["vmid"], done["generation_id"])] == [
        first["deployment_record"]["details"]["flag_lab_id"]]
    manager.flag_instance_removed(SCENARIO, vmid=done["vmid"], host_id=done["host_id"],
                                  generation_id=done["generation_id"])
    assert manager._active_proxmox_deployment(SCENARIO) is None
    assert rounds.get(first["flag"]["round_id"])["ended_at"] is not None
    pve.recover_down = Mock(return_value={"found": False, "ok": True, "state": "not_found"})
    assert manager.do_down(SCENARIO)["ok"] is True            # "already stopped", no manual reconciliation
    pve.guest.files.clear()
    assert manager.do_up(SCENARIO)["flag"]["state"] == "planted"          # and a new deployment works


def test_structured_location_text_in_backend_errors_is_not_kept(pve):
    """High 4: the backend's error text carries the placement as data, not only the fixed path."""
    leak = ('teardown failed: {"host": "web", "table": "customer_records", "column": "exercise_note", "row_key": 9001}'
            " profile=postgres-synthetic-row-v1 path /tmp/.cr-exercise/flag.txt " + FLAG)
    manager.do_up(SCENARIO)
    pve.recover_down = Mock(return_value={"found": True, "ok": False, "state": "uncertain", "error": leak})
    down = manager.do_down(SCENARIO)
    kept = json.dumps([down, manager.records(SCENARIO)])
    for secret in (FLAG, "customer_records", "exercise_note", '"web"', "cr-exercise", "synthetic-row",
                   '\\"host\\"', "row_key"):
        assert secret not in kept, secret
    import re
    assert not re.search(r"\b9001\b", kept)
    assert down["ok"] is False and "teardown failed" in kept


def test_an_operator_retry_while_the_old_operation_is_still_listed_does_not_touch_the_new_worker(pve, monkeypatch):
    """The same sequence, but the operator's retry comes before anything else looked at the operation:
    the recovery itself sees that the VM is not the operation's own and removes nothing."""
    pve.hang = True
    manager.do_up(SCENARIO)
    op_id = _active_flag_operation(pve.settings.reservation_db, VMID)["operation_id"]
    with _placement_lock(pve.settings.reservation_db) as db:          # the VMID now belongs to a newer reservation
        db.execute("UPDATE pve_worker_reservations SET generation_id=? WHERE vmid=?", ("9" * 32, VMID))
        db.commit()
    again = pve.recover_flag_operation(op_id, destroy=True)
    # "removed" speaks of the operation's OWN VM (it is gone); nothing was removed by this call.
    assert (again["released"], again["removed"], again["proof"]) == (True, True, "own_vm_replaced")
    pve._shutdown_and_destroy_owned.assert_not_called()
    with _placement_lock(pve.settings.reservation_db) as db:
        assert _reservation(db, VMID)["generation_id"] == "9" * 32

    # Same generation but another creation nonce in the live VM: not provably its own, and not provably
    # replaced either. Nothing is removed and nothing is released.
    pve.hang = True
    pve.alive = False
    pve.recover_down = Mock(return_value={"found": True, "ok": True, "state": "removed", "vmid": VMID})
    manager.record(SCENARIO, "down", "stopped", {"backend": "proxmox"})
    with _placement_lock(pve.settings.reservation_db) as db:
        db.execute("DELETE FROM pve_worker_reservations")
        db.commit()
    pve.guest.files.clear()
    manager.do_up(SCENARIO)
    op_id = _active_flag_operation(pve.settings.reservation_db, VMID)["operation_id"]
    pve.describe = {"creation_nonce": "0" * 12}
    refused = pve.recover_flag_operation(op_id, destroy=True)
    assert (refused["released"], refused["removed"], refused["reason"]) == (False, False, "not_the_operations_vm")
    pve._shutdown_and_destroy_owned.assert_not_called()


# ----------------------------------------------------------------------------- fourth review

def test_a_recovery_that_was_interrupted_after_the_removal_is_finished_by_asking_again(pve, tmp_path, monkeypatch):
    """Critical 2: the backend removed the worker and released the operation; the API died before the
    route closed the round and the deployment. The same request, sent again, finds the operation's own VM
    provably gone and finishes the closing. It is safe to send it any number of times."""
    from fastapi.testclient import TestClient
    from app import main, net_guard, provisioning
    monkeypatch.setattr(net_guard, "source_allowed", lambda host: True)
    monkeypatch.setattr(provisioning, "_DB", tmp_path / "labs.db")
    store_auth.create_user("teach", "pw", "instructor")
    token = store_auth.create_session(store_auth.get_user_by_username("teach")["id"])["token"]
    teach = TestClient(main.app, headers={"Authorization": f"Bearer {token}"})
    provisioning.set_backend_factory(lambda: pve)
    try:
        pve.hang = True
        first = manager.do_up(SCENARIO)
        op_id = _active_flag_operation(pve.settings.reservation_db, VMID)["operation_id"]
        interrupted = pve.recover_flag_operation(op_id, destroy=True)      # ... and here the API process dies
        assert (interrupted["released"], interrupted["removed"]) == (True, True)
        assert manager._active_proxmox_deployment(SCENARIO) is not None    # the leftovers of the interruption
        assert rounds.get(first["flag"]["round_id"])["ended_at"] is None
        assert pve.unresolved_flag_operations() == []

        url = f"/api/instructor/flag-operations/{op_id}/recover"
        for attempt in range(2):                              # after the restart: the same request, twice
            answer = teach.post(url, json={"destroy": True})
            assert answer.status_code == 200, answer.text
            assert answer.json() == {"operation_id": op_id, "released": True, "proof": "own_vm_destroyed",
                                     "removed": True}
            assert manager._active_proxmox_deployment(SCENARIO) is None
            assert rounds.get(first["flag"]["round_id"])["ended_at"] is not None
        assert pve._shutdown_and_destroy_owned.call_count == 1             # the VM was removed once, not again
        assert [e["result"] for e in rounds.audit_log() if e["result"] != "intent"] == [
            "already_released:own_vm_destroyed:records_closed"] * 2
        down_records = [r for r in manager.records(SCENARIO) if r["action"] == "down"]
        assert len(down_records) == 1                         # closing twice wrote the deployment's end once

        pve.recover_down = Mock(return_value={"found": False, "ok": True, "state": "not_found"})
        assert manager.do_down(SCENARIO)["ok"] is True
        pve.guest.files.clear()
        second = manager.do_up(SCENARIO)                      # a new worker at the same VMID
        assert second["flag"]["state"] == "planted"
        # Asking about the OLD operation once more does not stop the new deployment or end its round.
        assert teach.post(url, json={"destroy": True}).status_code == 200
        assert manager._active_proxmox_deployment(SCENARIO) is not None
        assert rounds.get(second["flag"]["round_id"])["ended_at"] is None
        assert pve._shutdown_and_destroy_owned.call_count == 1
    finally:
        provisioning.set_backend_factory(None)


def test_an_operation_released_on_proof_alone_closes_nothing_when_asked_again(lab, tmp_path, monkeypatch):
    """A released operation whose VM is still there (the command was proven finished) is not a removal."""
    backend, farm, result, operation = hung_lab(lab, tmp_path, monkeypatch)
    farm.hung.clear()
    farm.alive.clear()
    assert backend.recover_flag_operation(operation["operation_id"])["proof"] == "process_exited_and_no_marker"
    again = backend.recover_flag_operation(operation["operation_id"], destroy=True)
    assert (again["already_released"], again["removed"]) == (True, False)
    assert lab_is_untouched(backend, farm, result)


def test_free_text_that_names_the_flag_host_is_not_kept_for_this_scenario(pve):
    """High 4, the review's sentence: "flag is on web". No pattern can know that "web" is the place; the
    scenario's own placement does. Structured fields keep the service name: pages need it."""
    manager.do_up(SCENARIO)                                   # its placement and its round name host "web"
    sentence = "teardown failed: flag is on web, see the file there"
    saved = manager.record(SCENARIO, "down", "failed", {"stderr": sentence, "service": "web",
                                                        "containers": [{"name": "cr-demo-x-web", "service": "web"}]})
    assert saved["details"]["stderr"] == "teardown failed: flag is on [FLAG LOCATION REDACTED], see the file there"
    assert saved["details"]["service"] == "web" and saved["details"]["containers"][0]["name"] == "cr-demo-x-web"
    assert "on web" not in json.dumps(manager.records(SCENARIO))

    pve.recover_down = Mock(return_value={"found": True, "ok": False, "state": "uncertain", "error": sentence})
    down = manager.do_down(SCENARIO)
    assert "on web" not in json.dumps(down) + json.dumps(manager.records(SCENARIO))

    with events.run(SCENARIO, "up", "proxmox") as finish:
        events.close(False, sentence)
        finish({"ok": False, "state": "failed", "error": sentence})
    assert "on web" not in json.dumps([run.events for run in events._runs[SCENARIO]])

    from app.flags.scrub import placement_context
    with placement_context(SCENARIO):                         # the PVE journal and PVE errors of this operation
        assert "on web" not in pve_client.redact(f"HTTP 500: {sentence}")
    assert "on web" in pve_client.redact(f"HTTP 500: {sentence}")          # elsewhere "web" is an ordinary word
    with placement_context("some-other-scenario"):
        assert "on web" in pve_client.redact(sentence)


# ----------------------------------------------------------------------------- fifth review

@pytest.fixture
def operator_api(pve, tmp_path, monkeypatch):
    """The recovery route over the instructor fixture: (client, recover url builder)."""
    from fastapi.testclient import TestClient
    from app import main, net_guard, provisioning
    monkeypatch.setattr(net_guard, "source_allowed", lambda host: True)
    monkeypatch.setattr(provisioning, "_DB", tmp_path / "labs.db")
    store_auth.create_user("teach", "pw", "instructor")
    token = store_auth.create_session(store_auth.get_user_by_username("teach")["id"])["token"]
    provisioning.set_backend_factory(lambda: pve)
    yield TestClient(main.app, headers={"Authorization": f"Bearer {token}"})
    provisioning.set_backend_factory(None)


def everything_closed(first):
    return (manager._active_proxmox_deployment(SCENARIO) is None
            and rounds.get(first["flag"]["round_id"])["ended_at"] is not None)


def test_vm_removed_then_release_write_fails_then_the_api_dies_and_the_retry_finishes_everything(pve, operator_api,
                                                                                                monkeypatch):
    """Critical 1, the three faults in a row: the worker is removed; the write that releases the operation
    fails; the API dies before anything is closed. The retry of the same operation releases it ON PROOF
    (its own VM is gone) in that very request, and must still close the deployment and the round."""
    import sqlite3
    pve.hang = True
    first = manager.do_up(SCENARIO)
    op_id = _active_flag_operation(pve.settings.reservation_db, VMID)["operation_id"]
    real_release = pve._release_flag_operation
    monkeypatch.setattr(pve, "_release_flag_operation", Mock(side_effect=sqlite3.OperationalError("disk I/O error")))
    half = pve.recover_flag_operation(op_id, destroy=True)    # ... and here the API process dies
    assert (half["removed"], half["released"], half["reason"]) == (True, False, "release_not_recorded")
    assert not everything_closed(first) and pve.unresolved_flag_operations() != []
    monkeypatch.setattr(pve, "_release_flag_operation", real_release)

    answer = operator_api.post(f"/api/instructor/flag-operations/{op_id}/recover", json={"destroy": True})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"operation_id": op_id, "released": True, "proof": "own_vm_absent", "removed": True}
    assert everything_closed(first) and pve.unresolved_flag_operations() == []
    assert pve._shutdown_and_destroy_owned.call_count == 1
    pve.recover_down = Mock(return_value={"found": False, "ok": True, "state": "not_found"})
    assert manager.do_down(SCENARIO)["ok"] is True
    assert operator_api.post(f"/api/instructor/flag-operations/{op_id}/recover", json={}).status_code == 200


def test_the_answer_is_success_only_when_a_re_read_finds_everything_closed(pve, operator_api, monkeypatch):
    """Every part that is still open is named, and the same request finishes it: a failed release write, a
    deployment record that could not be written, a round that could not be ended."""
    import sqlite3
    pve.hang = True
    first = manager.do_up(SCENARIO)
    op_id = _active_flag_operation(pve.settings.reservation_db, VMID)["operation_id"]
    url = f"/api/instructor/flag-operations/{op_id}/recover"
    real_release, real_removed, real_end = pve._release_flag_operation, manager.flag_instance_removed, rounds.end_instance

    monkeypatch.setattr(pve, "_release_flag_operation", Mock(side_effect=sqlite3.OperationalError("disk I/O error")))
    monkeypatch.setattr(manager, "flag_instance_removed", Mock(side_effect=sqlite3.OperationalError("locked")))
    monkeypatch.setattr(rounds, "end_instance", Mock(side_effect=sqlite3.OperationalError("locked")))
    answer = operator_api.post(url, json={"destroy": True})
    assert answer.status_code == 503 and answer.json()["detail"]["code"] == "recovery_not_finished"
    assert answer.json()["detail"]["remaining"] == ["operation", "round", "deployment"]
    assert pve._shutdown_and_destroy_owned.call_count == 1    # the VM itself is gone

    monkeypatch.setattr(pve, "_release_flag_operation", real_release)
    answer = operator_api.post(url, json={"destroy": True})   # the operation is released on proof now
    assert answer.status_code == 503 and answer.json()["detail"]["remaining"] == ["round", "deployment"]

    monkeypatch.setattr(rounds, "end_instance", real_end)
    answer = operator_api.post(url, json={})
    assert answer.status_code == 503 and answer.json()["detail"]["remaining"] == ["deployment"]
    assert rounds.get(first["flag"]["round_id"])["ended_at"] is not None

    monkeypatch.setattr(manager, "flag_instance_removed", real_removed)
    answer = operator_api.post(url, json={})
    assert answer.status_code == 200 and everything_closed(first)
    assert pve._shutdown_and_destroy_owned.call_count == 1
    results = [e["result"] for e in rounds.audit_log() if e["action"] == "recover_flag_operation"
               and e["result"] != "intent"]
    assert results == ["refused:release_not_recorded:still_open=operation,round,deployment",
                       "released:own_vm_absent:still_open=round,deployment",
                       "already_released:own_vm_absent:still_open=deployment",
                       "already_released:own_vm_absent:records_closed"]


def test_a_retry_after_the_three_faults_does_not_touch_a_new_worker_at_the_same_vmid(pve, operator_api, monkeypatch):
    import sqlite3
    pve.hang = True
    first = manager.do_up(SCENARIO)
    op_id = _active_flag_operation(pve.settings.reservation_db, VMID)["operation_id"]
    real_release = pve._release_flag_operation
    monkeypatch.setattr(pve, "_release_flag_operation", Mock(side_effect=sqlite3.OperationalError("disk I/O error")))
    pve.recover_flag_operation(op_id, destroy=True)
    monkeypatch.setattr(pve, "_release_flag_operation", real_release)
    # Before anyone retried, the operator records the old deployment as stopped by hand and deploys again.
    manager.record(SCENARIO, "down", "stopped", {"backend": "proxmox"})
    pve.guest.files.clear()
    second = manager.do_up(SCENARIO)                          # same VMID, new generation
    assert second["flag"]["state"] == "planted"

    answer = operator_api.post(f"/api/instructor/flag-operations/{op_id}/recover", json={"destroy": True})
    assert answer.status_code == 200 and answer.json()["proof"] == "own_vm_replaced"
    assert rounds.get(first["flag"]["round_id"])["ended_at"] is not None           # the old round is closed
    assert manager._active_proxmox_deployment(SCENARIO) is not None                # the new deployment stays
    assert rounds.get(second["flag"]["round_id"])["ended_at"] is None
    assert pve._shutdown_and_destroy_owned.call_count == 1
