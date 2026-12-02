"""Auth & identity (student-platform workstream 1): store_auth, the require_user dependency and /api/auth."""
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api"))

from app import store, store_auth  # noqa: E402
from app.main import ROUTER_STATUS, app  # noqa: E402


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(store_auth, "_DB", tmp_path / "auth.db")
    monkeypatch.setattr(store, "_DB", tmp_path / "scenarios.db")
    return tmp_path


@pytest.fixture
def client(db):
    store_auth.create_user("teach", "teach-pass", "instructor")
    store_auth.create_user("alice", "alice-pass", "student")
    return TestClient(app)


def login(client, username, password):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def make_scenario(sid="scn_auth_test"):
    store.create({"id": sid, "name": "auth test", "actions": [], "relations": []})
    return sid


# ---------- store ----------

def test_password_hash_is_salted_and_verifies():
    a, b = store_auth.hash_password("pw"), store_auth.hash_password("pw")
    assert a != b and "pw" not in a
    assert store_auth.verify_password("pw", a)
    assert not store_auth.verify_password("nope", a)
    assert not store_auth.verify_password("pw", "garbage")


def test_create_user_rules(db):
    u = store_auth.create_user("bob", "pw", "student")
    assert u["role"] == "student" and store_auth.get_user(u["id"])["username"] == "bob"
    with pytest.raises(KeyError):
        store_auth.create_user("bob", "pw2", "student")
    with pytest.raises(ValueError):
        store_auth.create_user("eve", "pw", "admin")
    with pytest.raises(ValueError):
        store_auth.create_user("", "pw", "student")
    assert store_auth.authenticate("bob", "pw")["id"] == u["id"]
    assert store_auth.authenticate("bob", "bad") is None
    assert store_auth.authenticate("nobody", "pw") is None


def test_sessions_expire_and_delete(db):
    u = store_auth.create_user("bob", "pw", "student")
    live = store_auth.create_session(u["id"])
    assert store_auth.get_session_user(live["token"])["username"] == "bob"
    dead = store_auth.create_session(u["id"], ttl_seconds=-1)
    assert store_auth.get_session_user(dead["token"]) is None
    assert store_auth.delete_session(live["token"])
    assert store_auth.get_session_user(live["token"]) is None


def test_assignments_flags_submissions(db):
    s = store_auth.create_user("bob", "pw", "student")
    i = store_auth.create_user("t", "pw", "instructor")
    a1 = store_auth.assign(s["id"], "scn_1")
    assert store_auth.assign(s["id"], "scn_1")["id"] == a1["id"]  # idempotent
    assert [a["scenario_id"] for a in store_auth.list_assignments(s["id"])] == ["scn_1"]
    with pytest.raises(ValueError):
        store_auth.assign(i["id"], "scn_1")
    assert store_auth.record_submission(s["id"], "scn_1", "x")["correct"] is False  # no flag set yet
    store_auth.set_flag("scn_1", "FLAG{a}")
    assert store_auth.get_flag("scn_1") == "FLAG{a}"
    assert store_auth.record_submission(s["id"], "scn_1", " FLAG{a} ")["correct"] is True
    assert [x["correct"] for x in store_auth.list_submissions(s["id"], "scn_1")] == [False, True]


def test_seed_instructor_env_and_idempotent(db, monkeypatch):
    monkeypatch.setenv("CR_ADMIN_USER", "boss")
    monkeypatch.setenv("CR_ADMIN_PASS", "boss-pass")
    assert store_auth.seed_instructor()["username"] == "boss"
    assert store_auth.seed_instructor() is None
    assert len(store_auth.list_users("instructor")) == 1
    assert store_auth.authenticate("boss", "boss-pass")["role"] == "instructor"


def test_seed_instructor_random_password(db, monkeypatch, caplog):
    monkeypatch.delenv("CR_ADMIN_USER", raising=False)
    monkeypatch.delenv("CR_ADMIN_PASS", raising=False)
    with caplog.at_level("WARNING"):
        u = store_auth.seed_instructor()
    assert u["username"] == "instructor"
    assert "instructor" in caplog.text and "password" in caplog.text


# ---------- router + dependency ----------

def test_router_registered():
    assert ROUTER_STATUS["auth"] == "ok"


def test_login_ok_and_me(client):
    r = client.post("/api/auth/login", json={"username": "alice", "password": "alice-pass"})
    assert r.status_code == 200
    body = r.json()
    assert body["role"] == "student" and len(body["token"]) == 64
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.json() == {"username": "alice", "role": "student"}


def test_login_bad(client):
    assert client.post("/api/auth/login", json={"username": "alice", "password": "wrong"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "ghost", "password": "x"}).status_code == 401


def test_me_401_without_or_with_bad_token(client):
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/api/auth/me", headers={"Authorization": "Basic abc"}).status_code == 401


def test_logout_revokes_token(client):
    h = login(client, "alice", "alice-pass")
    assert client.post("/api/auth/logout", headers=h).status_code == 200
    assert client.get("/api/auth/me", headers=h).status_code == 401


def test_instructor_routes_role_gate(client):
    student = login(client, "alice", "alice-pass")
    for path, body in [("/api/auth/users", {"username": "x", "password": "y"}),
                       ("/api/auth/assign", {"username": "alice", "scenario_id": "s"}),
                       ("/api/auth/flag", {"scenario_id": "s", "value": "v"})]:
        assert client.post(path, json=body).status_code == 401
        assert client.post(path, json=body, headers=student).status_code == 403


def test_instructor_create_assign_flag(client):
    h = login(client, "teach", "teach-pass")
    r = client.post("/api/auth/users", json={"username": "carol", "password": "carol-pass", "role": "student"}, headers=h)
    assert r.status_code == 200 and r.json()["role"] == "student"
    carol_id = r.json()["id"]
    assert client.post("/api/auth/users", json={"username": "carol", "password": "z"}, headers=h).status_code == 409
    assert client.post("/api/auth/login", json={"username": "carol", "password": "carol-pass"}).status_code == 200

    sid = make_scenario()
    assert client.post("/api/auth/assign", json={"username": "carol", "scenario_id": sid}, headers=h).status_code == 200
    assert client.post("/api/auth/assign", json={"student_id": carol_id, "scenario_id": sid}, headers=h).status_code == 200
    assert [a["scenario_id"] for a in store_auth.list_assignments(carol_id)] == [sid]
    assert client.post("/api/auth/assign", json={"username": "teach", "scenario_id": sid}, headers=h).status_code == 422
    assert client.post("/api/auth/assign", json={"username": "ghost", "scenario_id": sid}, headers=h).status_code == 404
    assert client.post("/api/auth/assign", json={"username": "carol", "scenario_id": "scn_missing"}, headers=h).status_code == 404

    r = client.post("/api/auth/flag", json={"scenario_id": sid, "value": "FLAG{x}"}, headers=h)
    assert r.status_code == 200 and "FLAG{x}" not in r.text
    assert store_auth.get_flag(sid) == "FLAG{x}"
    assert client.post("/api/auth/flag", json={"scenario_id": "scn_missing", "value": "v"}, headers=h).status_code == 404


def test_existing_routes_stay_open(client):
    assert client.get("/api/health").status_code == 200
