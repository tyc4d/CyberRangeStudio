"""Flag planting on the student lab path: each student's own worker, pinned by what their ``up`` returned."""
import json
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1].parent / "apps" / "api"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import provisioning, store, store_auth  # noqa: E402
from app.deploy import manager  # noqa: E402
from app.deploy.backends.proxmox import ProxmoxBackendError, _placement_lock, _reservation  # noqa: E402
from app.flags import planter, profiles, rounds  # noqa: E402
from app.flags.test_planter import FakeGuest, host, plan_with  # noqa: E402
from app.planner.topology import connections_digest  # noqa: E402
from test_student_labs import SCN, FakeFarm, farm as base_farm, settle, state, student  # noqa: E402,F401


class FlagFarm(FakeFarm):
    """FakeFarm plus the fenced guest session, with the real backend's reservation and generation rule."""

    def __init__(self, tmp):
        super().__init__(tmp)
        self.guests, self.fences, self.fault = {}, [], None

    @contextmanager
    def fenced_guest_session(self, scenario_id, *, vmid, host_id, generation_id):
        self.fences.append((scenario_id, vmid, host_id))
        with _placement_lock(self.settings.reservation_db) as db:
            held = _reservation(db, vmid)
            if (held is None or held["scenario_id"] != scenario_id or held["host_id"] != host_id
                    or held["state"] != "active" or held["generation_id"] != generation_id):
                raise ProxmoxBackendError("fenced guest session requires its matching active reservation generation")
            guest = self.guests.setdefault(vmid, FakeGuest())
            guest.fault = self.fault

            def run(service_id, argv, timeout=60):
                code, out, err = guest.run(service_id, argv)
                return {"exitcode": code, "stdout": out, "stderr": err}
            yield run


@pytest.fixture
def farm(base_farm, tmp_path):      # noqa: F811
    fake = FlagFarm(tmp_path)
    provisioning.set_backend_factory(lambda: fake)
    plan = plan_with(host("web", "oss-nginx"))
    plan["approval"] = {"approved": True, "connections_digest": connections_digest(plan),
                        "placement_digest": profiles.placement_digest(plan)}
    store.create({"id": SCN, "name": "lab", "ir_version": 1, "actions": [], "relations": [], "services": [],
                  "environment_plan": plan})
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
    assert record["details"]["result"]["flag"]["state"] == "planted" and "lab_nonce" not in json.dumps(record)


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
    monkeypatch.setattr(planter, "approved_placement", lambda sid: (_ for _ in ()).throw(RuntimeError("boom")))
    alice = student("alice")
    assert start(alice)["state"] == "ready"
    with pytest.raises(store_auth.FlagNotReady):
        store_auth.submit_flag(alice, SCN, "CR{" + "0" * 32 + "}")
