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
from app.flags.test_planter import LIVE, FakeTransport, context, host, plan_with, prepared  # noqa: E402
from app.main import app  # noqa: E402
from app.planner.topology import connections_digest  # noqa: E402

SID = "scn-flag"
WRONG = "CR{" + "0" * 32 + "}"


@pytest.fixture
def db(tmp_path, monkeypatch):
    from app import config, provisioning
    from app.poc import store as poc_store
    monkeypatch.setattr(store_auth, "_DB", tmp_path / "auth.db")
    monkeypatch.setattr(store, "_DB", tmp_path / "scenarios.db")
    monkeypatch.setattr(provisioning, "_DB", tmp_path / "labs.db")
    monkeypatch.setattr(poc_store, "_DB", tmp_path / "poc.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    # Which lab the lab service reports as the student's ready lab. plant() makes the planted lab that one.
    monkeypatch.setattr(rounds, "live_lab_id", lambda student_id: LIVE.get(student_id))
    LIVE.clear()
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
    result = planter.plant_lab(context(transport, lab_id=lab_id, student=student_id(name)), prepared(SID))
    return result, (transport.guest.planted[-1] if transport.guest.planted else None)


def submit(client, value):
    return client.post("/api/student/flag", json={"value": value})


def stored_bytes(tmp):
    return b"\n".join(p.read_bytes() for p in sorted(tmp.rglob("*")) if p.is_file() and p.name != "flag-keys.json")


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
                                           host_id="worker"), prepared(SID))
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
    LIVE.clear()
    after = ok(course.alice.get("/api/student/exercise"))["exercise"]
    assert (after["solved"], after["flag_state"]) == (True, "planned")    # the solve stays; nothing more to submit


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
    assert {(r["username"], r["state"], r["error_code"], r["placement"]["host"], r["placement_current"])
            for r in state["rounds"]} == {("alice", "planted", None, "web", True),
                                          ("bob", "failed", "readback_mismatch", "web", True)}
    progress = {p["username"]: p["flag_state"] for p in ok(course.teach.get("/api/instructor/progress"))["progress"]}
    assert progress == {"alice": "planted", "bob": "failed"}
    assert "flag_placement" in json.dumps(ok(course.teach.get(f"/api/planning/{SID}/topology")))
    for client in (course.alice, course.anonymous):
        assert client.get(f"/api/instructor/exercises/{SID}/flag").status_code in (401, 403)


# Every route of the instructor workflow that names the scenario. For a scenario with a planted exercise
# each of them can show where the flag is (plan, notes, seed SQL in the Compose, records, a ZIP).
PLAN_ROUTES = [
    ("get", "/api/scenario/{id}"), ("get", "/api/scenario/{id}/versions"), ("get", "/api/scenario/{id}/source"),
    ("get", "/api/scenario/{id}/attack"), ("get", "/api/scenario/{id}/attackflow/export"),
    ("put", "/api/scenario/{id}"), ("post", "/api/scenario/{id}/actions"),
    ("get", "/api/planning/{id}/topology"), ("post", "/api/planning/{id}/topology"),
    ("post", "/api/planning/{id}/topology/approve"), ("post", "/api/planning/{id}/dependencies"),
    ("get", "/api/planning/{id}/inventory"), ("post", "/api/planning/{id}/inventory/override"),
    ("get", "/api/iac/{id}"), ("post", "/api/iac/{id}/generate"),
    ("get", "/api/deploy/{id}/status"), ("get", "/api/deploy/{id}/records"), ("get", "/api/deploy/{id}/preflight"),
    ("post", "/api/deploy/{id}/up"), ("post", "/api/deploy/{id}/down"), ("post", "/api/deploy/{id}/reset"),
    ("get", "/api/poc/{id}/report"), ("post", "/api/poc/{id}/export"), ("get", "/api/poc/{id}/export/download"),
    ("post", "/api/poc/{id}/plan"), ("get", "/api/validate/{id}/report"), ("post", "/api/validate/{id}/run"),
    ("post", "/api/ingest/{id}/supplement"),
]


def test_no_route_gives_a_student_or_a_stranger_the_plan_iac_records_or_export_of_a_planted_exercise(course):
    """High 5: whatever the route returns (JSON, Compose text, a ZIP), it answers 403 without an
    instructor session, so nothing has to be filtered field by field."""
    _, flag = plant("alice", "lab-a")
    placement = store.get(SID)["environment_plan"]["objectives"][0]["flag_placement"]
    registered = set(app.openapi()["paths"])
    for method, template in PLAN_ROUTES:
        assert template.replace("{id}", "{scenario_id}") in registered, template    # the list tracks real routes
        for client in (course.alice, course.anonymous):
            response = getattr(client, method)(template.format(id=SID), **({} if method == "get" else {"json": {}}))
            assert response.status_code == 403, (method, template, response.status_code)
            assert response.json()["detail"]["code"] == "instructor_required"
            for secret in (flag, placement["path"], ".cr-exercise", "flag_placement", "exercise_note"):
                assert secret not in response.text
    # Every scenario-scoped route of those routers is in the list above (a new route cannot slip past).
    from app.main import _PLAN_ROUTES
    for path in registered:                                   # the guard covers every scenario-scoped route
        if "{scenario_id}" in path and not path.startswith(("/api/instructor/", "/api/student/", "/api/auth/")):
            assert path.startswith(_PLAN_ROUTES), path
    # Students keep their own routes, and those hold neither the flag nor where it is.
    mine = json.dumps([ok(course.alice.get("/api/student/exercise")), ok(course.alice.get("/api/student/lab"))])
    for secret in (flag, placement["path"], placement["host"], "flag_placement", ".cr-exercise"):
        assert secret not in mine
    # The instructor still reads all of it.
    assert ok(course.teach.get(f"/api/scenario/{SID}"))["environment_plan"]["objectives"][0]["flag_placement"]


def test_a_scenario_without_a_planted_exercise_still_hides_the_placement_from_non_instructors(api):
    """Before any exercise exists the routes stay open as before, but the placement is filtered out."""
    for client in (api.alice, api.anonymous):
        topology = ok(client.get(f"/api/planning/{SID}/topology"))
        assert "flag_placement" not in json.dumps(topology) and "flag.txt" not in json.dumps(topology)
    assert "flag.txt" in json.dumps(ok(api.teach.get(f"/api/planning/{SID}/topology")))


# ----------------------------------------------------------------------------- review counter-examples

def test_a_stopped_lab_no_longer_scores_even_for_a_first_submission(course):
    """High 3: the lab is stopped before any attempt. Its flag is real, but the round is over."""
    result, flag = plant("alice", "lab-a")
    assert ok(course.alice.get("/api/student/exercise"))["exercise"]["flag_state"] == "planted"

    LIVE.clear()                                              # the lab service: no ready lab for alice any more
    refused = submit(course.alice, flag)
    assert refused.status_code == 409 and refused.json()["detail"]["flag_state"] == "planned"
    LIVE[student_id("alice")] = "lab-a"
    rounds.end_lab("lab-a")                                   # ... and the round itself is closed at stop time
    refused = submit(course.alice, flag)
    assert refused.status_code == 409 and flag not in refused.text
    mine = ok(course.alice.get("/api/student/exercise"))["exercise"]
    assert (mine["flag_state"], mine["solved"], mine["attempts"]) == ("planned", False, 0)
    assert store_auth.list_submissions(student_id("alice")) == []
    # The instructor cannot reveal the flag of a lab that is gone either.
    assert course.teach.post(f"/api/instructor/exercises/{SID}/rounds/{result['round_id']}/reveal").status_code == 409

    LIVE[student_id("alice")] = "another-lab"                 # a different lab is live: the old round is not it
    assert submit(course.alice, flag).status_code == 409


def test_the_lab_service_decides_which_lab_is_live(db, monkeypatch):
    """rounds.live_lab_id is the lab service's own answer: ready, and not being stopped."""
    from app import provisioning
    monkeypatch.undo()
    monkeypatch.setattr(provisioning, "_DB", db / "labs.db")
    with provisioning._Txn() as c:
        c.execute("INSERT INTO student_labs(lab_id, student_id, scenario_id, host_id, state) VALUES('L', 5, 's', 'h', 'ready')")
    assert rounds.live_lab_id(5) == "L" and rounds.live_lab_id(6) is None
    provisioning._update("L", stop_requested=1)
    assert rounds.live_lab_id(5) is None
    provisioning._update("L", stop_requested=0, state="stopping")
    assert rounds.live_lab_id(5) is None


def test_a_real_flag_is_never_stored_as_text_also_after_the_exercise_switched_to_a_typed_flag(course):
    """High 4: planted, then the instructor switches to a typed flag, then the student submits the old flag."""
    _, flag = plant("alice", "lab-a")
    ok(course.teach.put(f"/api/instructor/exercises/{SID}", json={"flag": "FLAG{typed}"}))
    assert ok(submit(course.alice, flag))["correct"] is False
    assert ok(submit(course.alice, f"prefix {flag} suffix"))["correct"] is False
    assert ok(submit(course.alice, "an ordinary guess"))["correct"] is False
    rows = store_auth.list_submissions(student_id("alice"))
    assert [r["submitted"] for r in rows] == [None, None, "an ordinary guess"]
    assert all(r["submitted_digest"] and r["submitted_len"] for r in rows[:2])
    store_auth.record_submission(student_id("alice"), SID, flag)          # the legacy seam as well
    assert flag.encode() not in stored_bytes(course.tmp)


def test_a_rejected_request_body_is_not_echoed_back(course):
    """High 4: a malformed submission that holds a flag. The 422 names the problem, not the input."""
    _, flag = plant("alice", "lab-a")
    for body in ({"value": [flag]}, {"value": {"flag": flag}}, {"scenario_id": flag}, {"value": 5, "x": flag}):
        response = course.alice.post("/api/student/flag", json=body)
        assert response.status_code == 422 and flag not in response.text and "input" not in response.text
        assert response.json()["detail"][0]["loc"]
    response = course.teach.put(f"/api/instructor/exercises/{SID}", json={"flag": [flag], "difficulty": flag})
    assert response.status_code == 422 and flag not in response.text


def test_a_flag_set_through_the_older_route_before_approval_is_kept(api):
    """High 7: the instructor set a flag with /api/auth/flag before any exercise existed, then approved."""
    ok(api.teach.post("/api/auth/flag", json={"scenario_id": SID, "value": "FLAG{mine}"}))
    assert store_auth.get_flag(SID) == "FLAG{mine}"
    approve(api)
    exercise = store_auth.get_exercise(SID)
    assert (exercise["flag_source"], exercise["flag_set"]) == ("value", True)
    assert store_auth.get_flag(SID) == "FLAG{mine}"
    ok(api.teach.post(f"/api/instructor/exercises/{SID}/assign", json={"usernames": ["alice"]}))
    assert plant("alice", "lab-a")[0] is None                 # nothing is planted for the instructor's own flag
    assert ok(submit(api.alice, "FLAG{mine}"))["correct"] is True


def test_only_an_instructor_session_can_approve_a_flag_placement(api):
    """High 2: the approve route still answers anyone, but that approval plants nothing."""
    plan = ok(api.anonymous.post(f"/api/planning/{SID}/topology/approve",
                                 json={"approved": True, "approved_by": "teach"}))
    assert plan["approval"]["approved"] is True
    assert store_auth.get_exercise(SID) is None and planter.prepare(SID) is None
    ok(api.alice.post(f"/api/planning/{SID}/topology/approve", json={"approved": True, "approved_by": "teach"}))
    assert store_auth.get_exercise(SID) is None

    saved = ok(api.teach.post(f"/api/planning/{SID}/topology/approve", json={"approved": True, "approved_by": "x"}))
    assert saved["approval"]["approved_by"] == "teach"        # the session's name, not what the body claims
    assert store_auth.get_exercise(SID)["flag_source"] == "planted" and planter.prepare(SID)["state"] == "ready"

    ok(api.teach.post(f"/api/planning/{SID}/topology/approve", json={"approved": False}))
    assert planter.prepare(SID)["state"] == "unsupported"     # taking the approval back takes the record back


def test_an_edited_ir_cannot_bring_its_own_approval(api):
    """High 2: a whole-IR save that carries an approval object. The server's own approval stays."""
    approve(api)
    ir = ok(api.teach.get(f"/api/scenario/{SID}"))
    moved = ir["environment_plan"]
    moved["objectives"][0]["flag_placement"]["host"] = "attacker"
    moved["approval"] = {"approved": True, "approved_by": "teach", "connections_digest": connections_digest(moved),
                         "placement_digest": profiles.placement_digest(moved)}
    saved = ok(api.teach.put(f"/api/scenario/{SID}", json={"ir": {"environment_plan": moved}}))
    assert saved["environment_plan"]["approval"]["placement_digest"] != profiles.placement_digest(moved)
    prepared = planter.prepare(SID)
    assert (prepared["state"], prepared["error_code"]) == ("unsupported", planter.E_NOT_APPROVED)
    assert plant("alice", "lab-a")[0]["state"] == "unsupported"


def test_scores_and_states_follow_the_exercise_revision(course):
    """Medium 3: solved as planted, then switched to typed: not solved until the typed flag is given.
    Switched back to planted: the old round shows as not plantable, exactly as submitting says."""
    _, flag = plant("alice", "lab-a")
    assert ok(submit(course.alice, flag))["solved"] is True
    ok(course.teach.put(f"/api/instructor/exercises/{SID}", json={"flag": "FLAG{typed}"}))
    mine = ok(course.alice.get("/api/student/exercise"))["exercise"]
    assert (mine["solved"], mine["attempts"]) == (False, 0) and "flag_state" not in mine
    assert [p["solved"] for p in ok(course.teach.get("/api/instructor/progress"))["progress"]
            if p["username"] == "alice"] == [False]
    assert ok(submit(course.alice, "FLAG{typed}"))["solved"] is True

    ok(course.teach.put(f"/api/instructor/exercises/{SID}", json={"use_planted_flag": True}))
    mine = ok(course.alice.get("/api/student/exercise"))["exercise"]
    assert (mine["flag_state"], mine["solved"], mine["attempts"]) == ("planned", False, 0)
    assert submit(course.alice, flag).status_code == 409      # the page and the scoring agree


def test_the_student_objective_is_the_one_of_their_own_lab_not_of_the_latest_plan(course):
    """High 1: the plan changes after the lab was deployed. The student's task stays their lab's task."""
    plant("alice", "lab-a")
    with store_auth._LOCK, store_auth._conn() as c:           # the exercise now records another objective kind
        c.execute("UPDATE exercises SET objective_kind='exfiltration' WHERE scenario_id=?", (SID,))
    assert ok(course.alice.get("/api/student/exercise"))["exercise"]["objective"] == {"kind": "capture_artifact"}
    assert ok(course.bob.get("/api/student/exercise"))["exercise"]["objective"] == {"kind": "exfiltration"}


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


# ----------------------------------------------------------------------------- second review

def test_the_export_bundle_is_for_instructors_whenever_the_plan_names_a_flag_place(api):
    """High 5: the ZIP holds the whole IR. Before any exercise exists, and after the flag source was
    changed to a typed flag, it still says where a flag would go."""
    export, download = f"/api/poc/{SID}/export", f"/api/poc/{SID}/export/download"
    for client in (api.anonymous, api.alice):                 # no exercise yet
        assert client.post(export, json={}).status_code == 403
        assert client.get(download).status_code == 403
    approve(api)
    ok(api.teach.post(f"/api/instructor/exercises/{SID}/assign", json={"usernames": ["alice"]}))
    ok(api.teach.put(f"/api/instructor/exercises/{SID}", json={"flag": "FLAG{typed}"}))      # typed now
    for client in (api.anonymous, api.alice):
        for answer in (client.post(export, json={}), client.get(download)):
            assert answer.status_code == 403 and b"flag.txt" not in answer.content
    assert api.teach.post(export, json={}).status_code != 403  # the instructor is not shut out by this rule
    # Other poc routes of a scenario without a planted exercise stay as they were.
    assert api.anonymous.get(f"/api/poc/{SID}/report").status_code != 403


def test_operator_recovery_routes_are_instructor_only_and_audited(course, monkeypatch):
    from app import provisioning

    class Backend:
        def __init__(self):
            self.calls = []

        def unresolved_flag_operations(self):
            return [{"operation_id": "a" * 32, "scenario_id": SID, "host_id": "lab-s1", "vmid": 900100,
                     "state": "uncertain", "updated_at": "then", "pid": 7, "nonce_sha256": "n" * 64,
                     "generation_id": "g" * 32}]

        def recover_flag_operation(self, operation_id, *, destroy=False):
            self.calls.append((operation_id, destroy))
            if operation_id != "a" * 32:
                return {"found": False, "released": False}
            if not destroy:
                return {"found": True, "released": False, "reason": "no_proof", "scenario_id": SID}
            return {"found": True, "released": True, "proof": "vm_destroyed", "scenario_id": SID}

    backend = Backend()
    provisioning.set_backend_factory(lambda: backend)
    try:
        for client in (course.alice, course.anonymous):
            assert client.get("/api/instructor/flag-operations").status_code in (401, 403)
            assert client.post(f"/api/instructor/flag-operations/{'a' * 32}/recover",
                               json={"destroy": True}).status_code in (401, 403)
            assert client.post("/api/instructor/labs/x/retry-cleanup").status_code in (401, 403)
        assert backend.calls == []
        denied = rounds.audit_log()                           # refused attempts are on the record too
        assert {(e["action"], e["result"]) for e in denied} == {("operator_denied", "denied")} and len(denied) == 6
        assert {e["actor_id"] for e in denied} == {0, student_id("alice")}

        (listed,) = ok(course.teach.get("/api/instructor/flag-operations"))["operations"]
        assert set(listed) == {"operation_id", "scenario_id", "host_id", "vmid", "state", "updated_at"}   # no nonce
        url = f"/api/instructor/flag-operations/{'a' * 32}/recover"
        refused = course.teach.post(url, json={})
        assert refused.status_code == 409 and refused.json()["detail"]["reason"] == "no_proof"
        assert ok(course.teach.post(url, json={"destroy": True, "reason": "guest agent is dead"})) == {
            "operation_id": "a" * 32, "released": True, "proof": "vm_destroyed", "removed": False}
        assert course.teach.post(f"/api/instructor/flag-operations/{'b' * 32}/recover", json={}).status_code == 404
        assert course.teach.post("/api/instructor/labs/nope/retry-cleanup").status_code == 404
    finally:
        provisioning.set_backend_factory(None)
    teach_id = store_auth.get_user_by_username("teach")["id"]
    log = [(e["action"], e["actor_id"], e["result"]) for e in rounds.audit_log() if e["action"] != "operator_denied"]
    assert log == [("list_flag_operations", teach_id, "listed:1"),
                   ("recover_flag_operation", teach_id, "intent"),
                   ("recover_flag_operation", teach_id, "refused:no_proof"),
                   ("recover_flag_operation", teach_id, "intent"),
                   ("recover_flag_operation", teach_id, "released:vm_destroyed"),
                   ("recover_flag_operation", teach_id, "intent"),
                   ("recover_flag_operation", teach_id, "refused:not_found"),
                   ("retry_lab_cleanup", teach_id, "intent"),
                   ("retry_lab_cleanup", teach_id, "refused")]
    assert any("guest agent is dead" in (e["detail"] or "") for e in rounds.audit_log())


# ----------------------------------------------------------------------------- third review

def test_nothing_is_destroyed_when_the_audit_intent_cannot_be_written(course, monkeypatch):
    """Critical 2.3: the audit write fails. The destructive call is not made at all."""
    from app import provisioning
    calls = []

    class Backend:
        def recover_flag_operation(self, operation_id, *, destroy=False):
            calls.append((operation_id, destroy))
            return {"found": True, "released": True, "removed": True, "proof": "own_vm_destroyed", "vmid": 900100,
                    "scenario_id": SID, "host_id": "worker", "generation_id": "g"}

    provisioning.set_backend_factory(lambda: Backend())
    real_audit = rounds.audit
    try:
        def broken(action, **fields):
            if fields.get("result") == "intent":
                raise sqlite3.OperationalError("database is locked")
            return real_audit(action, **fields)

        monkeypatch.setattr(rounds, "audit", broken)
        url = f"/api/instructor/flag-operations/{'a' * 32}/recover"
        refused = course.teach.post(url, json={"destroy": True})
        assert refused.status_code == 503 and refused.json()["detail"]["code"] == "audit_unavailable"
        assert course.teach.post("/api/instructor/labs/x/retry-cleanup").status_code == 503
        assert calls == []                                    # the backend was never asked

        monkeypatch.setattr(rounds, "audit", real_audit)
        assert ok(course.teach.post(url, json={"destroy": True}))["removed"] is True
        assert calls == [("a" * 32, True)]
        # The outcome write failing afterwards does not undo or hide the action: the intent is on record.
        def outcome_fails(action, **fields):
            if fields.get("result") != "intent":
                raise sqlite3.OperationalError("database is locked")
            return real_audit(action, **fields)

        monkeypatch.setattr(rounds, "audit", outcome_fails)
        assert course.teach.post(url, json={"destroy": True}).status_code == 200
    finally:
        provisioning.set_backend_factory(None)
    intents = [e for e in rounds.audit_log() if e["result"] == "intent"]
    assert len(intents) == 2 and all("destroy=True" in e["detail"] for e in intents)


def test_a_stored_export_is_judged_by_what_it_contains(api, monkeypatch, tmp_path):
    """High 5: an instructor exported while the plan named the flag place. Then the exercise got a typed
    flag and the plan lost its flag contract. The old ZIP still tells where the flag was: instructors only."""
    import zipfile
    from app.poc import export as poc_export
    approve(api)
    ok(api.teach.post(f"/api/instructor/exercises/{SID}/assign", json={"usernames": ["alice"]}))
    old_zip, plain_zip = tmp_path / "old.zip", tmp_path / "plain.zip"
    with zipfile.ZipFile(old_zip, "w") as bundle:             # what the export wrote back then
        bundle.writestr("scenario/scenario.json", json.dumps(store.get(SID)))
        bundle.writestr("README.md", "export")
    with zipfile.ZipFile(plain_zip, "w") as bundle:
        bundle.writestr("scenario/scenario.json", json.dumps({"id": SID, "name": "no plan"}))

    ok(api.teach.put(f"/api/instructor/exercises/{SID}", json={"flag": "FLAG{typed}"}))       # typed now
    ir = store.get(SID)
    for key in ("objectives", "scoring_objective_id"):        # and the current plan has no flag contract
        ir["environment_plan"].pop(key)
    ir["environment_plan"]["approval"] = {"approved": False}
    store.update(SID, ir, note="plan without contract")

    download = f"/api/poc/{SID}/export/download"
    monkeypatch.setattr(poc_export, "latest_bundle", lambda scenario_id: old_zip)
    for client in (api.anonymous, api.alice):
        answer = client.get(download)
        assert answer.status_code == 403 and b"flag.txt" not in answer.content and b"PK" not in answer.content[:2]
    kept = api.teach.get(download)
    assert kept.status_code == 200 and b"PK" == kept.content[:2]
    old_zip.write_bytes(b"not a zip at all")                  # unreadable: cannot be ruled out, so instructors only
    assert api.anonymous.get(download).status_code == 403
    monkeypatch.setattr(poc_export, "latest_bundle", lambda scenario_id: plain_zip)
    assert api.anonymous.get(download).status_code == 200     # a bundle without any placement stays as it was
