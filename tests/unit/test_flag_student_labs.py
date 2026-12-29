"""Flag planting on the student lab path: each student's own worker, pinned by what their ``up`` returned."""
import hashlib
import json
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1].parent / "apps" / "api"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import provisioning, store, store_auth  # noqa: E402
from app.deploy import manager  # noqa: E402
from app.deploy.backends.proxmox import ProxmoxBackendError, _placement_lock, _reservation  # noqa: E402
from app.flags import planter, profiles, rounds  # noqa: E402
from app.flags.test_planter import FakeGuest, host, plan_with  # noqa: E402
from app.planner.topology import connections_digest  # noqa: E402
from test_student_labs import COMPOSE, SCN, FakeFarm, farm as base_farm, settle, state, student  # noqa: E402,F401


class FlagFarm(FakeFarm):
    """FakeFarm plus the fenced guest session, with the real backend's identity rule: the active reservation,
    its generation, the worker's creation nonce and the Compose it was deployed with."""

    def __init__(self, tmp):
        super().__init__(tmp)
        self.guests, self.fences, self.fault, self.nonces = {}, [], None, {}

    def up(self, scenario_id, compose_yaml, **kwargs):
        outcome = super().up(scenario_id, compose_yaml, **kwargs)
        if outcome.get("ok"):
            self.nonces[outcome["vmid"]] = f"nonce-{outcome['vmid']}-{outcome['generation_id'][:6]}"
            outcome.update(creation_nonce=self.nonces[outcome["vmid"]],
                           compose_sha256=hashlib.sha256(compose_yaml.encode()).hexdigest())
        return outcome

    @contextmanager
    def fenced_guest_session(self, scenario_id, *, vmid, host_id, generation_id, role, nonce_sha256, compose_sha256):
        self.fences.append((scenario_id, vmid, host_id))
        with _placement_lock(self.settings.reservation_db) as db:
            held = _reservation(db, vmid)
            if (held is None or held["scenario_id"] != scenario_id or held["host_id"] != host_id
                    or held["state"] != "active" or held["generation_id"] != generation_id or role != "worker"
                    or hashlib.sha256(self.nonces.get(vmid, "").encode()).hexdigest() != nonce_sha256
                    or compose_sha256 != hashlib.sha256(COMPOSE.encode()).hexdigest()):
                raise ProxmoxBackendError("fenced guest session requires this lab's full identity")
            guest = self.guests.setdefault(vmid, FakeGuest())
            guest.fault = self.fault

            def run(service_id, argv, timeout=60, input_data=None):
                code, out, err = guest.run(service_id, argv, input_data)
                return {"exitcode": code, "stdout": out, "stderr": err}
            yield SimpleNamespace(run=run, container_id=guest.container_id)


@pytest.fixture
def farm(base_farm, tmp_path):      # noqa: F811
    fake = FlagFarm(tmp_path)
    provisioning.set_backend_factory(lambda: fake)
    plan = plan_with(host("web", "oss-nginx"))
    plan["approval"] = {"approved": True, "connections_digest": connections_digest(plan),
                        "placement_digest": profiles.placement_digest(plan)}
    store.create({"id": SCN, "name": "lab", "ir_version": 1, "actions": [], "relations": [], "services": [],
                  "environment_plan": plan})
    store_auth.record_flag_approval(SCN, placement_digest=profiles.placement_digest(plan),
                                    connections_digest=connections_digest(plan), ir_version=1, approved_by=1)
    store_auth.ensure_planted_exercise(SCN, title="lab", objective_id=plan["scoring_objective_id"],
                                       placement_digest=profiles.placement_digest(plan))
    fake.tmp = tmp_path
    return fake


def start(uid):
    provisioning.start_lab(uid)
    settle()
    return next(lab for lab in provisioning.list_live() if lab["student_id"] == uid)


def flag_in(farm, vmid):
    (flag,) = farm.guests[vmid].planted
    return flag


def test_each_students_flag_goes_into_their_own_worker_and_only_scores_for_them(farm):
    alice, bob = student("alice"), student("bob")
    labs = {uid: start(uid) for uid in (alice, bob)}
    assert [labs[uid]["state"] for uid in (alice, bob)] == ["ready", "ready"]
    assert all(labs[uid]["flag"]["state"] == "planted" for uid in labs)

    # One fence per lab, on that lab's own VMID and host id. Nothing looked up "the scenario's worker".
    assert sorted(farm.fences) == sorted((SCN, labs[uid]["vmid"], f"lab-s{uid}") for uid in labs)
    flags = {uid: flag_in(farm, labs[uid]["vmid"]) for uid in labs}
    assert flags[alice] != flags[bob]
    assert store_auth.submit_flag(alice, SCN, flags[bob])["correct"] is False
    assert store_auth.submit_flag(alice, SCN, flags[alice])["correct"] is True
    assert store_auth.submit_flag(bob, SCN, flags[alice])["correct"] is False

    # No flag in the lab table, the deployment records or the student's view of the lab.
    kept = b"\n".join(p.read_bytes() for p in farm.tmp.iterdir() if p.is_file() and p.name != "flag-keys.json")
    for flag in flags.values():
        assert flag.encode() not in kept
        assert flag not in json.dumps(provisioning.lab_view(alice)) + json.dumps(provisioning.list_live())
    record = next(r for r in manager.records(SCN) if r["action"] == "lab_up")
    assert record["details"]["result"]["flag"]["state"] == "planted"
    for hidden in ("lab_nonce", "creation_nonce", *farm.nonces.values()):          # the nonces are never recorded
        assert hidden not in json.dumps(manager.records(SCN)) and hidden.encode() not in kept


def test_the_manager_record_of_the_scenario_cannot_stand_in_for_a_students_worker(farm):
    """An instructor deployment of the same scenario exists; the student's flag still goes to the student's VM."""
    manager.record(SCN, "up", "running", {"backend": "proxmox", "vmid": 900555, "host_id": "worker",
                                          "generation_id": "f" * 32})
    lab = start(student("alice"))
    assert lab["vmid"] != 900555 and [fence[1] for fence in farm.fences] == [lab["vmid"]]
    assert 900555 not in farm.guests


def test_a_lab_whose_flag_failed_is_still_ready_and_cannot_be_scored(farm):
    alice, bob = student("alice"), student("bob")
    good = start(bob)
    farm.fault = "wrong_value"
    lab = start(alice)
    assert lab["state"] == "ready" and state(alice) == "ready"
    assert (lab["flag"]["state"], lab["flag"]["error_code"]) == ("failed", "readback_mismatch")
    with pytest.raises(store_auth.FlagNotReady):             # another student's planted lab does not help
        store_auth.submit_flag(alice, SCN, flag_in(farm, good["vmid"]))


def test_a_worker_of_another_generation_is_refused_before_any_write(farm, monkeypatch):
    real_up = FakeFarm.up

    def stale_up(self, *args, **kwargs):
        outcome = real_up(self, *args, **kwargs)
        return {**outcome, "generation_id": "0" * 32}        # e.g. the VMID was reused by a newer reservation

    monkeypatch.setattr(FlagFarm, "up", stale_up)
    lab = start(student("alice"))
    assert (lab["flag"]["state"], lab["flag"]["error_code"]) == ("failed", "lab_context_rejected")
    assert farm.guests == {}


def test_stop_and_start_opens_a_new_round_and_ends_the_old_one(farm):
    alice = student("alice")
    first = start(alice)
    old = flag_in(farm, first["vmid"])
    old_round = first["flag"]["round_id"]
    provisioning.stop_lab(alice)
    settle()
    assert rounds.get(old_round)["ended_at"] is not None
    farm.guests.clear()

    second = start(alice)
    new = flag_in(farm, second["vmid"])
    assert second["flag"]["round_id"] != old_round and new != old
    assert store_auth.submit_flag(alice, SCN, old)["correct"] is False
    assert store_auth.submit_flag(alice, SCN, new)["correct"] is True


def test_a_typed_exercise_starts_labs_without_any_planting(farm):
    store_auth.upsert_exercise(SCN, flag="FLAG{typed}")
    lab = start(student("alice"))
    assert lab["state"] == "ready" and lab["flag"] is None and farm.fences == []


def test_planting_never_raises_into_provisioning(farm, monkeypatch):
    monkeypatch.setattr(planter, "plant_and_verify", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    alice = student("alice")
    assert start(alice)["state"] == "ready"
    with pytest.raises(store_auth.FlagNotReady):
        store_auth.submit_flag(alice, SCN, "CR{" + "0" * 32 + "}")


# ----------------------------------------------------------------------------- review counter-examples

def test_a_worker_whose_creation_nonce_does_not_match_gets_nothing_written(farm, monkeypatch):
    """Critical 1 on the student path: same VMID, same reservation generation, another VM behind it."""
    real_up = FlagFarm.up

    def replaced(self, *args, **kwargs):
        outcome = real_up(self, *args, **kwargs)
        self.nonces[outcome["vmid"]] = "the-nonce-of-another-vm"       # what the live VM now carries
        return outcome

    monkeypatch.setattr(FlagFarm, "up", replaced)
    lab = start(student("alice"))
    assert lab["state"] == "ready"
    assert (lab["flag"]["state"], lab["flag"]["placement_verified"], lab["flag"]["error_code"]) == (
        "failed", False, "lab_context_rejected")
    assert farm.guests == {}


def test_a_stopped_lab_stops_scoring_at_once_also_for_a_first_submission(farm):
    """High 3 through the real lab service: stop, then submit the flag that really was in that lab."""
    alice = student("alice")
    lab = start(alice)
    flag = flag_in(farm, lab["vmid"])
    assert store_auth.exercise_score(alice, SCN)["flag_state"] == "planted"

    farm.gate = __import__("threading").Event()                 # hold the teardown: the lab is "stopping"
    provisioning.stop_lab(alice)
    assert store_auth.exercise_score(alice, SCN)["flag_state"] == "planned"
    with pytest.raises(store_auth.FlagNotReady):
        store_auth.submit_flag(alice, SCN, flag)
    farm.gate.set()
    settle()
    assert state(alice) == "none"
    with pytest.raises(store_auth.FlagNotReady):                # stopped, and no new round yet
        store_auth.submit_flag(alice, SCN, flag)
    assert store_auth.list_submissions(alice) == []


def test_a_planted_exercise_whose_approval_is_gone_builds_no_lab(farm):
    """High 2: the approval is checked again when the lab is really started, not only when it was requested."""
    alice, bob = student("alice"), student("bob")
    store_auth.clear_flag_approval(SCN)
    with pytest.raises(provisioning.LabError) as refused:
        provisioning.start_lab(alice)
    assert refused.value.code == "not_ready" and farm.reservations() == []

    # Approved when requested, withdrawn while the lab waits for the backend: still no VM is built.
    store_auth.record_flag_approval(SCN, placement_digest=profiles.placement_digest(store.get(SCN)["environment_plan"]),
                                    connections_digest=connections_digest(store.get(SCN)["environment_plan"]),
                                    ir_version=1, approved_by=1)
    with provisioning._BACKEND_LOCK:
        provisioning.start_lab(bob)
        store_auth.clear_flag_approval(SCN)
    settle()
    view = provisioning.lab_view(bob)
    assert (view["state"], view["error_code"]) == ("error", "not_ready")
    assert farm.reservations() == [] and not [c for c in farm.calls if c[0] == "up"]


def test_starting_again_while_ready_proves_the_flag_again(farm):
    """High 3: the containers restarted (the tmpfs is empty). A repeated start must not keep showing planted."""
    alice = student("alice")
    lab = start(alice)
    flag = flag_in(farm, lab["vmid"])
    farm.guests[lab["vmid"]].files.clear()                      # the container was recreated
    farm.fault = "lost"                                         # ... and writes do not stick this time
    with provisioning._BACKEND_LOCK:                            # the re-check has to wait for the backend
        provisioning.start_lab(alice)
        provisioning.start_lab(alice)                           # asking again adds no second re-check
        # Already now, before the re-check ran, the old read-back does not count and the old flag does not score.
        assert store_auth.exercise_score(alice, SCN)["flag_state"] == "unknown"
        with pytest.raises(store_auth.FlagNotReady):
            store_auth.submit_flag(alice, SCN, flag)
    settle()
    assert len(farm.fences) == 2                                # the first plant and exactly one re-check
    assert provisioning.list_live()[0]["flag"]["state"] == "failed"
    assert store_auth.exercise_score(alice, SCN)["flag_state"] == "failed"      # closed until planted again
    with pytest.raises(store_auth.FlagNotReady):
        store_auth.submit_flag(alice, SCN, flag)

    farm.fault = None
    provisioning.start_lab(alice)
    settle()
    assert store_auth.exercise_score(alice, SCN)["flag_state"] == "planted"
    assert flag_in(farm, lab["vmid"]) == flag and store_auth.submit_flag(alice, SCN, flag)["correct"] is True


def test_a_backend_error_that_holds_a_flag_is_not_kept_in_the_lab_record(farm):
    """High 4: the backend's failure text echoes guest output."""
    leak = "CR{" + "ab" * 16 + "}"
    farm.up_fail = f"guest said {leak}"
    alice = student("alice")
    provisioning.start_lab(alice)
    settle()
    kept = b"\n".join(p.read_bytes() for p in farm.tmp.iterdir() if p.is_file() and p.name != "flag-keys.json")
    assert leak.encode() not in kept and leak not in json.dumps(manager.records(SCN))


# ----------------------------------------------------------------------------- second review

def test_a_planted_exercise_whose_plan_has_no_flag_contract_builds_no_lab(farm):
    """High 2: the plan was replaced by one without the contract; the exercise still says "planted"."""
    ir = store.get(SCN)
    for key in ("objectives", "scoring_objective_id"):
        ir["environment_plan"].pop(key)
    ir["environment_plan"]["approval"].pop("placement_digest")
    store.update(SCN, ir, note="legacy plan")
    with pytest.raises(provisioning.LabError) as refused:
        provisioning.start_lab(student("alice"))
    assert refused.value.code == "not_ready" and farm.reservations() == [] and farm.fences == []


def test_the_compose_and_the_approval_of_a_lab_come_from_one_version(farm, monkeypatch):
    """High 1: between reading the Compose and reading the approval the scenario is replaced by another
    approved plan with the same service name. The lab is built from one version or not at all."""
    from app.iac import generator
    seen = []

    def generated(scenario_id):
        seen.append(store.get(scenario_id)["ir_version"])
        if len(seen) == 2:                                    # the read inside the backend lock, first try
            plan = plan_with(host("web", "oss-postgres", seed_data={"dataset": "synthetic-pii-v1", "synthetic": True}),
                             "db_row")
            plan["approval"] = {"approved": True, "connections_digest": connections_digest(plan),
                                "placement_digest": profiles.placement_digest(plan)}
            changed = {**store.get(scenario_id), "environment_plan": plan}
            saved = store.update(scenario_id, changed, note="another plan", bump_version=True)
            store_auth.record_flag_approval(SCN, placement_digest=profiles.placement_digest(plan),
                                            connections_digest=connections_digest(plan),
                                            ir_version=saved["ir_version"], approved_by=1)
        return {"compose": COMPOSE + f"# generated for version {store.get(scenario_id)['ir_version']}\n", "report": {}}

    monkeypatch.setattr(generator, "get_generated", generated)
    alice = student("alice")
    lab = start(alice)
    up_call = next(c for c in farm.calls if c[0] == "up")
    assert lab["state"] == "ready" and len(seen) == 3          # start, then twice inside the lock
    # The Compose that went to up is the one of the version the approval was read with: never a mix.
    from app.flags import rounds as flag_rounds
    row = flag_rounds.get(lab["flag"]["round_id"])
    assert row["ir_version"] == store.get(SCN)["ir_version"] == 2
    assert row["compose_source_sha256"] == hashlib.sha256(
        (COMPOSE + "# generated for version 2\n").encode()).hexdigest()
    assert json.loads(row["placement_json"])["profile"] == "postgres-synthetic-row-v1" and up_call


def test_a_cleanup_error_that_holds_a_flag_and_its_place_is_not_stored(farm):
    """High 4: the backend's teardown error echoes guest output; recovery fails as well."""
    alice = student("alice")
    lab = start(alice)
    flag = flag_in(farm, lab["vmid"])
    farm.down_fail = 99
    real_down = FlagFarm.down

    def leaking_down(self, scenario_id, *, vmid, host_id):
        self.calls.append(("down", scenario_id, host_id, vmid))
        raise ProxmoxBackendError(f"guest said: cat /tmp/.cr-exercise/flag.txt -> {flag}")

    FlagFarm.down = leaking_down
    try:
        provisioning.stop_lab(alice)
        settle()
    finally:
        FlagFarm.down = real_down
    (live,) = provisioning.list_live()
    assert live["state"] == "teardown_failed" and live["error"]
    everything = b"\n".join(p.read_bytes() for p in farm.tmp.iterdir() if p.is_file() and p.name != "flag-keys.json")
    # The plan and the lab's own round name the place on purpose (instructor records). Lab and deployment
    # records, and what the lab routes return, must not.
    operational = (farm.tmp / "labs.db").read_bytes() + (farm.tmp / "deployments.db").read_bytes()
    assert flag.encode() not in everything
    for secret in (flag, ".cr-exercise", "flag.txt"):
        assert secret.encode() not in operational and secret not in json.dumps(provisioning.list_live())
        assert secret not in json.dumps(manager.records(SCN)) + json.dumps(provisioning.lab_view(alice))


def test_a_lab_whose_cleanup_ran_out_of_attempts_can_be_retried_by_the_operator(farm):
    """Critical 2: five failed teardowns, then the backend recovers. Nothing retried it; the operator can."""
    alice = student("alice")
    lab = start(alice)
    farm.down_fail = 99
    provisioning.stop_lab(alice)
    settle()
    for _ in range(provisioning._MAX_CLEANUP_ATTEMPTS + 2):
        provisioning.sweep(reap=False)
        settle()
    (stuck,) = provisioning.list_live()
    assert (stuck["state"], stuck["cleanup_attempts"]) == ("teardown_failed", provisioning._MAX_CLEANUP_ATTEMPTS)
    downs = len([c for c in farm.calls if c[0] == "down"])
    farm.down_fail = 0                                          # the backend works again
    provisioning.sweep(reap=False)
    settle()
    assert len([c for c in farm.calls if c[0] == "down"]) == downs and provisioning.capacity()["in_use"] == 1

    assert provisioning.retry_cleanup("no-such-lab") == {"found": False, "retried": False, "state": None}
    assert provisioning.retry_cleanup(lab["lab_id"])["retried"] is True
    settle()
    assert provisioning.list_live() == [] and farm.reservations() == [] and provisioning.capacity()["in_use"] == 0
    assert provisioning.retry_cleanup(lab["lab_id"])["retried"] is False          # nothing left to retry


# ----------------------------------------------------------------------------- third review

def test_a_re_check_whose_void_cannot_be_written_still_refuses_the_old_flag(farm, monkeypatch):
    """High 3: the containers restarted, the student asks for the lab again, the write that voids the old
    read-back fails with a database error, and the background re-check has not run yet."""
    import sqlite3
    from app.flags import rounds as flag_rounds
    alice = student("alice")
    lab = start(alice)
    flag = flag_in(farm, lab["vmid"])
    farm.guests[lab["vmid"]].files.clear()
    real = flag_rounds.set_state
    monkeypatch.setattr(flag_rounds, "set_state",
                        lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
    with provisioning._BACKEND_LOCK:                            # the re-check waits
        assert provisioning.start_lab(alice)["state"] == "ready"
        with pytest.raises(store_auth.FlagNotReady):
            store_auth.submit_flag(alice, SCN, flag)
        assert store_auth.exercise_score(alice, SCN)["flag_state"] == "unknown"
        monkeypatch.setattr(flag_rounds, "set_state", real)
    settle()
    assert store_auth.submit_flag(alice, SCN, flag_in(farm, lab["vmid"]))["correct"] is True      # proven again


def test_kali_ports_come_from_the_scenario_version_of_the_snapshot(farm):
    """High 1: the ports a kali-lab publishes are derived from the same scenario version as its Compose."""
    snapshot = {"environment_plan": {
        "hosts": [{"id": "attacker", "role": "attacker", "networks": ["external"]},
                  {"id": "web", "role": "web", "networks": ["external"], "services": [{"name": "w", "port": 80}]}],
        "connections": [{"from_host": "attacker", "to_host": "web", "port": 80, "protocol": "tcp"}]}}
    later = store.get(SCN)                                      # the stored scenario says something else by now
    later["environment_plan"]["connections"] = [{"from_host": "attacker", "to_host": "web", "port": 443,
                                                 "protocol": "tcp"}]
    store.update(SCN, later, note="edit")
    assert [p["port"] for p in provisioning._target_ports(SCN, COMPOSE, snapshot)] == [80]
    assert [p["port"] for p in provisioning._target_ports(SCN, COMPOSE)] == [443]


# ----------------------------------------------------------------------------- fourth review

def test_a_stale_flag_does_not_score_after_a_failed_void_write_and_an_api_restart(farm, monkeypatch):
    """Critical 1 through the lab service: the containers restarted, the student asks for the lab again,
    the row update that voids the old read-back fails, the re-check has not run, and the API restarts."""
    import importlib
    import sqlite3
    from app.flags import rounds as flag_rounds
    alice = student("alice")
    lab = start(alice)
    flag = flag_in(farm, lab["vmid"])
    farm.guests[lab["vmid"]].files.clear()
    real = flag_rounds.set_state
    monkeypatch.setattr(flag_rounds, "set_state",
                        lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
    with provisioning._BACKEND_LOCK:                            # the background re-check cannot run yet
        assert provisioning.start_lab(alice)["state"] == "ready"
        monkeypatch.setattr(flag_rounds, "set_state", real)
        assert flag_rounds.get(lab["flag"]["round_id"])["state"] == "planted"      # the row was never updated
        for moment in ("same process", "after a restart"):
            with pytest.raises(store_auth.FlagNotReady):
                store_auth.submit_flag(alice, SCN, flag)
            assert store_auth.exercise_score(alice, SCN)["flag_state"] == "unknown", moment
            importlib.reload(flag_rounds)                       # a new API process: nothing kept in memory
    settle()


def test_a_re_check_does_not_start_when_the_void_cannot_be_written_at_all(farm, monkeypatch):
    from app.flags import rounds as flag_rounds
    alice = student("alice")
    lab = start(alice)
    fences = len(farm.fences)
    monkeypatch.setattr(flag_rounds, "mark_void", lambda *a: (_ for _ in ()).throw(OSError("no space left")))
    assert provisioning.start_lab(alice)["state"] == "ready"
    settle()
    assert len(farm.fences) == fences and farm.guests[lab["vmid"]].planted      # the lab was not touched


def test_closing_a_removed_instance_never_stops_a_newer_lab_at_the_same_vmid(farm):
    """Critical 2: the lab to close is named by the removed instance's own lab id, not found by VMID."""
    alice = student("alice")
    lab = start(alice)
    assert provisioning.instance_removed("the-lab-that-was-removed", lab["vmid"]) is None
    assert state(alice) == "ready"
    assert provisioning.instance_removed(lab["lab_id"], lab["vmid"] + 1) is None and state(alice) == "ready"
    assert provisioning.instance_removed(lab["lab_id"], lab["vmid"]) == lab["lab_id"]
    assert provisioning.instance_removed(lab["lab_id"], lab["vmid"]) in (lab["lab_id"], None)      # again: harmless
    settle()
    assert state(alice) == "none"


def test_a_cleanup_error_in_plain_words_does_not_name_the_flag_host(farm):
    """High 4: "the flag is on web" in a teardown error of this lab."""
    alice = student("alice")
    lab = start(alice)
    real_down = FlagFarm.down

    def leaking_down(self, scenario_id, *, vmid, host_id):
        self.calls.append(("down", scenario_id, host_id, vmid))
        raise ProxmoxBackendError("guest said: the flag is on web in that file")

    FlagFarm.down = leaking_down
    try:
        provisioning.stop_lab(alice)
        settle()
    finally:
        FlagFarm.down = real_down
    (live,) = provisioning.list_live()
    assert live["state"] == "teardown_failed" and "guest said" in live["error"] and "on web" not in live["error"]
    operational = (farm.tmp / "labs.db").read_bytes() + (farm.tmp / "deployments.db").read_bytes()
    assert b"on web" not in operational and "on web" not in json.dumps(manager.records(SCN))


# ----------------------------------------------------------------------------- sixth review

class RemovedByOperator:
    """The lab backend, plus a recovery that reports: this operation's own VM is gone and it is released."""

    def __init__(self, farm, lab):
        self.farm, self.lab = farm, lab

    def __getattr__(self, name):
        return getattr(self.farm, name)

    def recover_flag_operation(self, operation_id, *, destroy=False):
        return {"found": True, "released": True, "removed": True, "proof": "own_vm_destroyed", "vmid": self.lab["vmid"],
                "scenario_id": SCN, "host_id": f"lab-s{self.lab['student_id']}", "operation_id": operation_id,
                "generation_id": self.lab["generation_id"], "lab_host_id": None}


def operator_client():
    from fastapi.testclient import TestClient
    from app.main import app
    store_auth.create_user("teach", "pw", "instructor")
    token = store_auth.create_session(store_auth.get_user_by_username("teach")["id"])["token"]
    return TestClient(app, headers={"Authorization": f"Bearer {token}"})


def lab_state(lab_id):
    return provisioning._row(lab_id)["state"]


def test_recovery_is_not_a_success_while_the_students_lab_is_only_stopping(farm, monkeypatch):
    """Sixth review: the operator removed the VM, the lab was ready, its teardown has been started but is
    not finished. The answer must name the lab as still open, and become 200 only once it is closed."""
    alice = student("alice")
    lab = start(alice)
    provisioning.set_backend_factory(lambda: RemovedByOperator(farm, lab))
    teach = operator_client()
    url = f"/api/instructor/flag-operations/{'a' * 32}/recover"

    farm.down_fail = 99                                         # the lab's own teardown cannot finish yet
    answer = teach.post(url, json={"destroy": True})
    assert answer.status_code == 503, answer.text
    assert answer.json()["detail"]["code"] == "recovery_not_finished"
    assert answer.json()["detail"]["remaining"] == ["lab"] and lab_state(lab["lab_id"]) != "stopped"
    assert provisioning.capacity()["in_use"] == 1               # and it still holds its slot

    provisioning._update(lab["lab_id"], state="stopping")       # a teardown is on its way (the review's state)
    answer = teach.post(url, json={"destroy": True})
    assert answer.status_code == 503 and answer.json()["detail"]["remaining"] == ["lab"]
    assert lab_state(lab["lab_id"]) == "stopping"

    farm.down_fail = 0                                          # the teardown can finish now
    provisioning._update(lab["lab_id"], state="teardown_failed")
    answer = teach.post(url, json={"destroy": True})
    assert answer.status_code == 200, answer.text
    assert lab_state(lab["lab_id"]) == "stopped" and provisioning.capacity()["in_use"] == 0
    assert state(alice) == "none"
    assert teach.post(url, json={}).status_code == 200          # asking again: still closed, still 200


@pytest.mark.parametrize("lab_state_now, closes", [
    ("queued", True),              # nothing was built for it: it is simply stopped
    ("provisioning", False),       # being built: only a stop request can be left for it
    ("ready", False),              # its teardown is run at once; here that teardown cannot finish
    ("stopping", False),           # a teardown is on its way; started is not finished
    ("teardown_failed", False),    # a teardown that gave up; here it still cannot finish
    ("stopped", True), ("error", True)])
def test_every_lab_state_that_is_not_an_end_state_keeps_the_recovery_open(farm, lab_state_now, closes):
    alice = student("alice")
    lab = start(alice)
    provisioning.set_backend_factory(lambda: RemovedByOperator(farm, lab))
    teach = operator_client()
    farm.down_fail = 99
    provisioning._update(lab["lab_id"], state=lab_state_now)
    answer = teach.post(f"/api/instructor/flag-operations/{'a' * 32}/recover", json={"destroy": True})
    settle()
    if closes:
        assert answer.status_code == 200, answer.text
        assert lab_state(lab["lab_id"]) in {"stopped", "error"}
    else:
        assert answer.status_code == 503 and "lab" in answer.json()["detail"]["remaining"], answer.text
        assert lab_state(lab["lab_id"]) not in {"stopped", "error"}
    from app.flags import rounds as flag_rounds
    results = [e["result"] for e in flag_rounds.audit_log() if e["action"] == "recover_flag_operation"]
    assert results[0] == "intent" and results[-1].endswith(":records_closed" if closes else ":still_open=lab")
