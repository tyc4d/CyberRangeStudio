"""Planted exercises: automatic definition, per-round flags, scoring bound to the caller's own round."""
import hashlib
import hmac
import json
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api"))

from app import store, store_auth  # noqa: E402
from app.flags import keys, planter, profiles, rounds  # noqa: E402
from app.flags.test_planter import FakeTransport, context, host, plan_with  # noqa: E402
from app.main import app  # noqa: E402

SID = "scn-flag"
WRONG = "CR{" + "0" * 32 + "}"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(store_auth, "_DB", tmp_path / "auth.db")
    monkeypatch.setattr(store, "_DB", tmp_path / "scenarios.db")
    return tmp_path


@pytest.fixture
def api(db):
    for name, role in (("teach", "instructor"), ("alice", "student"), ("bob", "student")):
        store_auth.create_user(name, f"{name}-pass", role)
    plan = plan_with(host("web", "oss-nginx"))
    plan["approval"] = {"approved": False}
    store.create({"id": SID, "name": "Portal breach", "ir_version": 1, "actions": [], "relations": [], "services": [],
                  "hosts": [], "evidence": [], "missing_items": [], "schema_version": "1.0",
                  "provenance": {"input_kind": "text", "input_sha256": "0"}, "environment_plan": plan})

    def as_user(name):
        client = TestClient(app)
        answer = client.post("/api/auth/login", json={"username": name, "password": f"{name}-pass"})
        assert answer.status_code == 200, answer.text
        client.headers["Authorization"] = f"Bearer {answer.json()['token']}"
        return client

    return type("Api", (), {"teach": as_user("teach"), "alice": as_user("alice"), "bob": as_user("bob"),
                            "anonymous": TestClient(app), "tmp": db})


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def approve(api):
    return ok(api.teach.post(f"/api/planning/{SID}/topology/approve", json={"approved": True}))


def student_id(name):
    return store_auth.get_user_by_username(name)["id"]


def plant(name, lab_id, transport=None):
    """A lab of this student comes up and the platform plants its flag. Returns (result, the planted flag)."""
    transport = transport or FakeTransport()
    result = planter.plant_lab(context(transport, lab_id=lab_id, student=student_id(name)))
    return result, (transport.guest.planted[-1] if transport.guest.planted else None)


def submit(client, value):
    return client.post("/api/student/flag", json={"value": value})


def stored_bytes(tmp):
    return b"\n".join(p.read_bytes() for p in sorted(tmp.iterdir()) if p.name != "flag-keys.json")


# ----------------------------------------------------------------------------- exercise definition

def test_approval_creates_a_planted_exercise_that_can_be_assigned_before_any_lab(api):
    assert ok(api.teach.get("/api/instructor/exercises"))["exercises"] == []
    plan = approve(api)
    assert plan["approval"]["placement_digest"] == profiles.placement_digest(store.get(SID)["environment_plan"])

    (exercise,) = ok(api.teach.get("/api/instructor/exercises"))["exercises"]
    assert (exercise["flag_source"], exercise["title"], exercise["auto_created"]) == ("planted", "Portal breach", True)
    assert exercise["plan_flag"]["flag_placement"]["host"] == "web" and exercise["plan_flag"]["approved"] is True
    ok(api.teach.post(f"/api/instructor/exercises/{SID}/assign", json={"usernames": ["alice"]}))

    mine = ok(api.alice.get("/api/student/exercise"))["exercise"]
    assert mine["flag_state"] == "planned" and mine["objective"] == {"kind": "capture_artifact"}
    assert (mine["attempts"], mine["solved"]) == (0, False)
    assert "web" not in json.dumps(mine) and "flag.txt" not in json.dumps(mine)        # no host, no path
    # Nothing is planted yet, so nothing can be scored, and there is no placeholder that would be accepted.
    for value in ("", " ", "planted", "PLACEHOLDER", WRONG):
        response = submit(api.alice, value)
        assert response.status_code in (409, 422), (value, response.text)
    assert store_auth.get_flag(SID) is None
    assert store_auth.record_submission(student_id("alice"), SID, "")["correct"] is False


def test_an_instructor_chosen_flag_is_never_replaced_automatically(api):
    ok(api.teach.put(f"/api/instructor/exercises/{SID}", json={"title": "Mine", "flag": "FLAG{typed}"}))
    approve(api)
    approve(api)
    exercise = store_auth.get_exercise(SID)
    assert (exercise["flag_source"], exercise["title"], exercise["revision"]) == ("value", "Mine", 1)
    ok(api.teach.post(f"/api/instructor/exercises/{SID}/assign", json={"usernames": ["alice"]}))
    assert plant("alice", "lab-1")[0] is None                 # and no lab plants anything for it
    assert ok(submit(api.alice, "FLAG{typed}"))["correct"] is True


def test_instructor_can_switch_between_planted_and_typed_and_each_switch_is_a_new_revision(api):
    assert api.teach.put(f"/api/instructor/exercises/{SID}", json={
        "title": "T", "use_planted_flag": True}).status_code == 422           # not approved yet: no placement
    approve(api)
    ok(api.teach.post(f"/api/instructor/exercises/{SID}/assign", json={"usernames": ["alice"]}))
    _, flag = plant("alice", "lab-1")

    typed = ok(api.teach.put(f"/api/instructor/exercises/{SID}", json={"flag": "FLAG{typed}"}))
    assert (typed["flag_source"], typed["revision"]) == ("value", 2)
    assert ok(submit(api.alice, flag))["correct"] is False    # the typed flag scores now, not the planted one
    assert api.teach.put(f"/api/instructor/exercises/{SID}", json={
        "flag": "x", "use_planted_flag": True}).status_code == 422

    back = ok(api.teach.put(f"/api/instructor/exercises/{SID}", json={"use_planted_flag": True}))
    assert (back["flag_source"], back["revision"], back["flag_set"]) == ("planted", 3, True)
    refused = submit(api.alice, flag)                         # the round planted under revision 1 no longer scores
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "flag_not_ready"
    _, renewed = plant("alice", "lab-2")
    assert ok(submit(api.alice, renewed))["correct"] is True


def test_old_database_is_migrated_without_touching_typed_exercises(db):
    old = sqlite3.connect(db / "auth.db")
    old.executescript("""
        CREATE TABLE exercises (scenario_id TEXT PRIMARY KEY, title TEXT NOT NULL, flag TEXT NOT NULL,
            difficulty TEXT NOT NULL DEFAULT 'medium', description TEXT NOT NULL DEFAULT '',
            flag_source TEXT NOT NULL DEFAULT 'value', proof_id TEXT, created_at REAL, updated_at REAL);
        CREATE TABLE flag_submissions (id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL,
            scenario_id TEXT NOT NULL, submitted TEXT, correct INTEGER, ts REAL);
        INSERT INTO exercises(scenario_id,title,flag) VALUES('old','Old','FLAG{old}');
        INSERT INTO flag_submissions(student_id,scenario_id,submitted,correct,ts) VALUES(7,'old','guess',0,1.0);
    """)
    old.commit()
    old.close()
    exercise = store_auth.get_exercise("old")
    assert (exercise["flag_source"], exercise["flag_set"], exercise["revision"]) == ("value", True, 1)
    assert store_auth.submit_flag(7, "old", "FLAG{old}")["correct"] is True
    assert store_auth.exercise_score(7, "old")["attempts"] == 2          # the old attempt still counts
    assert [s["submitted"] for s in store_auth.list_submissions(7, "old")] == ["guess", "FLAG{old}"]


# ----------------------------------------------------------------------------- derivation

def test_flag_derivation_is_stable_and_separates_owner_round_objective_and_key():
    secret = bytes(range(32))
    base = dict(key_id="k000000000001", scenario_id="s", owner_kind="student", owner_id=1, round_id="r1",
                objective_id="o")
    flag = keys.derive_flag(secret, **base)
    assert flag == keys.derive_flag(secret, **base) and keys.FLAG_RE.fullmatch(flag)
    # Known answer, computed here with the standard library only: HMAC-SHA256 over the canonical tuple.
    message = json.dumps(["cyberrange-flag-v1", "k000000000001", "s", "student", 1, "r1", "o"], separators=(",", ":"))
    assert flag == "CR{" + hmac.new(secret, message.encode(), hashlib.sha256).hexdigest()[:32] + "}"
    others = [keys.derive_flag(secret, **{**base, **change}) for change in (
        {"owner_id": 2}, {"round_id": "r2"}, {"objective_id": "p"}, {"scenario_id": "t"},
        {"owner_kind": "instructor", "owner_id": None}, {"key_id": "k000000000002"})]
    others.append(keys.derive_flag(bytes(32), **base))
    assert len({flag, *others}) == len(others) + 1
    # No field can be shifted into its neighbour: the tuple is canonical JSON, not a string join.
    assert keys.derive_flag(secret, **{**base, "scenario_id": "s|student"}) != keys.derive_flag(
        secret, **{**base, "scenario_id": "s", "owner_kind": "student"})


def test_flag_is_the_same_after_a_restart_and_survives_key_rotation(api):
    approve(api)
    ok(api.teach.post(f"/api/instructor/exercises/{SID}/assign", json={"usernames": ["alice", "bob"]}))
    transport = FakeTransport()
    first, flag = plant("alice", "lab-1", transport)
    again, same = plant("alice", "lab-1", transport)          # snapshot reset of the same lab: same round
    assert again["round_id"] == first["round_id"] and same == flag and transport.guest.planted == [flag]

    path = api.tmp / "flag-keys.json"                         # the operator rotates the key
    document = json.loads(path.read_text())
    document["keys"]["k0000000000ff"] = "ab" * 32
    document["active"] = "k0000000000ff"
    path.write_text(json.dumps(document))
    path.chmod(0o600)
    _, bobs = plant("bob", "lab-2")
    assert rounds.get(first["round_id"])["key_id"] != "k0000000000ff"
    assert ok(submit(api.alice, flag))["correct"] is True     # the old round still verifies with its old key
    assert ok(submit(api.bob, bobs))["correct"] is True


# ----------------------------------------------------------------------------- scoring

@pytest.fixture
def course(api):
    approve(api)
    ok(api.teach.post(f"/api/instructor/exercises/{SID}/assign", json={"usernames": ["alice", "bob"]}))
    return api


def test_each_student_scores_only_with_the_flag_of_their_own_round(course):
    _, alices = plant("alice", "lab-a")
    _, bobs = plant("bob", "lab-b")
    instructor = planter.plant_lab(context(FakeTransport(), lab_id="inst-1", owner_kind="instructor", owner_id=None,
                                           host_id="worker"))
    assert instructor["state"] == "planted" and len({alices, bobs}) == 2

    assert ok(submit(course.alice, bobs)) == {"scenario_id": SID, "correct": False, "solved": False, "attempts": 1,
                                             "solved_at": None}
    solved = ok(submit(course.alice, f"  {alices}\n"))
    assert (solved["correct"], solved["solved"], solved["attempts"]) == (True, True, 2)
    assert ok(submit(course.bob, alices))["correct"] is False
    assert ok(course.bob.get("/api/student/exercise"))["exercise"]["solved"] is False
    assert ok(submit(course.alice, alices))["attempts"] == 2  # already solved: checked, not recorded
    assert submit(course.alice, "x" * 513).status_code == 422 and submit(course.alice, " ").status_code == 422


def test_a_student_without_a_planted_round_cannot_score_even_with_a_real_flag(course):
    _, alices = plant("alice", "lab-a")
    refused = submit(course.bob, alices)                      # bob has no lab at all
    assert refused.status_code == 409 and refused.json()["detail"]["flag_state"] == "planned"

    broken = FakeTransport()
    broken.guest.fault = "write_fails"
    assert plant("bob", "lab-b", broken)[0]["state"] == "failed"
    refused = submit(course.bob, alices)
    assert refused.status_code == 409 and refused.json()["detail"] == {
        "code": "flag_not_ready", "message": "no verified flag is planted in your lab", "flag_state": "failed"}
    assert alices not in refused.text
    assert store_auth.list_submissions(student_id("bob")) == []           # not counted, nothing stored
    assert ok(course.bob.get("/api/student/exercise"))["exercise"]["flag_state"] == "failed"


def test_a_new_lab_is_a_new_round_and_the_old_solve_does_not_carry_over(course):
    first, old = plant("alice", "lab-1")
    assert ok(submit(course.alice, old))["solved"] is True

    second, new = plant("alice", "lab-2")                     # stop/start: a new lab
    assert second["round_id"] != first["round_id"] and new != old
    exercise = ok(course.alice.get("/api/student/exercise"))["exercise"]
    assert (exercise["solved"], exercise["attempts"], exercise["flag_state"]) == (False, 0, "planted")
    assert ok(submit(course.alice, old))["correct"] is False  # the previous round's flag is just a wrong answer
    assert ok(submit(course.alice, new))["solved"] is True

    history = rounds.scenario_rounds(SID, include_superseded=True)
    assert sorted(r["superseded"] for r in history) == [False, True]
    assert len(store_auth.list_submissions(student_id("alice"))) == 3     # old rounds keep their history
    rounds.end_lab("lab-2")                                   # the lab was stopped after the solve
    assert ok(course.alice.get("/api/student/exercise"))["exercise"]["solved"] is True


def test_planted_submissions_are_stored_as_digest_length_and_verdict_only(course):
    _, alices = plant("alice", "lab-a")
    _, bobs = plant("bob", "lab-b")
    for value in ("guess-one", bobs, alices):                 # wrong, another round's real flag, right
        ok(submit(course.alice, value))
    rows = store_auth.list_submissions(student_id("alice"))
    assert [(r["submitted"], r["submitted_len"], r["correct"]) for r in rows] == [
        (None, 9, False), (None, 36, False), (None, 36, True)]
    assert all(len(r["submitted_digest"]) == 64 and r["round_id"] for r in rows)
    stored = stored_bytes(course.tmp)
    for secret in (alices, bobs, "guess-one"):
        assert secret.encode() not in stored
    # The legacy scoring seam knows no round: it cannot score a planted exercise and keeps no text either.
    assert store_auth.record_submission(student_id("alice"), SID, alices)["correct"] is False
    assert alices.encode() not in stored_bytes(course.tmp)


def test_rate_limit_and_reset_keep_working_for_planted_exercises(course, monkeypatch):
    monkeypatch.setattr(store_auth, "FLAG_RATE_MAX", 3)
    _, alices = plant("alice", "lab-a")
    for _ in range(3):
        assert ok(submit(course.alice, WRONG))["correct"] is False
    limited = submit(course.alice, alices)
    assert limited.status_code == 429 and limited.headers["Retry-After"]
    plant("alice", "lab-a2")                                  # a new round does not reset the rate window
    assert submit(course.alice, WRONG).status_code == 429

    ok(course.teach.post(f"/api/instructor/exercises/{SID}/reset", json={"student_id": student_id("alice")}))
    assert ok(course.alice.get("/api/student/exercise"))["exercise"]["attempts"] == 0
    ok(course.teach.post(f"/api/instructor/exercises/{SID}/unassign", json={"student_id": student_id("alice")}))
    assert submit(course.alice, alices).status_code == 404    # revoked: no scoring


# ----------------------------------------------------------------------------- roles

def test_instructor_sees_placement_and_per_student_state_students_and_strangers_do_not(course):
    plant("alice", "lab-a")
    broken = FakeTransport()
    broken.guest.fault = "wrong_value"
    plant("bob", "lab-b", broken)

    state = ok(course.teach.get(f"/api/instructor/exercises/{SID}/flag"))
    assert state["plan_flag"]["flag_placement"]["path"] == "/tmp/.cr-exercise/flag.txt"
    assert {(r["username"], r["state"], r["error_code"]) for r in state["rounds"]} == {
        ("alice", "planted", None), ("bob", "failed", "readback_mismatch")}
    progress = {p["username"]: p["flag_state"] for p in ok(course.teach.get("/api/instructor/progress"))["progress"]}
    assert progress == {"alice": "planted", "bob": "failed"}

    for client in (course.alice, course.anonymous):
        assert client.get(f"/api/instructor/exercises/{SID}/flag").status_code in (401, 403)
        topology = ok(client.get(f"/api/planning/{SID}/topology"))
        scenario = ok(client.get(f"/api/scenario/{SID}")) if client.get(f"/api/scenario/{SID}").status_code == 200 else {}
        for body in (topology, scenario):
            assert "flag.txt" not in json.dumps(body) and "flag_placement" not in json.dumps(body)
    assert "flag_placement" in json.dumps(ok(course.teach.get(f"/api/planning/{SID}/topology")))


def test_reveal_is_instructor_only_uncached_and_audited_without_the_value(course):
    result, flag = plant("alice", "lab-a")
    url = f"/api/instructor/exercises/{SID}/rounds/{result['round_id']}/reveal"
    for client in (course.alice, course.bob, course.anonymous):
        assert client.post(url).status_code in (401, 403)
    assert rounds.audit_log() == []

    shown = course.teach.post(url)
    assert ok(shown) == {"round_id": result["round_id"], "flag": flag}
    assert shown.headers["cache-control"] == "no-store"
    assert course.teach.post(f"/api/instructor/exercises/other/rounds/{result['round_id']}/reveal").status_code == 404

    broken = FakeTransport()
    broken.guest.fault = "read_fails"
    failed, _ = plant("bob", "lab-b", broken)
    refused = course.teach.post(f"/api/instructor/exercises/{SID}/rounds/{failed['round_id']}/reveal")
    assert refused.status_code == 409 and refused.headers["cache-control"] == "no-store"

    log = rounds.audit_log(SID)
    assert [(e["action"], e["result"], e["subject_id"]) for e in log] == [
        ("reveal", "revealed", student_id("alice")), ("reveal", "refused", student_id("bob"))]
    assert log[0]["actor_id"] == store_auth.get_user_by_username("teach")["id"]
    assert flag.encode() not in stored_bytes(course.tmp)
