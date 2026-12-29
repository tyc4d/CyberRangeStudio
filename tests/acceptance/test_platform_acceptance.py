"""Acceptance: a report becomes a deployable lab with a personal-data goal, and a student works in it.

Everything runs through the public API with the real planner, generator, lab service and Proxmox backend.
Two things are replaced: the LLM answer (fixed, quoting the real report) and PVE's HTTP transport (``Farm``,
which sits behind the real request guard). Nothing here reaches an LLM, Docker or PVE.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from app import config, provisioning, store, store_auth
from app.cti import analysis
from app.deploy.backends import proxmox, pve_access
from app.deploy.backends.proxmox import ProxmoxBackend, _placement_lock, _reservations
from app.deploy.backends.pve_access import KaliLabSettings
from app.flags import rounds
from app.flags.test_deploy_paths import FlagFarm as Farm
from app.deploy.pve_client import PveSettings
from app.iac import generator
from app.main import app

REPORT = (Path(__file__).resolve().parents[2]
          / "fixtures/cti-candidates/equifax-2017-struts-db/report.md").read_text(encoding="utf-8")
Q_STRUTS = "The vulnerability involved the Apache Struts Web Framework"
Q_PORTAL = "discovered a server housing Equifax’s online dispute portal"
Q_PII = "a portion of which successfully returned data containing PII"
DB = "composed_pii_db"
FLAG = "FLAG{customer-table}"


def cite(quote):
    return [{"quote": quote, "source_ref": "p1"}]


MODEL_ANSWER = {
    "actions": [
        {"id": "a1", "name": "Exploit Apache Struts on the dispute portal", "target_host_ref": "portal",
         "attack_technique": "T1190", "epistemic_status": "supported", "evidence": cite(Q_STRUTS)},
        {"id": "a2", "name": "Query databases for PII", "target_host_ref": "portal",
         "attack_technique": "T1213", "epistemic_status": "supported", "evidence": cite(Q_PII)}],
    "relations": [],
    "target_context": {
        "hosts": [{"id": "portal", "role": "internet-facing online dispute portal",
                   "epistemic_status": "supported", "evidence": cite(Q_PORTAL)}],
        "services": [{"id": "struts", "name": "Apache Struts", "host_ref": "portal",
                      "epistemic_status": "supported", "evidence": cite(Q_STRUTS)}]},
    "artifacts": [],
}


@pytest.fixture
def platform(tmp_path, monkeypatch):
    """The API on empty stores, a fixed LLM answer and a fake PVE farm in kali-lab mode."""
    for module, name in ((store, "scenarios"), (store_auth, "auth"), (provisioning, "labs")):
        monkeypatch.setattr(module, "_DB", tmp_path / f"{name}.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(generator.config, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(analysis, "complete", lambda *a, **k: {"text": json.dumps(MODEL_ANSWER)})
    for name in ("CR_PVE_ACCESS_BRIDGE", "CR_PVE_KALI_SUBNET_BASE", "CR_PVE_KALI_TEMPLATE_VMID",
                 "CR_PVE_TRAINING_ENABLED", "CR_LAB_QUEUE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CR_PVE_KALI_ENABLED", "true")
    monkeypatch.setenv("CR_LAB_SWEEPER", "false")
    monkeypatch.setenv("CR_MAX_CONCURRENT_LABS", "5")
    monkeypatch.setattr(proxmox, "_LAB_NETWORK_CHECKS", 2)
    settings = PveSettings(base_url="https://192.0.2.1:8006", fingerprint="0" * 64, token_id="t", token_secret="s",
                           mode="live", reservation_db=str(tmp_path / "r.db"), task_poll_interval=0.0,
                           pool_memory_mib=65536)
    farm = Farm(settings)
    backend = ProxmoxBackend(settings, client=farm, kali=KaliLabSettings(enabled=True))
    provisioning.set_backend_factory(lambda: backend)
    for name, role in (("teach", "instructor"), ("alice", "student"), ("bob", "student")):
        store_auth.create_user(name, f"{name}-pass", role)

    def as_user(name):
        client = TestClient(app)
        answer = client.post("/api/auth/login", json={"username": name, "password": f"{name}-pass"})
        assert answer.status_code == 200, answer.text
        client.headers["Authorization"] = f"Bearer {answer.json()['token']}"
        return client

    yield SimpleNamespace(api=TestClient(app), as_user=as_user, farm=farm, settings=settings)
    provisioning.wait_idle(20)
    provisioning.set_backend_factory(None)


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def composed(items):
    return [item for item in items or [] if item.get("epistemic_status") == "composed"]


def import_report(api):
    return ok(api.post("/api/ingest/analyze", json={
        "input_kind": "markdown", "content": REPORT, "method": "single_pass", "name": "Dispute portal breach"}))


def prepare(api):
    """import -> dependencies (enrich) -> topology -> approve -> IaC"""
    sid = import_report(api)["id"]
    ok(api.post(f"/api/planning/{sid}/dependencies"))
    ok(api.post(f"/api/planning/{sid}/topology"))
    ok(api.post(f"/api/planning/{sid}/topology/approve", json={"approved": True, "approved_by": "teach"}))
    return sid, ok(api.post(f"/api/iac/{sid}/generate"))


def assign(teach, sid, *names):
    ok(teach.put(f"/api/instructor/exercises/{sid}", json={"title": "Dispute portal", "flag": FLAG}))
    ok(teach.post(f"/api/instructor/exercises/{sid}/assign", json={"usernames": list(names)}))


def start_lab(student):
    ok(student.post("/api/student/lab/start"))
    assert provisioning.wait_idle(20)
    view = ok(student.get("/api/student/lab"))
    assert view["state"] == "ready", (view, provisioning.list_live())


def lab_vms(farm):
    """role -> vmid for every live lab VM"""
    return {json.loads(vm["config"]["description"])["lab_role"]: vmid
            for vmid, vm in farm.vms.items() if vmid >= 900100}


# ---------- enrichment ----------

def test_import_records_only_what_the_report_says(platform):
    ir = import_report(platform.api)
    assert [h["id"] for h in ir["hosts"]] == ["portal"] and [s["name"] for s in ir["services"]] == ["Apache Struts"]
    assert all(e["quote_verified"] and e["quote"] in REPORT for e in ir["evidence"])
    assert "composed" not in json.dumps(ir)

    # Planning adds infrastructure to the plan only; the extracted facts stay exactly as they were.
    sid = ir["id"]
    before = ok(platform.api.post(f"/api/planning/{sid}/dependencies"))
    assert "composed" not in json.dumps({k: before.get(k) for k in ("hosts", "services", "actions", "evidence")})
    after = ok(platform.api.post(f"/api/planning/{sid}/topology"))
    for key in ("hosts", "services", "actions", "evidence", "relations"):
        assert after[key] == before[key], key
    assert composed(after["environment_plan"]["hosts"])


def test_personal_data_report_becomes_a_deployable_plan_with_a_goal(platform):
    sid, generated = prepare(platform.api)
    # Where the objective (and so the flag) sits is shown to an instructor session only.
    plan = ok(platform.as_user("teach").get(f"/api/planning/{sid}/topology"))
    for client in (platform.api, platform.as_user("alice")):
        (hidden,) = ok(client.get(f"/api/planning/{sid}/topology"))["objectives"]
        assert not {"flag_placement", "target_host", "path", "description"} & set(hidden)

    (database,) = composed(plan["hosts"])
    assert database["id"] == DB and database["seed_data"]["synthetic"] is True and database["rationale"]
    (goal,) = plan["objectives"]
    assert goal["target_host"] == DB and goal["reachable"] is True
    assert goal["path"][-2:] == ["portal", DB] and "a2" in goal["related_actions"]

    assert generated["report"]["deployable"] is True
    assert {"portal", DB} <= set(generated["report"]["deployed_host_ids"])
    document = yaml.safe_load(generated["compose"])
    service = document["services"][DB]
    assert "ports" not in service and "edge" not in service["networks"]
    assert all(document["networks"][name]["internal"] is True for name in service["networks"])
    assert "customer_records" in service["environment"]["CR_SEED_SQL"]
    # The attacker shares no network with the database: the portal is the only way in.
    attacker = next(h for h in plan["hosts"] if h["role"] == "attacker")
    assert not set(attacker["networks"]) & set(service["networks"])


# ---------- kali-lab ----------

def test_student_gets_an_isolated_kali_and_target_and_teardown_frees_both(platform):
    sid, _ = prepare(platform.api)
    assign(platform.as_user("teach"), sid, "alice")
    alice, farm = platform.as_user("alice"), platform.farm
    start_lab(alice)

    vms = lab_vms(farm)
    assert set(vms) == {"attacker", "target"} and len(set(vms.values())) == 2
    for vmid in vms.values():
        vm = farm.vms[vmid]
        nics = {k: v for k, v in vm["config"].items() if re.fullmatch(r"net\d+", k)}
        assert list(nics) == ["net0"] and "bridge=vmbr991" in nics["net0"].split(",")
        assert not any(key.startswith("ipconfig") for key in vm["config"])
        network = yaml.safe_load(vm["files"][pve_access.NETPLAN_GUEST])["network"]
        assert not re.search("gateway|routes|via", json.dumps(network))

    # Only the portal is reachable from Kali; the personal-data database is not published at all.
    target = yaml.safe_load(farm.vms[vms["target"]]["files"]["/opt/cr-runtime/docker-compose.yml"])
    assert [name for name, s in target["services"].items() if s.get("ports")] == ["portal"]
    assert DB in target["services"]

    assert ok(alice.post("/api/student/lab/exec", json={"command": "nmap target"}))["exitcode"] == 0
    typed = [(vmid, command) for vmid, command in farm.execs if "nmap target" in command]
    assert [vmid for vmid, _ in typed] == [vms["attacker"]]

    ok(alice.post("/api/student/lab/stop"))
    assert provisioning.wait_idle(20)
    assert lab_vms(farm) == {}
    with _placement_lock(platform.settings.reservation_db) as db:
        assert _reservations(db) == [] and pve_access.kali_labs(db) == []


def test_brief_describes_only_the_callers_own_lab(platform):
    sid, _ = prepare(platform.api)
    assign(platform.as_user("teach"), sid, "alice", "bob")
    alice, bob = platform.as_user("alice"), platform.as_user("bob")
    start_lab(alice)
    mine = ok(alice.get("/api/student/lab/brief"))
    assert mine["briefing"]["title"] == "Dispute portal" and [t["id"] for t in mine["targets"]] == ["portal"]
    assert mine["targets"][0]["ip"] and FLAG not in json.dumps(mine)

    nothing = ok(bob.get("/api/student/lab/brief"))               # same exercise, no lab yet
    assert nothing["briefing"] is None and nothing["targets"] == []
    start_lab(bob)
    theirs = ok(bob.get("/api/student/lab/brief"))
    assert theirs["targets"][0]["ip"] != mine["targets"][0]["ip"]
    assert ok(alice.get("/api/student/lab/brief")) == mine
    assert platform.as_user("teach").get("/api/student/lab/brief").status_code == 403


# ---------- automatic flag ----------

def planted_flag(farm, vmid):
    (flag,) = farm.guests[vmid].planted
    return flag


def test_flag_is_planted_in_each_students_target_and_scored_per_round(platform, tmp_path):
    teach, alice, bob = (platform.as_user(n) for n in ("teach", "alice", "bob"))
    sid, _ = prepare(teach)                                   # an instructor session approves: that plants
    # The approved plan created the exercise; it is assigned before anyone has deployed.
    (exercise,) = ok(teach.get("/api/instructor/exercises"))["exercises"]
    assert exercise["flag_source"] == "planted" and exercise["plan_flag"]["flag_placement"]["host"] == DB
    ok(teach.post(f"/api/instructor/exercises/{sid}/assign", json={"usernames": ["alice", "bob"]}))
    assert ok(alice.get("/api/student/exercise"))["exercise"]["flag_state"] == "planned"

    start_lab(alice)
    farm, vms = platform.farm, lab_vms(platform.farm)
    assert list(farm.guests) == [vms["target"]]               # the Target VM, never Kali, never another lab
    alices = planted_flag(farm, vms["target"])
    assert list(farm.guests[vms["target"]].rows) == [(DB, "customer_records")]
    mine = ok(alice.get("/api/student/exercise"))["exercise"]
    assert mine["flag_state"] == "planted" and mine["objective"] == {"kind": "exfiltration"}
    assert DB not in json.dumps(mine) and "customer_records" not in json.dumps(mine)

    assert bob.post("/api/student/flag", json={"value": alices}).status_code == 409    # bob has no lab yet
    start_lab(bob)
    bob_target = next(v for v in farm.guests if v != vms["target"])
    bobs = planted_flag(farm, bob_target)
    assert bobs != alices
    assert ok(bob.post("/api/student/flag", json={"value": alices}))["correct"] is False
    assert ok(bob.post("/api/student/flag", json={"value": bobs}))["solved"] is True
    assert ok(alice.post("/api/student/flag", json={"value": alices}))["solved"] is True

    # The student's terminal still reaches only Kali; the Target was written by the platform alone.
    assert ok(alice.post("/api/student/lab/exec", json={"command": "id"}))["exitcode"] == 0
    assert [vmid for vmid, command in farm.execs if command[-1] == "id"] == [vms["attacker"]]

    state = ok(teach.get(f"/api/instructor/exercises/{sid}/flag"))
    assert {(r["username"], r["state"], r["reset_supported"]) for r in state["rounds"]} == {
        ("alice", "planted", False), ("bob", "planted", False)}        # kali-lab reset is not supported
    assert {lab["flag"]["state"] for lab in ok(teach.get("/api/instructor/labs"))["labs"]} == {"planted"}

    # A new lab is a new round: the old flag stops scoring and the exercise is unsolved again.
    ok(alice.post("/api/student/lab/stop"))
    assert provisioning.wait_idle(20)
    farm.guests.pop(vms["target"])
    start_lab(alice)
    renewed = planted_flag(farm, next(v for v in farm.guests if v != bob_target))
    assert renewed not in (alices, bobs)
    assert ok(alice.get("/api/student/exercise"))["exercise"]["solved"] is False
    assert ok(alice.post("/api/student/flag", json={"value": alices}))["correct"] is False
    assert ok(alice.post("/api/student/flag", json={"value": renewed}))["solved"] is True

    # No flag, no key and no lab nonce in the IR, the generated Compose and env, the guests' files, any
    # guest command line, the PVE request journal, the lab / deployment / auth records, the export, or any
    # API answer above.
    key = next(iter(json.loads((tmp_path / "flag-keys.json").read_text())["keys"].values()))
    with _placement_lock(platform.settings.reservation_db) as db:
        nonces = [lab["lab_nonce"] for lab in pve_access.kali_labs(db)]
    export = teach.post(f"/api/poc/{sid}/export", json={})
    download = teach.get(f"/api/poc/{sid}/export/download")
    disk = b"\n".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()
                      and p.name not in {"flag-keys.json", "r.db"})       # r.db is the backend's own nonce store
    guest_files = json.dumps([vm.get("files", {}) for vm in farm.vms.values()])
    platform_records = json.dumps([store.get(sid), provisioning.list_live(),
                                   rounds.scenario_rounds(sid, include_superseded=True), state, export.text,
                                   ok(teach.get(f"/api/deploy/{sid}/records")),
                                   ok(teach.get("/api/instructor/progress")), ok(teach.get("/api/instructor/labs"))])
    backend_side = json.dumps([farm.records, farm.execs]) + guest_files
    for secret in (alices, bobs, renewed, key):
        assert secret.encode() not in disk + download.content
        assert secret not in platform_records and secret not in backend_side
    for nonce in nonces:                                      # the backend uses the nonce itself; the platform keeps none
        assert nonce.encode() not in disk and nonce not in platform_records

    # And nothing a student or a stranger can call shows where the flag is.
    placement = exercise["plan_flag"]["flag_placement"]
    for client in (alice, bob, platform.api):
        for method, path in (("get", f"/api/scenario/{sid}"), ("get", f"/api/planning/{sid}/topology"),
                             ("get", f"/api/iac/{sid}"), ("post", f"/api/iac/{sid}/generate"),
                             ("get", f"/api/deploy/{sid}/records"), ("post", f"/api/poc/{sid}/export"),
                             ("get", f"/api/poc/{sid}/export/download")):
            answer = getattr(client, method)(path)
            assert answer.status_code == 403, (path, answer.status_code)
            assert b"exercise_note" not in answer.content and b"customer_records" not in answer.content
    for client in (alice, bob):
        seen = json.dumps([ok(client.get("/api/student/exercise")), ok(client.get("/api/student/lab")),
                           ok(client.get("/api/student/lab/brief"))])
        for hint in (placement["table"], placement["column"], "flag_placement", str(placement["row_key"])):
            assert hint not in seen
        assert DB not in json.dumps(ok(client.get("/api/student/exercise")))


def test_lab_runs_with_a_failed_flag_and_scoring_stays_closed(platform):
    teach, alice = platform.as_user("teach"), platform.as_user("alice")
    sid, _ = prepare(teach)
    ok(teach.post(f"/api/instructor/exercises/{sid}/assign", json={"usernames": ["alice"]}))
    real = Farm.guest

    def read_only(self, vmid, vm, command):                  # the database refuses the write
        if "exec" in command and "psql" in command and command[-2:] == ["-f", "-"]:
            return 1, ""
        return real(self, vmid, vm, command)

    Farm.guest = read_only
    try:
        start_lab(alice)
    finally:
        Farm.guest = real
    assert ok(alice.get("/api/student/lab"))["state"] == "ready"
    (lab,) = ok(teach.get("/api/instructor/labs"))["labs"]
    assert (lab["flag"]["state"], lab["flag"]["error_code"]) == ("failed", "write_failed")
    refused = alice.post("/api/student/flag", json={"value": "CR{" + "0" * 32 + "}"})
    assert refused.status_code == 409 and refused.json()["detail"]["flag_state"] == "failed"


def test_an_approval_without_an_instructor_session_plants_nothing_and_a_stopped_lab_does_not_score(platform):
    sid, _ = prepare(platform.api)                            # approved, but by nobody the server knows
    teach, alice = platform.as_user("teach"), platform.as_user("alice")
    assert ok(teach.get("/api/instructor/exercises"))["exercises"] == []
    assign(teach, sid, "alice")                               # the instructor's own typed flag works as before
    start_lab(alice)
    assert platform.farm.guests == {} and platform.farm.flag_execs() == []
    ok(alice.post("/api/student/lab/stop"))
    assert provisioning.wait_idle(20)

    ok(teach.post(f"/api/planning/{sid}/topology/approve", json={"approved": True}))
    ok(teach.put(f"/api/instructor/exercises/{sid}", json={"use_planted_flag": True}))
    start_lab(alice)
    target = lab_vms(platform.farm)["target"]
    flag = planted_flag(platform.farm, target)
    ok(alice.post("/api/student/lab/stop"))                   # stopped before any attempt
    assert provisioning.wait_idle(20)
    refused = alice.post("/api/student/flag", json={"value": flag})
    assert refused.status_code == 409 and flag not in refused.text
    assert ok(alice.get("/api/student/exercise"))["exercise"]["flag_state"] == "planned"


def test_operator_recovers_a_lab_that_an_unfinished_flag_command_blocks(platform, tmp_path):
    """The flag write is sent and never answered. The lab cannot be torn down by the student, by the sweep
    or by waiting; the instructor releases it with the audited recovery, which removes the VMs first."""
    teach, alice, farm = platform.as_user("teach"), platform.as_user("alice"), platform.farm
    sid, _ = prepare(teach)
    ok(teach.post(f"/api/instructor/exercises/{sid}/assign", json={"usernames": ["alice"]}))
    farm.hang = True
    start_lab(alice)                                          # the lab runs; its flag is unknown
    assert ok(alice.get("/api/student/exercise"))["exercise"]["flag_state"] == "unknown"
    vms = lab_vms(farm)

    ok(alice.post("/api/student/lab/stop"))
    assert provisioning.wait_idle(20)
    for _ in range(provisioning._MAX_CLEANUP_ATTEMPTS + 1):   # the sweep retries, then gives up
        provisioning.sweep(reap=False)
        assert provisioning.wait_idle(20)
    assert lab_vms(farm) == vms and ok(alice.get("/api/student/lab"))["state"] == "stopping"
    (stuck,) = ok(teach.get("/api/instructor/labs"))["labs"]
    assert (stuck["state"], stuck["cleanup_attempts"]) == ("teardown_failed", provisioning._MAX_CLEANUP_ATTEMPTS)
    assert "flag operation" in stuck["error"] or stuck["error"]

    (operation,) = ok(teach.get("/api/instructor/flag-operations"))["operations"]
    assert operation["vmid"] == vms["target"]
    url = f"/api/instructor/flag-operations/{operation['operation_id']}/recover"
    assert alice.post(url, json={"destroy": True}).status_code == 403
    assert platform.api.post(url, json={"destroy": True}).status_code == 401
    refused = teach.post(url, json={})                        # the command still runs in the guest: no proof
    assert refused.status_code == 409 and lab_vms(farm) == vms
    released = ok(teach.post(url, json={"destroy": True, "reason": "guest does not answer"}))
    assert (released["proof"], released["removed"]) == ("own_vm_destroyed", True) and lab_vms(farm) == {}
    # The recovery itself closed the student's lab record and the flag round: nothing is left to do by hand.
    assert provisioning.wait_idle(20)
    assert teach.post(f"/api/instructor/labs/{stuck['lab_id']}/retry-cleanup").status_code == 409
    assert ok(teach.get("/api/instructor/labs"))["labs"] == [] and ok(alice.get("/api/student/lab"))["state"] == "none"
    with _placement_lock(platform.settings.reservation_db) as db:
        assert _reservations(db) == [] and pve_access.kali_labs(db) == []
    assert ok(teach.get("/api/instructor/flag-operations"))["operations"] == []
    assert all(r["ended"] for r in rounds.scenario_rounds(sid, include_superseded=True))
    assert [(e["action"], e["result"]) for e in rounds.audit_log()] == [
        ("list_flag_operations", "listed:1"), ("operator_denied", "denied"), ("operator_denied", "denied"),
        ("recover_flag_operation", "intent"), ("recover_flag_operation", "refused:no_proof"),
        ("recover_flag_operation", "intent"),
        ("recover_flag_operation", "released:own_vm_destroyed:records_closed"),
        ("retry_lab_cleanup", "intent"), ("retry_lab_cleanup", "refused"),
        ("list_flag_operations", "listed:0")]
    flags = [value for guest in farm.guests.values() for value in guest.planted]
    disk = b"\n".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and p.name != "flag-keys.json")
    assert all(flag.encode() not in disk for flag in flags)


def test_operator_removal_of_a_running_lab_closes_the_lab_the_round_and_the_capacity(platform):
    """Critical 2.3: the student has not stopped the lab. After the operator removed it, nothing lists it
    as ready or active any more, without a second manual step."""
    teach, alice, farm = platform.as_user("teach"), platform.as_user("alice"), platform.farm
    sid, _ = prepare(teach)
    ok(teach.post(f"/api/instructor/exercises/{sid}/assign", json={"usernames": ["alice"]}))
    farm.hang = True
    start_lab(alice)
    (operation,) = ok(teach.get("/api/instructor/flag-operations"))["operations"]
    released = ok(teach.post(f"/api/instructor/flag-operations/{operation['operation_id']}/recover",
                             json={"destroy": True}))
    assert released["removed"] is True and lab_vms(farm) == {}
    assert provisioning.wait_idle(20)
    assert ok(alice.get("/api/student/lab"))["state"] == "none"
    assert ok(teach.get("/api/instructor/labs"))["labs"] == [] and provisioning.capacity()["in_use"] == 0
    assert all(r["ended"] for r in rounds.scenario_rounds(sid, include_superseded=True))
    assert alice.post("/api/student/flag", json={"value": "CR{" + "0" * 32 + "}"}).status_code == 409
    with _placement_lock(platform.settings.reservation_db) as db:
        assert _reservations(db) == [] and pve_access.kali_labs(db) == []
    start_lab(alice)                                          # and the student can simply start again
    assert ok(alice.get("/api/student/exercise"))["exercise"]["flag_state"] == "planted"


# ---------- instructor controls ----------

def rows():
    return (sorted(a["student_id"] for a in store_auth.list_assignments()),
            sorted(s["student_id"] for s in store_auth.list_submissions()))


@pytest.fixture
def course(platform):
    """One exercise assigned to alice and bob, with one wrong answer each."""
    sid, _ = prepare(platform.api)
    teach, alice, bob = (platform.as_user(n) for n in ("teach", "alice", "bob"))
    assign(teach, sid, "alice", "bob")
    for student in (alice, bob):
        assert ok(student.post("/api/student/flag", json={"value": "wrong"}))["correct"] is False
    ids = {n: store_auth.get_user_by_username(n)["id"] for n in ("alice", "bob")}
    return SimpleNamespace(url=f"/api/instructor/exercises/{sid}", sid=sid, teach=teach, alice=alice, bob=bob, ids=ids)


def test_delete_removes_the_exercise_its_assignments_and_submissions(course):
    assert ok(course.teach.delete(course.url)) == {
        "scenario_id": course.sid, "deleted": True, "assignments": 2, "submissions": 2}
    assert rows() == ([], []) and store_auth.get_exercise(course.sid) is None
    assert ok(course.alice.get("/api/student/exercise")) == {"exercise": None}
    assert store.get(course.sid) is not None                      # the scenario itself is kept


def test_unassign_one_student_then_everyone(course):
    everyone = sorted(course.ids.values())
    assert ok(course.teach.post(f"{course.url}/unassign", json={"student_id": course.ids["alice"]}))["removed"] == 1
    assert rows() == ([course.ids["bob"]], everyone)
    assert ok(course.alice.get("/api/student/exercise")) == {"exercise": None}
    assert course.alice.post("/api/student/lab/start").status_code >= 400
    assert ok(course.teach.post(f"{course.url}/unassign", json={"all": True}))["removed"] == 1
    assert rows() == ([], everyone)


def test_reset_clears_attempts_and_the_student_can_solve_again(course):
    assert ok(course.alice.post("/api/student/flag", json={"value": FLAG}))["solved"] is True
    assert ok(course.teach.post(f"{course.url}/reset", json={"student_id": course.ids["alice"]}))["removed"] == 2
    exercise = ok(course.alice.get("/api/student/exercise"))["exercise"]
    assert exercise["attempts"] == 0 and not exercise["solved"]
    again = ok(course.alice.post("/api/student/flag", json={"value": FLAG}))
    assert (again["solved"], again["attempts"]) == (True, 1)
    assert rows()[1] == sorted(course.ids.values())               # bob's attempt was not touched


def test_students_cannot_use_instructor_controls(course):
    before = copy.deepcopy(rows())
    for call in (lambda c: c.delete(course.url),
                 lambda c: c.post(f"{course.url}/unassign", json={"all": True}),
                 lambda c: c.post(f"{course.url}/reset", json={"all": True})):
        assert call(course.alice).status_code == 403
        assert call(TestClient(app)).status_code == 401
    assert rows() == before and store_auth.get_exercise(course.sid) is not None
