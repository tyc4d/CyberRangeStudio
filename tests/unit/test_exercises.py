"""Exercise catalog, assignment and flag scoring (student-platform Phase 5)."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api"))

from app import store, store_auth  # noqa: E402
from app.main import ROUTER_STATUS, app  # noqa: E402
from app.poc import store as poc_store  # noqa: E402
from app.poc.runner import payloads  # noqa: E402

STRUTS_MARKER = payloads.STRUTS_S2045_MARKER


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(store_auth, "_DB", tmp_path / "auth.db")
    monkeypatch.setattr(store, "_DB", tmp_path / "scenarios.db")
    monkeypatch.setattr(poc_store, "_DB", tmp_path / "poc.db")
    return tmp_path


@pytest.fixture
def client(db):
    store_auth.create_user("teach", "teach-pass", "instructor")
    store_auth.create_user("alice", "alice-pass", "student")
    store_auth.create_user("bob", "bob-pass", "student")
    return TestClient(app)


def login(client, username, password):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def make_scenario(sid="scn_ex", struts=False):
    services = [{"id": "svc1", "name": "web", "catalogue_component": "vuln-struts2-s2-045",
                 "cve": ["CVE-2017-5638"]}] if struts else [{"id": "svc1", "name": "web"}]
    store.create({"id": sid, "name": "exercise test", "actions": [], "relations": [], "services": services})
    return sid


@pytest.fixture
def ready(client):
    """An exercise with flag FLAG{x} assigned to alice."""
    sid = make_scenario()
    teach = login(client, "teach", "teach-pass")
    r = client.put(f"/api/instructor/exercises/{sid}", headers=teach,
                   json={"title": "Web 101", "difficulty": "easy", "flag": "FLAG{x}"})
    assert r.status_code == 200, r.text
    r = client.post(f"/api/instructor/exercises/{sid}/assign", headers=teach, json={"usernames": ["alice"]})
    assert r.status_code == 200, r.text
    return sid, teach, login(client, "alice", "alice-pass")


def test_routers_registered():
    assert ROUTER_STATUS["exercises"] == "ok" and ROUTER_STATUS["exercise_flag"] == "ok"


# ---------- store ----------

def test_exercise_store_rules(db):
    with pytest.raises(ValueError):
        store_auth.upsert_exercise("s1", title="t")              # new exercise needs a flag
    with pytest.raises(ValueError):
        store_auth.upsert_exercise("s1", flag="f")               # ... and a title
    with pytest.raises(ValueError):
        store_auth.upsert_exercise("s1", title="t", flag="f", difficulty="insane")
    ex = store_auth.upsert_exercise("s1", title="t", flag=" f ")
    assert ex["flag_set"] and ex["difficulty"] == "medium" and "flag" not in ex
    assert store_auth.get_flag("s1") == "f"                       # stripped
    store_auth.upsert_exercise("s1", description="d")             # partial update keeps the flag
    assert store_auth.get_flag("s1") == "f" and store_auth.get_exercise("s1")["description"] == "d"
    store_auth.set_flag("s1", "g")                                # legacy set-flag keeps exercises in step
    assert store_auth.get_flag("s1") == "g"
    assert [e["scenario_id"] for e in store_auth.list_exercises()] == ["s1"]


def test_submit_scoring_attempts_and_solved_state(db):
    s = store_auth.create_user("s", "pw", "student")
    store_auth.upsert_exercise("s1", title="t", flag="FLAG{ok}")
    r = store_auth.submit_flag(s["id"], "s1", "nope")
    assert (r["correct"], r["solved"], r["attempts"]) == (False, False, 1)
    r = store_auth.submit_flag(s["id"], "s1", "  FLAG{ok} ")
    assert (r["correct"], r["solved"], r["attempts"]) == (True, True, 2) and r["solved_at"]
    r = store_auth.submit_flag(s["id"], "s1", "again-wrong")      # after solving: not recorded, still solved
    assert (r["correct"], r["solved"], r["attempts"]) == (False, True, 2)
    assert len(store_auth.list_submissions(s["id"], "s1")) == 2
    with pytest.raises(KeyError):
        store_auth.submit_flag(s["id"], "not-an-exercise", "x")
    with pytest.raises(ValueError):
        store_auth.submit_flag(s["id"], "s1", "   ")
    with pytest.raises(ValueError):
        store_auth.submit_flag(s["id"], "s1", "x" * (store_auth.MAX_FLAG_LEN + 1))


def test_flag_compare_is_constant_time(db, monkeypatch):
    calls = []
    real = store_auth.hmac.compare_digest
    monkeypatch.setattr(store_auth.hmac, "compare_digest", lambda a, b: calls.append(1) or real(a, b))
    s = store_auth.create_user("s", "pw", "student")
    store_auth.upsert_exercise("s1", title="t", flag="FLAG{ok}")
    store_auth.submit_flag(s["id"], "s1", "FLAG{no}")
    assert calls


def test_rate_limit(db):
    s = store_auth.create_user("s", "pw", "student")
    store_auth.upsert_exercise("s1", title="t", flag="FLAG{ok}")
    for _ in range(3):
        store_auth.submit_flag(s["id"], "s1", "bad", rate_max=3, rate_window=60)
    with pytest.raises(store_auth.RateLimited) as e:
        store_auth.submit_flag(s["id"], "s1", "FLAG{ok}", rate_max=3, rate_window=60)
    assert 1 <= e.value.retry_after <= 60
    assert store_auth.exercise_score(s["id"], "s1")["attempts"] == 3     # the refused try is not recorded
    # A short window lets the student try again once it has passed.
    r = store_auth.submit_flag(s["id"], "s1", "FLAG{ok}", rate_max=3, rate_window=0.0)
    assert r["solved"]


# ---------- instructor API ----------

def test_instructor_routes_role_gate(client):
    sid = make_scenario()
    alice = login(client, "alice", "alice-pass")
    calls = [("get", "/api/instructor/exercises", None),
             ("get", "/api/instructor/progress", None),
             ("get", "/api/instructor/students", None),
             ("get", f"/api/instructor/exercises/{sid}/marker", None),
             ("put", f"/api/instructor/exercises/{sid}", {"title": "t", "flag": "f"}),
             ("post", f"/api/instructor/exercises/{sid}/assign", {"usernames": ["alice"]})]
    for method, path, body in calls:
        kw = {"json": body} if body is not None else {}
        assert getattr(client, method)(path, **kw).status_code == 401, path
        assert getattr(client, method)(path, headers=alice, **kw).status_code == 403, path
    assert store_auth.get_exercise(sid) is None


def test_student_routes_role_gate(client):
    teach = login(client, "teach", "teach-pass")
    assert client.post("/api/student/flag", json={"value": "x"}).status_code == 401
    assert client.post("/api/student/flag", headers=teach, json={"value": "x"}).status_code == 403
    assert client.get("/api/student/exercise", headers=teach).status_code == 403


def test_instructor_create_list_update_never_echoes_flag(client):
    sid = make_scenario()
    teach = login(client, "teach", "teach-pass")
    assert client.put("/api/instructor/exercises/nope", headers=teach,
                      json={"title": "t", "flag": "f"}).status_code == 404
    assert client.put(f"/api/instructor/exercises/{sid}", headers=teach, json={"title": "t"}).status_code == 422
    r = client.put(f"/api/instructor/exercises/{sid}", headers=teach,
                   json={"title": "Web 101", "difficulty": "hard", "description": "find it", "flag": "FLAG{secret}"})
    assert r.status_code == 200 and "FLAG{secret}" not in r.text
    assert r.json()["flag_source"] == "value" and r.json()["flag_set"]
    r = client.put(f"/api/instructor/exercises/{sid}", headers=teach, json={"title": "Web 102"})
    assert r.status_code == 200 and r.json()["title"] == "Web 102"
    assert store_auth.get_flag(sid) == "FLAG{secret}"
    listed = client.get("/api/instructor/exercises", headers=teach)
    assert listed.status_code == 200 and "FLAG{secret}" not in listed.text
    assert [e["title"] for e in listed.json()["exercises"]] == ["Web 102"]
    assert client.put(f"/api/instructor/exercises/{sid}", headers=teach,
                      json={"flag": "a", "seed_from_marker": True}).status_code == 422


def test_flag_seeded_from_real_exploit_marker(client):
    sid = make_scenario("scn_struts", struts=True)
    plain = make_scenario("scn_plain")
    teach = login(client, "teach", "teach-pass")
    info = client.get(f"/api/instructor/exercises/{sid}/marker", headers=teach).json()["markers"]
    assert [m["proof_id"] for m in info] == [payloads.STRUTS_S2045_PROOF_ID]
    assert info[0]["validated"] is False and STRUTS_MARKER not in str(info)
    r = client.put(f"/api/instructor/exercises/{sid}", headers=teach,
                   json={"title": "Struts", "seed_from_marker": True})
    assert r.status_code == 200, r.text
    assert r.json()["flag_source"] == "marker" and r.json()["proof_id"] == payloads.STRUTS_S2045_PROOF_ID
    assert STRUTS_MARKER not in r.text
    assert store_auth.get_flag(sid) == STRUTS_MARKER              # the exact marker validation checks
    # No vetted proof for the scenario -> refused, nothing created.
    r = client.put(f"/api/instructor/exercises/{plain}", headers=teach,
                   json={"title": "Plain", "seed_from_marker": True})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "no_marker"
    assert store_auth.get_exercise(plain) is None
    # A recorded objective_reached chain marks the marker as validated.
    poc_store.save_chain(sid, {"passes": True, "objective_reached": True})
    info = client.get(f"/api/instructor/exercises/{sid}/marker", headers=teach).json()["markers"]
    assert info[0]["validated"] is True and info[0]["objective_reached"] is True
    # A student who reaches the marker solves the exercise.
    client.post(f"/api/instructor/exercises/{sid}/assign", headers=teach, json={"usernames": ["alice"]})
    alice = login(client, "alice", "alice-pass")
    r = client.post("/api/student/flag", headers=alice, json={"value": STRUTS_MARKER})
    assert r.json()["correct"] and r.json()["solved"]


def test_assign_rules(client):
    sid = make_scenario()
    teach = login(client, "teach", "teach-pass")
    assert client.post(f"/api/instructor/exercises/{sid}/assign", headers=teach,
                       json={"usernames": ["alice"]}).status_code == 404          # not an exercise yet
    client.put(f"/api/instructor/exercises/{sid}", headers=teach, json={"title": "t", "flag": "f"})
    assert client.post(f"/api/instructor/exercises/{sid}/assign", headers=teach, json={}).status_code == 422
    assert client.post(f"/api/instructor/exercises/{sid}/assign", headers=teach,
                       json={"usernames": ["teach"]}).status_code == 422
    assert client.post(f"/api/instructor/exercises/{sid}/assign", headers=teach,
                       json={"usernames": ["ghost"]}).status_code == 404
    bob = store_auth.get_user_by_username("bob")
    r = client.post(f"/api/instructor/exercises/{sid}/assign", headers=teach,
                    json={"usernames": ["alice", "bob"], "student_ids": [bob["id"]]})
    assert r.status_code == 200 and len(r.json()["assigned"]) == 2
    students = client.get("/api/instructor/students", headers=teach).json()["students"]
    assert [s["username"] for s in students] == ["alice", "bob"]


# ---------- student API + progress ----------

def test_student_flag_flow_and_progress(client, ready):
    sid, teach, alice = ready
    ex = client.get("/api/student/exercise", headers=alice).json()["exercise"]
    assert ex["title"] == "Web 101" and ex["attempts"] == 0 and not ex["solved"] and "flag" not in ex
    r = client.post("/api/student/flag", headers=alice, json={"value": "FLAG{wrong}"})
    assert r.status_code == 200 and r.json() == {"scenario_id": sid, "correct": False, "solved": False,
                                                  "attempts": 1, "solved_at": None}
    r = client.post("/api/student/flag", headers=alice, json={"value": "FLAG{x}"})
    assert r.json()["correct"] and r.json()["solved"] and r.json()["attempts"] == 2
    assert client.post("/api/student/flag", headers=alice, json={"value": ""}).status_code == 422
    rows = client.get("/api/instructor/progress", headers=teach).json()["progress"]
    assert [(p["username"], p["solved"], p["attempts"]) for p in rows] == [("alice", True, 2)]
    assert "FLAG{x}" not in client.get("/api/instructor/progress", headers=teach).text


def test_student_without_exercise_and_foreign_scenario(client, ready):
    sid, teach, alice = ready
    bob = login(client, "bob", "bob-pass")
    assert client.get("/api/student/exercise", headers=bob).json() == {"exercise": None}
    r = client.post("/api/student/flag", headers=bob, json={"value": "FLAG{x}"})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "no_exercise"
    # Naming someone else's exercise does not let bob score on it.
    r = client.post("/api/student/flag", headers=bob, json={"value": "FLAG{x}", "scenario_id": sid})
    assert r.status_code == 404
    assert store_auth.list_submissions(store_auth.get_user_by_username("bob")["id"]) == []


def test_student_flag_rate_limited_over_api(client, ready, monkeypatch):
    sid, teach, alice = ready
    monkeypatch.setattr(store_auth, "FLAG_RATE_MAX", 2)
    for _ in range(2):
        assert client.post("/api/student/flag", headers=alice, json={"value": "no"}).status_code == 200
    r = client.post("/api/student/flag", headers=alice, json={"value": "FLAG{x}"})
    assert r.status_code == 429 and r.json()["detail"]["code"] == "rate_limited"
    assert int(r.headers["Retry-After"]) >= 1
