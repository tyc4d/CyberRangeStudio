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
                                         _active_flag_operation, _placement_lock, _reservation,
                                         _write_flag_operation)
from app.deploy.backends.test_kali_lab import KALI, LAB, SCN, Farm, up
from app.deploy.pve_client import PROTECTED_VMIDS, PveClient, PveError, PveSettings, _request_summary
from app.flags import planter, profiles, rounds
from app.flags.test_planter import FLAG_RE, FakeGuest, host, plan_with
from app.planner.topology import connections_digest

TARGET_HOST = pve_access.kali_vm_host_ids(LAB)[pve_access.ROLE_TARGET]
KALI_HOST = pve_access.kali_vm_host_ids(LAB)[pve_access.ROLE_ATTACKER]
FLAG = "CR{" + "ab" * 16 + "}"
WRITE = ["sh", "-c", planter._FILE_WRITE]
READ = ["sh", "-c", planter._FILE_READ]


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


class FlagFarm(Farm):
    """Farm whose guests also run the planter's ``docker compose exec`` commands, per VM.

    ``hang`` makes the next flag command never report an exit (the connection to PVE is lost while it
    runs); ``exited`` says which guest pids have finished since; ``cut`` marks output as truncated."""

    def __init__(self, settings):
        super().__init__(settings)
        self.guests: dict[int, FakeGuest] = {}
        self.stdin: str | None = None
        self.hang, self.cut = False, False
        self.hung: set[int] = set()

    def answer(self, method, path, params, data, record):
        if path.endswith("/agent/exec"):
            self.stdin = data.get("input-data")
        if path.endswith("/agent/exec-status") and int(params["pid"]) in self.hung:
            raise PveError("PVE request failed: timed out")
        result = super().answer(method, path, params, data, record)
        if path.endswith("/agent/exec") and self.hang and "exec" in data["command"]:
            self.hang = False
            self.hung.add(result["pid"])
        if path.endswith("/agent/exec-status") and self.cut:
            result["out-truncated"] = True
        return result

    def guest(self, vmid, vm, command):
        if command[:1] == ["/usr/bin/timeout"]:
            assert command[1] == "-k" and command[4:6] == ["/usr/bin/docker", "compose"], command[:6]
            inner = command[4:]
            if "exec" in inner:
                at = inner.index("exec")
                assert inner[at + 1] == "-T"
                code, out, _ = self.guests.setdefault(vmid, FakeGuest()).run(inner[at + 2], inner[at + 3:], self.stdin)
                return code, out
            if inner[-3:-1] == ["ps", "-q"]:
                return 0, self.guests.setdefault(vmid, FakeGuest()).container_id(inner[-1]) + "\n"
        return super().guest(vmid, vm, command)

    def flag_execs(self):
        return [vmid for vmid, command in self.execs if command[:1] == ["/usr/bin/timeout"] and "exec" in command]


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
        assert guest.container_id("web") == "cid-web"
        assert guest.run("web", WRITE, 30, input_data=FLAG)["exitcode"] == 0
        answer = guest.run("web", READ, 30)
        assert (answer["stdout"], answer["truncated"]) == (FLAG + "\n", False)
    assert farm.flag_execs() == [result["target_vmid"]] * 2 and list(farm.guests) == [result["target_vmid"]]
    command = next(command for _, command in farm.execs if "exec" in command)
    assert command[:4] == ["/usr/bin/timeout", "-k", "5", "30"]            # a hard stop inside the guest
    assert command[command.index("exec"):][:3] == ["exec", "-T", "web"]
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
        transport=backend, services=frozenset({"web", "attacker"}), **identity(result, **changes))


def test_a_kali_lab_flag_is_planted_in_the_target_and_reset_is_reported_unsupported(lab, tmp_path, monkeypatch):
    backend, farm, result = lab
    install_planted_scenario(tmp_path, monkeypatch, SCN)
    planted = planter.plant_lab(kali_context(backend, result), planter.prepare(SCN))
    assert planted["state"] == "planted" and list(farm.guests) == [result["target_vmid"]]
    assert rounds.for_lab("lab-k")["reset_supported"] is False

    # The generic worker reset refuses a kali-lab VM; nothing pretends that it worked.
    with pytest.raises(ProxmoxBackendError):
        backend.reset(SCN, vmid=result["target_vmid"], host_id=TARGET_HOST)
    # The Kali VM as "target" is refused by the backend; nothing is written into it.
    wrong = planter.plant_lab(
        kali_context(backend, result, "lab-k2", vmid=result["vmid"], host_id=KALI_HOST,
                     generation_id=result["generation_id"]), planter.prepare(SCN))
    assert (wrong["state"], wrong["error_code"]) == ("failed", planter.E_CONTEXT)
    assert result["vmid"] not in farm.guests


# ----------------------------------------------------------------------------- critical 2: unfinished commands

def test_a_command_that_did_not_return_blocks_teardown_and_new_sessions_until_it_is_proven_finished(lab, tmp_path,
                                                                                                    monkeypatch):
    backend, farm, result = lab
    install_planted_scenario(tmp_path, monkeypatch, SCN)
    target = result["target_vmid"]
    farm.hang = True                                          # PVE stops answering while the write runs
    unknown = planter.plant_lab(kali_context(backend, result), planter.prepare(SCN))
    assert (unknown["state"], unknown["placement_verified"]) == ("unknown", False)
    operation = _active_flag_operation(backend.settings.reservation_db, target)
    assert operation["state"] == "uncertain" and operation["pid"] in farm.hung

    # Nothing treats the lab as free: no retry and no new flag session while the command may still run.
    writes = len(farm.flag_execs())
    again = planter.replant_lab("lab-k", transport=backend)
    assert (again["state"], again["error_code"]) == ("unknown", planter.E_UNRESOLVED)
    with pytest.raises(FlagOperationUnresolved):
        with backend.fenced_guest_session(SCN, **identity(result)):
            pass
    assert len(farm.flag_execs()) == writes

    farm.hung.clear()                                         # QGA answers again: the process has exited
    assert backend.resolve_flag_operation(target) is None
    assert planter.replant_lab("lab-k", transport=backend)["state"] == "planted"

    # The same for teardown: refused, both VMs and the reservations stay, until the command is finished.
    farm.hang = True
    assert planter.replant_lab("lab-k", transport=backend)["state"] == "unknown"
    stopped = backend.down_kali_lab(SCN, host_id=LAB)
    assert stopped["ok"] is False and target in farm.vms and "flag operation" in json.dumps(stopped)
    with _placement_lock(backend.settings.reservation_db) as db:
        assert _reservation(db, target) is not None
    farm.hung.clear()
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"] is True and target not in farm.vms


def test_an_operation_without_a_pid_is_only_finished_after_the_guest_side_time_limit(lab):
    """The API died between sending the command and learning its pid."""
    backend, farm, result = lab
    database, target = backend.settings.reservation_db, result["target_vmid"]

    def crashed(deadline_at):
        _write_flag_operation(database, "DELETE FROM pve_flag_operations", ())
        _write_flag_operation(
            database, "INSERT INTO pve_flag_operations(operation_id, scenario_id, host_id, vmid, generation_id, state, "
            "pid, deadline_at, updated_at) VALUES('op', ?, ?, ?, ?, 'running', NULL, ?, 'then')",
            (SCN, TARGET_HOST, target, result["target_generation_id"], deadline_at))

    crashed(time.time() + 60)
    assert backend.resolve_flag_operation(target)["operation_id"] == "op"
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"] is False and target in farm.vms
    crashed(time.time() - 1)                                  # just past the limit: still inside the margin
    assert backend.resolve_flag_operation(target) is not None
    crashed(time.time() - proxmox._FLAG_OPERATION_MARGIN - 1)
    assert backend.resolve_flag_operation(target) is None
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"] is True and target not in farm.vms


# ----------------------------------------------------------------------------- high 6 / high 4: transport

def test_output_that_qga_cut_off_is_reported_and_never_counts_as_a_read_back(lab, tmp_path, monkeypatch):
    backend, farm, result = lab
    install_planted_scenario(tmp_path, monkeypatch, SCN)
    farm.cut = True
    with backend.fenced_guest_session(SCN, **identity(result)) as guest:
        guest.run("web", WRITE, 30, input_data=FLAG)
        assert guest.run("web", READ, 30)["truncated"] is True
    farm.guests.clear()
    outcome = planter.plant_lab(kali_context(backend, result), planter.prepare(SCN))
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
        {"exited": backend.exited} if path.endswith("exec-status") else
        {"description": f"compose_sha256={digest}"})}

    def guest_exec(vmid, command, input_data=None, on_pid=None, **_):
        if command[:1] != ["/usr/bin/timeout"]:
            return {"exitcode": 0}
        inner = command[4:]
        if inner[-3:-1] == ["ps", "-q"]:
            return {"exitcode": 0, "stdout": backend.guest.container_id(inner[-1]) + "\n", "stderr": ""}
        at = inner.index("exec")
        if backend.hang:
            backend.hang = False
            raise ProxmoxBackendError("guest process exceeded timeout")
        code, out, err = backend.guest.run(inner[at + 2], inner[at + 3:], input_data)
        return {"exitcode": code, "stdout": out, "stderr": err, "truncated": False}

    ps = {"exitcode": 0, "stdout": json.dumps({"Service": "web", "State": "running", "Health": "healthy"})}
    for name, value in {
            "preflight": {"ok": True, "checks": {"template_source": {
                "source_sha256": "a" * 64, "source_commit": "c", "host_id": "h"}}},
            "bridge_v1_report": {"checked": True, "ok": True},
            "_next_vmid": VMID, "_clone_worker": None, "_owned_write": None, "_wait_qga": None, "_wait_stopped": None,
            "_get": {"status": "running"}, "_training_reset_gate": None, "_guest_write": None,
            "isolation_report": ISOLATED, "_compose_ps": ps, "_shutdown_and_destroy_owned": None}.items():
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

    # The guest-side time limit is long past and no pid was learned: the command is finished.
    _write_flag_operation(pve.settings.reservation_db, "UPDATE pve_flag_operations SET deadline_at=?",
                          (time.time() - proxmox._FLAG_OPERATION_MARGIN - 1,))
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
    assert {command[command.index("exec") + 2] for command in flag_commands(pve)} == {"web"}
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
