"""Per-student lab provisioning (student-platform Phase 4): concurrency, capacity, idempotency, lifecycle,
reaper sweep and the /api/student + /api/instructor lab endpoints.

No PVE: the backend is a fake farm that nevertheless uses the REAL concurrency primitives of the
reviewed Proxmox backend: the placement lock (BEGIN EXCLUSIVE on the reservation DB), the
pve_worker_reservations table (PK vmid, UNIQUE(scenario_id, host_id)) and the farm-global access-IP
registry with pve_access.allocate_lease. So "distinct VMIDs and IPs" below is proven on real code.
"""
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api"))

from app import config, provisioning, store, store_auth  # noqa: E402
from app.deploy.backends import pve_access  # noqa: E402
from app.deploy.backends.proxmox import (MAX_WORKER_VMS, ProxmoxBackendError, _clear_reservation,  # noqa: E402
                                         _persist_reservation, _placement_lock, _reservation, _reservations)
from app.deploy.backends.pve_access import AccessSettings, StudentKey  # noqa: E402
from app.deploy.pve_client import PROTECTED_VMIDS  # noqa: E402
from app.iac import generator  # noqa: E402
from app.main import app  # noqa: E402

SCN = "scn-lab"
COMPOSE = yaml.safe_dump({
    "name": f"cr-demo-{SCN}",
    "services": {"attacker": {"image": "alpine:3", "networks": ["external"]},
                 "web": {"image": "nginx:1", "networks": ["external", "internal"]},
                 "db": {"image": "postgres:16", "networks": ["internal"]}},
    "networks": {"external": {"internal": True}, "internal": {"internal": True}},
})


class FakeFarm:
    """ProxmoxBackend stand-in: real reservation DB + real access-IP registry, fake PVE."""

    def __init__(self, tmp: Path, delay: float = 0.02):
        self.settings = SimpleNamespace(reservation_db=str(tmp / "reservations.sqlite3"), mode="live")
        self.access = AccessSettings(enabled=True, bridge="vmbr991", subnet="10.99.0.0/24",
                                     bastion_ip="10.99.0.2", registry=str(tmp / "registry.sqlite3"))
        self.delay = delay
        self.farm: dict[int, tuple[str, str]] = {}
        self.calls: list[tuple] = []
        self.up_fail: str | None = None
        self.down_fail = 0
        self.gate: threading.Event | None = None
        self.in_up = 0
        self.max_in_up = 0
        self._count = threading.Lock()

    def up(self, scenario_id, compose_yaml, *, host_id, attach_lab_network, compose_sha256, deploy_mode):
        assert deploy_mode == "training" and attach_lab_network is False and compose_sha256
        with self._count:
            self.calls.append(("up", scenario_id, host_id))
            self.in_up += 1
            self.max_in_up = max(self.max_in_up, self.in_up)
        try:
            if self.gate is not None:
                assert self.gate.wait(10)
            if self.up_fail:
                return {"ok": False, "state": self.up_fail, "error": f"simulated {self.up_fail}"}
            with _placement_lock(self.settings.reservation_db) as db:
                held = _reservations(db)
                if any(h["scenario_id"] == scenario_id and h["host_id"] == host_id for h in held):
                    return {"ok": False, "state": "reservation_conflict", "error": "host already reserved"}
                if len(held) >= MAX_WORKER_VMS:
                    return {"ok": False, "state": "reservation_conflict", "error": "worker limit reserved"}
                pve_access.ensure_schema(db)
                leased = {lease["vmid"] for lease in pve_access.leases(db)}
                taken = set(self.farm) | leased | {h["vmid"] for h in held}
                vmid = next(v for v in range(900100, 901000) if v not in taken and v not in PROTECTED_VMIDS)
                _persist_reservation(db, scenario_id=scenario_id, host_id=host_id, vmid=vmid,
                                     state="clone_requested", delete_intent="not_requested")
                key = StudentKey(private_key=f"-----PRIVATE {vmid}-----\n", public_key="ssh-ed25519 " + "A" * 68,
                                 fingerprint=f"SHA256:fp{vmid}")
                lease = pve_access.allocate_lease(db, self.access, vmid=vmid, scenario_id=scenario_id,
                                                  host_id=host_id, key=key)
                time.sleep(self.delay)         # widen any race window
                self.farm[vmid] = (scenario_id, host_id)
                _persist_reservation(db, scenario_id=scenario_id, host_id=host_id, vmid=vmid, state="active")
                generation = _reservation(db, vmid)["generation_id"]
            return {"ok": True, "state": "running", "vmid": vmid, "generation_id": generation,
                    "access": {"access_ip": lease["ip"], "ssh_port": 2222, "user": "student",
                               "key_fingerprint": key.fingerprint, "expires_at": lease["expires_at"],
                               "private_key": key.private_key}}
        finally:
            with self._count:
                self.in_up -= 1

    def isolation_report(self, scenario_id, *, vmid, host_id):
        assert self.farm.get(vmid) == (scenario_id, host_id)
        return {"checked": True, "isolated": True, "evidence": {"vmid": vmid}}

    def down(self, scenario_id, *, vmid, host_id):
        self.calls.append(("down", scenario_id, host_id, vmid))
        if self.down_fail > 0:
            self.down_fail -= 1
            raise ProxmoxBackendError("simulated teardown failure")
        with _placement_lock(self.settings.reservation_db) as db:
            held = _reservation(db, vmid)
            if held is None or held["scenario_id"] != scenario_id or held["host_id"] != host_id:
                raise ProxmoxBackendError("matching durable worker reservation is required for down")
            if pve_access.lease_for(db, vmid):
                pve_access.mark_revoke_pending(db, vmid)
                pve_access.delete_lease(db, vmid, self.access)
            self.farm.pop(vmid, None)
            _clear_reservation(db, scenario_id=scenario_id, host_id=host_id, vmid=vmid)
        return {"ok": True, "state": "removed", "vmid": vmid}

    def recover_down(self, scenario_id, *, host_id):
        self.calls.append(("recover_down", scenario_id, host_id))
        return {"found": True, "ok": False, "state": "uncertain", "error": "simulated: not provable"}

    def reap_orphans(self, *, apply=False):
        self.calls.append(("reap", apply))
        return {"ok": True, "apply": apply, "orphans": [], "reaped": [], "errors": []}

    # helpers for assertions
    def reservations(self):
        with _placement_lock(self.settings.reservation_db) as db:
            return _reservations(db)

    def leases(self):
        with _placement_lock(self.settings.reservation_db) as db:
            return pve_access.leases(db)


@pytest.fixture
def farm(tmp_path, monkeypatch):
    monkeypatch.setattr(store_auth, "_DB", tmp_path / "auth.db")
    monkeypatch.setattr(store, "_DB", tmp_path / "scenarios.db")
    monkeypatch.setattr(provisioning, "_DB", tmp_path / "labs.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)          # audit records (deployments.db) stay in tmp
    monkeypatch.setattr(generator, "get_generated", lambda sid: {"compose": COMPOSE, "report": {}})
    monkeypatch.setattr(generator, "inventory_plan_blockers", lambda ir: [])
    monkeypatch.setenv("CR_PVE_ACCESS_BASTION_HOST", "bastion.lab.test")
    monkeypatch.setenv("CR_PVE_ACCESS_BASTION_PORT", "2200")
    monkeypatch.setenv("CR_MAX_CONCURRENT_LABS", "3")
    monkeypatch.setenv("CR_LAB_SWEEPER", "false")
    monkeypatch.delenv("CR_LAB_QUEUE", raising=False)
    provisioning._KEYS.clear()
    fake = FakeFarm(tmp_path)
    provisioning.set_backend_factory(lambda: fake)
    yield fake
    if fake.gate is not None:
        fake.gate.set()
    provisioning.wait_idle(20)
    provisioning.set_backend_factory(None)
    provisioning._KEYS.clear()


def student(name: str, scenario: str = SCN) -> int:
    uid = store_auth.create_user(name, f"{name}-pass", "student")["id"]
    store_auth.assign(uid, scenario)
    store_auth.create_session(uid)            # a live session (sweep stops labs without one)
    return uid


def settle():
    assert provisioning.wait_idle(20)


def state(uid: int) -> str:
    return provisioning.lab_view(uid)["state"]


# ----------------------------------------------------------------------------- concurrency

def test_parallel_students_get_distinct_vmids_and_access_ips(farm):
    ids = [student(f"s{i}") for i in range(3)]          # all on the SAME scenario
    barrier = threading.Barrier(len(ids))

    def go(uid):
        barrier.wait()
        provisioning.start_lab(uid)

    threads = [threading.Thread(target=go, args=(uid,)) for uid in ids]
    [t.start() for t in threads]
    [t.join() for t in threads]
    settle()
    views = [provisioning.lab_view(uid) for uid in ids]
    assert [v["state"] for v in views] == ["ready"] * 3
    vmids = {v["connection"]["key_filename"] for v in views}
    ips = {v["connection"]["host"] for v in views}
    assert len(vmids) == 3 and len(ips) == 3
    assert {r["host_id"] for r in farm.reservations()} == {f"lab-s{uid}" for uid in ids}
    assert len({lease["ip"] for lease in farm.leases()}) == 3
    # the farm-global registry holds exactly those addresses
    assert set(pve_access.registry_ips(farm.access)) == ips
    assert farm.max_in_up == 1                            # backend calls are serialized in-process


def test_backend_primitives_never_collide_under_true_parallelism(farm):
    """Bypass the in-process lock: the reviewed placement lock + registry alone keep VMIDs/IPs unique."""
    results, barrier = [], threading.Barrier(MAX_WORKER_VMS + 2)

    def go(i):
        barrier.wait()
        results.append(farm.up(SCN, COMPOSE, host_id=f"lab-s{i}", attach_lab_network=False,
                               compose_sha256="x", deploy_mode="training"))

    threads = [threading.Thread(target=go, args=(i,)) for i in range(MAX_WORKER_VMS + 2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    ok = [r for r in results if r["ok"]]
    assert len(ok) == MAX_WORKER_VMS                       # the approved hard limit holds
    assert len({r["vmid"] for r in ok}) == len(ok)
    assert len({r["access"]["access_ip"] for r in ok}) == len(ok)
    assert all(r["state"] == "reservation_conflict" for r in results if not r["ok"])


def test_one_live_lab_per_student_under_concurrent_starts(farm):
    uid = student("solo")
    barrier = threading.Barrier(8)

    def go():
        barrier.wait()
        provisioning.start_lab(uid)

    threads = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    settle()
    assert [c for c in farm.calls if c[0] == "up"] == [("up", SCN, f"lab-s{uid}")]
    assert len(provisioning.list_live()) == 1
    again = provisioning.start_lab(uid)                     # idempotent once ready, too
    assert again["state"] == "ready" and len([c for c in farm.calls if c[0] == "up"]) == 1


def test_db_index_refuses_a_second_live_lab_even_if_logic_slipped(farm):
    uid = student("idx")
    provisioning.start_lab(uid)
    settle()
    with pytest.raises(Exception):
        with provisioning._Txn() as c:
            c.execute("INSERT INTO student_labs(lab_id, student_id, scenario_id, host_id, state) "
                      "VALUES('dup', ?, ?, 'x', 'queued')", (uid, SCN))


# ----------------------------------------------------------------------------- capacity

def test_capacity_limit_queues_fifo_and_promotes_on_stop(farm, monkeypatch):
    monkeypatch.setenv("CR_MAX_CONCURRENT_LABS", "2")
    ids = [student(f"q{i}") for i in range(4)]
    for uid in ids:
        provisioning.start_lab(uid)
    settle()
    assert [state(u) for u in ids] == ["ready", "ready", "queued", "queued"]
    assert provisioning.lab_view(ids[2])["queue_position"] == 1
    assert provisioning.lab_view(ids[3])["queue_position"] == 2
    assert provisioning.capacity() == {"max_concurrent_labs": 2, "in_use": 2, "queued": 2, "queue_enabled": True}
    provisioning.stop_lab(ids[0])
    settle()
    assert [state(u) for u in ids] == ["none", "ready", "ready", "queued"]
    assert provisioning.lab_view(ids[3])["queue_position"] == 1
    assert len(farm.reservations()) == 2


def test_capacity_rejects_when_queue_disabled(farm, monkeypatch):
    monkeypatch.setenv("CR_MAX_CONCURRENT_LABS", "1")
    monkeypatch.setenv("CR_LAB_QUEUE", "false")
    a, b = student("ra"), student("rb")
    provisioning.start_lab(a)
    with pytest.raises(provisioning.LabError) as exc:
        provisioning.start_lab(b)
    assert exc.value.code == "capacity_full" and exc.value.status == 429
    assert state(b) == "none"


def test_capacity_is_clamped_to_the_owner_approved_worker_limit(farm, monkeypatch):
    monkeypatch.setenv("CR_MAX_CONCURRENT_LABS", "50")
    assert provisioning.max_concurrent_labs() == MAX_WORKER_VMS


def test_queued_lab_is_removed_on_stop_without_backend_calls(farm, monkeypatch):
    monkeypatch.setenv("CR_MAX_CONCURRENT_LABS", "1")
    a, b = student("qa"), student("qb")
    provisioning.start_lab(a)
    provisioning.start_lab(b)
    settle()
    assert state(b) == "queued"
    provisioning.stop_lab(b)
    assert state(b) == "none"
    assert [c for c in farm.calls if c[2:3] == (f"lab-s{b}",)] == []


# ----------------------------------------------------------------------------- lifecycle

def test_ttl_expiry_tears_down_via_verified_down(farm):
    uid = student("ttl")
    provisioning.start_lab(uid)
    settle()
    view = provisioning.lab_view(uid)
    assert view["state"] == "ready" and provisioning.private_key(uid)
    report = provisioning.sweep(now=view["expires_at"] + 1, reap=False)
    settle()
    assert report["expired"] == [view["lab_id"]]
    assert state(uid) == "none" and provisioning.private_key(uid) is None
    assert farm.reservations() == [] and farm.leases() == [] and farm.farm == {}
    assert pve_access.registry_ips(farm.access) == {}


def test_ttl_never_outlives_the_access_key(farm, monkeypatch):
    monkeypatch.setenv("CR_LAB_TTL_SECONDS", str(24 * 3600))     # access key TTL is 8 h
    uid = student("ttlkey")
    provisioning.start_lab(uid)
    settle()
    view = provisioning.lab_view(uid)
    assert view["expires_at"] - view["ready_at"] <= 8 * 3600 + 5


def test_session_expiry_tears_down_in_sweep(farm):
    uid = student("sess")
    provisioning.start_lab(uid)
    settle()
    with store_auth._LOCK, store_auth._conn() as c:
        c.execute("UPDATE sessions SET expires_at=? WHERE user_id=?", (time.time() - 1, uid))
    report = provisioning.sweep(reap=False)
    settle()
    assert len(report["session_ended"]) == 1 and state(uid) == "none"
    assert farm.reservations() == []


def test_stop_during_provisioning_tears_down_when_the_build_returns(farm):
    uid = student("mid")
    farm.gate = threading.Event()
    provisioning.start_lab(uid)
    for _ in range(200):
        if farm.in_up:
            break
        time.sleep(0.01)
    view = provisioning.stop_lab(uid)
    assert view["state"] == "stopping"
    farm.gate.set()
    settle()
    assert state(uid) == "none" and farm.reservations() == [] and provisioning.private_key(uid) is None
    assert any(c[0] == "down" for c in farm.calls)


def test_stop_while_waiting_for_the_backend_creates_nothing(farm, monkeypatch):
    monkeypatch.setenv("CR_MAX_CONCURRENT_LABS", "2")
    a, b = student("wa"), student("wb")
    farm.gate = threading.Event()
    provisioning.start_lab(a)
    provisioning.start_lab(b)              # waits for the backend lock behind a
    for _ in range(200):
        if farm.in_up:
            break
        time.sleep(0.01)
    provisioning.stop_lab(b)
    farm.gate.set()
    settle()
    assert state(a) == "ready" and state(b) == "none"
    assert ("up", SCN, f"lab-s{b}") not in farm.calls


def test_failed_provision_reports_error_and_frees_the_slot(farm, monkeypatch):
    monkeypatch.setenv("CR_MAX_CONCURRENT_LABS", "1")
    a, b = student("fa"), student("fb")
    farm.up_fail = "preflight_failed"
    provisioning.start_lab(a)
    settle()
    view = provisioning.lab_view(a)
    assert view["state"] == "error" and view["error_code"] == "farm_busy"
    assert provisioning.capacity()["in_use"] == 0
    farm.up_fail = None
    assert provisioning.start_lab(b)["state"] in {"provisioning", "ready"}
    settle()
    assert state(b) == "ready"
    provisioning.start_lab(a)               # an errored lab can be started again
    settle()
    assert state(a) == "queued"


def test_failed_teardown_holds_capacity_and_is_retried_by_sweep(farm):
    uid = student("tdf")
    provisioning.start_lab(uid)
    settle()
    farm.down_fail = 1
    provisioning.stop_lab(uid)
    settle()
    view = provisioning.lab_view(uid)
    assert view["state"] == "stopping" and view["cleanup_pending"] is True
    assert provisioning.capacity()["in_use"] == 1          # a possibly-running worker still counts
    assert provisioning.start_lab(uid)["state"] == "stopping"   # no second lab meanwhile
    report = provisioning.sweep(reap=False)
    settle()
    assert len(report["retried"]) == 1 and state(uid) == "none" and farm.reservations() == []


def test_api_restart_recovers_rows_of_the_previous_process(farm):
    uid = student("boot")
    provisioning.start_lab(uid)
    settle()
    lab_id = provisioning.lab_view(uid)["lab_id"]
    provisioning._update(lab_id, state="provisioning", boot="old-process")   # interrupted mid-build
    provisioning._KEYS.clear()
    report = provisioning.sweep(reap=False)
    assert report["recovered"] == [lab_id]
    settle()
    assert state(uid) == "none" and farm.reservations() == []


def test_cleanup_is_keyed_on_the_lab_not_the_scenario(farm):
    """Two students on one scenario: stopping one never touches the other's worker."""
    a, b = student("ka"), student("kb")
    provisioning.start_lab(a)
    provisioning.start_lab(b)
    settle()
    keep = provisioning.lab_view(b)["connection"]["host"]
    provisioning.stop_lab(a)
    settle()
    assert state(a) == "none" and state(b) == "ready"
    assert [r["host_id"] for r in farm.reservations()] == [f"lab-s{b}"]
    assert [lease["ip"] for lease in farm.leases()] == [keep]
    assert not any(c[0] == "recover_down" for c in farm.calls)


def test_sweep_runs_the_owner_token_reaper(farm, monkeypatch):
    provisioning.sweep()
    assert ("reap", True) in farm.calls
    monkeypatch.setenv("CR_LAB_REAPER_APPLY", "false")
    provisioning.sweep()
    assert ("reap", False) in farm.calls


def test_service_unavailable_fails_closed(farm, monkeypatch):
    uid = student("svc")
    provisioning.set_backend_factory(None)
    monkeypatch.setenv("CR_DEPLOY_BACKEND", "local-docker")
    with pytest.raises(provisioning.LabError) as exc:
        provisioning.start_lab(uid)
    assert exc.value.code == "service_unavailable" and exc.value.status == 503
    provisioning.set_backend_factory(lambda: farm)
    monkeypatch.setenv("CR_PVE_ACCESS_BASTION_HOST", "bad host;rm")
    with pytest.raises(provisioning.LabError):
        provisioning.start_lab(uid)


def test_no_assignment(farm):
    uid = store_auth.create_user("lonely", "pw", "student")["id"]
    with pytest.raises(provisioning.LabError) as exc:
        provisioning.start_lab(uid)
    assert exc.value.code == "no_assignment"


# ----------------------------------------------------------------------------- HTTP

def login(client, username, password):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture
def client(farm):
    store_auth.create_user("teach", "teach-pass", "instructor")
    for name in ("alice", "bob"):
        uid = store_auth.create_user(name, f"{name}-pass", "student")["id"]
        store_auth.assign(uid, SCN)
    return TestClient(app)


def test_endpoints_auth_and_roles(client):
    assert client.get("/api/student/lab").status_code == 401
    assert client.post("/api/student/lab/start").status_code == 401
    teach = login(client, "teach", "teach-pass")
    alice = login(client, "alice", "alice-pass")
    assert client.get("/api/student/lab", headers=teach).status_code == 403
    assert client.get("/api/instructor/labs", headers=alice).status_code == 403
    assert client.get("/api/student/lab", headers=alice).json()["state"] == "none"


def test_endpoint_flow_start_ready_key_stop(client, farm):
    alice = login(client, "alice", "alice-pass")
    bob = login(client, "bob", "bob-pass")
    teach = login(client, "teach", "teach-pass")
    r = client.post("/api/student/lab/start", headers=alice)
    assert r.status_code == 200 and r.json()["state"] in {"provisioning", "ready"}
    settle()
    view = client.get("/api/student/lab", headers=alice).json()
    assert view["state"] == "ready" and "private_key" not in str(view)
    conn = view["connection"]
    assert conn["gateway_host"] == "bastion.lab.test" and conn["gateway_port"] == 2200
    assert conn["username"] == "student" and conn["port"] == 2222 and conn["key_available"] is True
    assert f"student@{conn['host']}" in conn["ssh_command"] and "cr@bastion.lab.test" in conn["ssh_command"]
    assert "ProxyJump cr-bastion" in conn["ssh_config"]
    assert view["target_hint"]["targets"] == ["web"]        # shares a network with the attacker
    key = client.get("/api/student/lab/key", headers=alice)
    assert key.status_code == 200 and key.text.startswith("-----PRIVATE 9001")
    assert key.headers["cache-control"] == "no-store" and conn["key_filename"] in key.headers["content-disposition"]
    assert client.get("/api/student/lab/key", headers=bob).status_code == 404     # not bob's lab
    listing = client.get("/api/instructor/labs", headers=teach).json()
    assert [(lab["username"], lab["state"]) for lab in listing["labs"]] == [("alice", "ready")]
    assert "PRIVATE" not in str(listing)
    assert client.post("/api/student/lab/stop", headers=alice).json()["state"] in {"stopping", "none"}
    settle()
    assert client.get("/api/student/lab", headers=alice).json()["state"] == "none"
    assert client.get("/api/student/lab/key", headers=alice).status_code == 404
    assert farm.reservations() == []


def test_endpoint_errors_are_coded(client, monkeypatch):
    store_auth.create_user("carol", "carol-pass", "student")
    carol = login(client, "carol", "carol-pass")
    r = client.post("/api/student/lab/start", headers=carol)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_assignment"
    alice = login(client, "alice", "alice-pass")
    r = client.post("/api/student/lab/start", headers=alice, json={"scenario_id": "other"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "not_assigned"


def test_logout_of_last_session_tears_the_lab_down(client, farm):
    first = login(client, "alice", "alice-pass")
    second = login(client, "alice", "alice-pass")
    client.post("/api/student/lab/start", headers=first)
    settle()
    assert client.post("/api/auth/logout", headers=first).status_code == 200
    settle()
    assert client.get("/api/student/lab", headers=second).json()["state"] == "ready"   # other session lives
    assert client.post("/api/auth/logout", headers=second).status_code == 200
    settle()
    assert farm.reservations() == [] and provisioning.list_live() == []
