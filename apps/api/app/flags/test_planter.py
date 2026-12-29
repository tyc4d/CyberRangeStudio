"""plant_and_verify: fenced write + exact read-back, honest states, nothing secret in what it returns.

Fakes only. ``FakeGuest`` stands in for the containers of one lab and understands nothing but the
planter's fixed commands; ``FakeTransport`` stands in for the backend's fenced guest session.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app import store, store_auth
from app.flags import keys, planter, profiles, rounds
from app.planner.synthetic_data import FLAG_COLUMN, FLAG_ROW_KEY, SEED_SQL

SCN = "scn-flag"
FLAG_RE = re.compile(r"CR\{[0-9a-f]{32}\}")


class FakeGuest:
    """The containers of one lab. Runs only the planter's whitelisted commands; anything else is an error.

    Every command line it ever saw is kept in ``calls`` (argv only), so a test can prove that no flag was
    ever part of a command line. The flag arrives on stdin."""

    def __init__(self):
        self.files, self.rows, self.calls, self.containers = {}, {}, [], {}
        self.uid = 101              # the user this (nginx) container runs as
        self.fault = None           # write_fails | read_fails | wrong_value | stderr | substring | truncated | lost

    def container_id(self, service):
        return self.containers.get(service, hashlib.sha256(service.encode()).hexdigest())

    def run(self, service, argv, stdin=None):
        self.calls.append((service, list(argv)))
        assert not FLAG_RE.search(" ".join(argv)), "a flag was put into a command line"
        path = profiles.PROFILES[profiles.FILE_PROFILE]["path"]
        if argv[:4] == ["sh", "-c", planter._FILE_WRITE, "cr-flag"] and argv[4:] == [str(self.uid)]:
            assert FLAG_RE.fullmatch(stdin or "")
            return self._write(self.files, (service, path), stdin)
        if argv[:4] == ["sh", "-c", planter._FILE_READ, "cr-flag"] and argv[4:] == [str(self.uid)]:
            return self._read(self.files.get((service, path)), 22)
        if argv[:2] == ["sh", "-c"] and argv[2] in (planter._FILE_WRITE, planter._FILE_READ):
            return 26, "", ""                                  # another user than the one the service runs as
        if argv[0] == "psql" and argv[-2:] == ["-f", "-"]:
            return self._script(service, stdin, "postgres")
        if argv[0] == "psql" and argv[-2] == "-c":
            return self._query(service, argv[-1])
        if argv[:2] == ["sh", "-c"] and argv[2] in planter._MYSQL_CLIENT.values():
            engine = next(name for name, client in planter._MYSQL_CLIENT.items() if client == argv[2])
            return self._script(service, stdin, engine)
        if argv[:2] == ["sh", "-c"] and argv[2] in {c + ' -e "$1"' for c in planter._MYSQL_CLIENT.values()}:
            return self._query(service, argv[4])
        raise AssertionError(f"not a whitelisted flag command: {argv[:3]}")

    def _script(self, service, script, engine):
        begin = "BEGIN" if engine == "postgres" else "START TRANSACTION"
        write = re.fullmatch(
            re.escape(planter._SQL_QUIET[engine]) + rf"{begin};\nDELETE FROM (\w+) WHERE id = {FLAG_ROW_KEY};\n"
            rf"INSERT INTO \1 \([\w, ]+{FLAG_COLUMN}\) VALUES \({FLAG_ROW_KEY}, [^;]*'(CR\{{[0-9a-f]{{32}}\}})'\);\n"
            r"COMMIT;\n", script or "")
        assert write, script
        return self._write(self.rows, (service, write[1]), write[2])

    def _query(self, service, sql):
        read = re.fullmatch(rf"SELECT {FLAG_COLUMN} FROM (\w+) WHERE id = {FLAG_ROW_KEY};", sql)
        assert read, sql
        return self._read(self.rows.get((service, read[1])), 0)

    def _write(self, store_, key, value):
        if self.fault == "write_fails":
            return 1, "", "permission denied"
        if self.fault != "lost":
            store_[key] = value
        return 0, "", ""

    def _read(self, value, missing_code):
        if self.fault == "read_fails":
            return 1, "", "no such table"
        if value is None:
            return missing_code, "", ""
        out = {"wrong_value": "CR{" + "0" * 32 + "}\n", "substring": f"flag is {value}\n",
               "truncated": value[:-4] + "\n"}.get(self.fault, value + "\n")
        return 0, out, "WARNING: something" if self.fault == "stderr" else ""

    @property
    def planted(self):
        return sorted({*self.files.values(), *self.rows.values()})


class FakeTransport:
    """The backend's fenced guest session: records the identity it was asked to prove."""

    def __init__(self, guest=None):
        self.guest, self.sessions, self.inside = guest or FakeGuest(), [], False
        self.reject, self.raise_on, self.cut_output, self.exit_code = None, None, False, None

    @contextmanager
    def fenced_guest_session(self, scenario_id, **identity):
        self.sessions.append({"scenario_id": scenario_id, **identity, "commands": 0})
        if self.reject:
            raise self.reject if isinstance(self.reject, Exception) else RuntimeError(self.reject)
        self.inside = True
        try:
            yield SimpleNamespace(run=self._run, container_id=self._container_id)
        finally:
            self.inside = False

    def _container_id(self, service_id):
        assert self.inside, "a flag command ran outside its fence"
        return self.guest.container_id(service_id)

    def _run(self, service_id, argv, timeout=60, input_data=None):
        assert self.inside, "a flag command ran outside its fence"
        self.sessions[-1]["commands"] += 1
        if self.raise_on == self.sessions[-1]["commands"]:
            raise RuntimeError("guest process exceeded timeout")
        if self.exit_code is not None and self.exit_code[0] == self.sessions[-1]["commands"]:
            return {"exitcode": self.exit_code[1], "stdout": "", "stderr": ""}
        code, out, err = self.guest.run(service_id, argv, input_data)
        return {"exitcode": code, "stdout": out, "stderr": err, "truncated": self.cut_output}


NONCE = hashlib.sha256(b"creation-nonce").hexdigest()
COMPOSE = "c" * 64
SOURCE = "5" * 64                   # digest of the generated Compose that was handed to "up"


def prepared(scenario_id, source=SOURCE):
    """What a deploy path holds before "up": the approval, bound to the Compose it is about to deploy."""
    approved = planter.prepare(scenario_id)
    return approved if approved is None else {**approved, "compose_source_sha256": source}


def plant(lab_context):
    """What both deploy paths do: fix what is approved, then plant it in the lab that came up."""
    return planter.plant_lab(lab_context, prepared(lab_context.scenario_id))


def host(host_id, image, **extra):
    return {"id": host_id, "role": "server", "networks": ["scenario-internal"], "image_hint": image,
            "runtime": "container", "component_mode": "real", "services": [{"name": "s", "port": 80}], **extra}


def plan_with(placement_host, kind="file"):
    plan = {"hosts": [{"id": "attacker", "role": "attacker", "networks": ["external"]}, placement_host],
            "networks": [{"id": "external"}, {"id": "scenario-internal"}],
            "connections": [{"from_host": "attacker", "to_host": placement_host["id"], "port": 80}],
            "objectives": []}
    if kind == "db_row":
        plan["objectives"].append({"id": "composed-exfil-pii", "kind": "exfiltration", "epistemic_status": "composed",
                                   "target_host": placement_host["id"]})
    profiles.add_flag_objective(plan)
    return plan


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    """An approved plan with a file placement on ``web`` and its planted exercise. Returns a setter for the plan."""
    monkeypatch.setattr(store_auth, "_DB", tmp_path / "auth.db")
    monkeypatch.setattr(store, "_DB", tmp_path / "scenarios.db")
    monkeypatch.setattr(rounds, "_BOOT", "boot-test")
    monkeypatch.setattr(rounds, "live_lab_id", lambda student_id: LIVE.get(student_id))
    LIVE.clear()
    store_auth.create_user("alice", "pw", "student")
    store_auth.create_user("bob", "pw", "student")

    def install(plan, approve=True, exercise=True):
        from app.planner.topology import connections_digest
        plan["approval"] = {"approved": approve, "connections_digest": connections_digest(plan),
                            "placement_digest": profiles.placement_digest(plan)}
        if approve:          # an instructor session approved exactly this; the server keeps the record
            store_auth.record_flag_approval(SCN, placement_digest=profiles.placement_digest(plan),
                                            connections_digest=connections_digest(plan), ir_version=1, approved_by=1)
        else:
            store_auth.clear_flag_approval(SCN)
        ir = {"id": SCN, "name": "flag test", "ir_version": 1, "actions": [], "relations": [], "services": [],
              "environment_plan": plan}
        if store.get(SCN) is None:
            store.create(ir)
        else:
            store.update(SCN, ir, note="test")
        objective = profiles.scoring_objective(plan)
        if exercise and objective and objective.get("flag_placement"):
            store_auth.ensure_planted_exercise(SCN, title="flag test", objective_id=objective["id"],
                                               placement_digest=profiles.placement_digest(plan))
        return plan

    install(plan_with(host("web", "oss-nginx")))
    return install


LIVE: dict[int, str] = {}          # student id -> the lab that is "ready" for the lab service right now


def context(transport, *, lab_id="lab-a", student=1, **changes):
    fields = dict(backend="proxmox", scenario_id=SCN, lab_id=lab_id, owner_kind="student", owner_id=student,
                  deploy_mode="analysis", role="worker", transport=transport, vmid=900100,
                  host_id=f"lab-s{student}", generation_id="a" * 32, nonce_sha256=NONCE, compose_sha256=COMPOSE,
                  services=frozenset({"web", "db", "attacker"}), ir_version=1, compose_source_sha256=SOURCE)
    if fields["owner_kind"] == "student" and "owner_kind" not in changes:
        LIVE[student] = lab_id
    return planter.LabContext(**{**fields, **changes})


def everything_stored(tmp_path):
    """Every byte the platform keeps on disk, except the key file."""
    return b"\n".join(path.read_bytes() for path in sorted(tmp_path.rglob("*"))
                      if path.is_file() and path.name != "flag-keys.json")


# ----------------------------------------------------------------------------- the happy path

def test_file_flag_is_written_and_read_back_inside_one_fence(scenario, tmp_path):
    transport = FakeTransport()
    result = plant(context(transport))

    assert result["state"] == "planted" and result["placement_verified"] is True
    assert result["acquisition_verified"] is None            # the student's own path was not tested
    (session,) = transport.sessions
    assert session["commands"] == 2                          # write and read-back, same fence
    assert (session["vmid"], session["host_id"], session["generation_id"]) == (900100, "lab-s1", "a" * 32)
    (flag,) = transport.guest.planted
    assert FLAG_RE.fullmatch(flag)
    assert [service for service, _ in transport.guest.calls] == ["web", "web"]
    # State only: the flag is not in the result and not in anything the platform stored.
    assert flag not in json.dumps(result) and flag.encode() not in everything_stored(tmp_path)


@pytest.mark.parametrize("image, profile, database", [
    ("oss-postgres", "postgres-synthetic-row-v1", "postgres"),
    ("oss-mysql", "mysql-synthetic-row-v1", "app"),
    ("oss-mariadb", "mariadb-synthetic-row-v1", "app")])
def test_each_database_engine_gets_one_row_in_its_synthetic_table(scenario, image, profile, database):
    plan = scenario(plan_with(host("db", image, seed_data={"dataset": "synthetic-pii-v1", "synthetic": True}), "db_row"))
    placement = profiles.scoring_objective(plan)["flag_placement"]
    assert (placement["profile"], placement["database"], placement["table"], placement["column"],
            placement["row_key"]) == (profile, database, "customer_records", FLAG_COLUMN, FLAG_ROW_KEY)

    transport = FakeTransport()
    assert plant(context(transport))["state"] == "planted"
    assert plant(context(transport))["state"] == "planted"     # planting again is idempotent
    assert list(transport.guest.rows) == [("db", "customer_records")]
    write = transport.guest.calls[0][1]
    assert (database in write) if image == "oss-postgres" else write[2].endswith(" app")


@pytest.mark.parametrize("dataset", list(SEED_SQL))
def test_planted_row_fits_the_real_seed_schema_and_keeps_the_synthetic_rows(dataset):
    """The planter's SQL against the real seed SQL (SQLite stands in for the engines' shared SQL subset;
    the engine-only session settings at the top of the script are checked separately)."""
    from app.planner.synthetic_data import SEED_TABLES
    table, flag = SEED_TABLES[dataset], "CR{" + "ab" * 16 + "}"
    for engine in ("postgres", "mysql", "mariadb"):
        script, read = planter._sql(table, flag, engine)
        assert script.startswith(planter._SQL_QUIET[engine])      # logging is switched off before the flag appears
        assert script.index(flag) > len(planter._SQL_QUIET[engine]) and flag not in read
        db = sqlite3.connect(":memory:")
        db.executescript(SEED_SQL[dataset])
        portable = script[len(planter._SQL_QUIET[engine]):].replace("START TRANSACTION", "BEGIN")
        for _ in range(2):                                    # a retry leaves exactly one row
            db.executescript(portable)
        assert db.execute(read).fetchall() == [(flag,)]
        assert db.execute(f"SELECT COUNT(*), COUNT({FLAG_COLUMN}) FROM {table}").fetchone() == (26, 1)
        if table == "app_accounts":                           # never an account someone could log in with
            assert db.execute("SELECT account_role FROM app_accounts WHERE id=?", (FLAG_ROW_KEY,)).fetchone() == ("none",)
    width = int(re.search(rf"{FLAG_COLUMN} VARCHAR\((\d+)\)", SEED_SQL[dataset])[1])
    assert len(flag) <= width and flag not in SEED_SQL[dataset]
    assert "log_min_error_statement = 'panic'" in planter._SQL_QUIET["postgres"]


def test_commands_are_fixed_text_and_the_flag_is_never_in_a_command_line(scenario):
    flag = "CR{" + "1" * 32 + "}"
    placement = profiles.scoring_objective(store.get(SCN)["environment_plan"])["flag_placement"]
    write, stdin, read = planter.guest_commands(placement, flag)
    assert (write, stdin, read) == (["sh", "-c", planter._FILE_WRITE, "cr-flag", "101"], flag,
                                    ["sh", "-c", planter._FILE_READ, "cr-flag", "101"])
    assert placement["uid"] == 101                            # nginx's pinned user, from the catalogue
    for engine, profile in (("postgres", "postgres-synthetic-row-v1"), ("mysql", "mysql-synthetic-row-v1"),
                            ("mariadb", "mariadb-synthetic-row-v1")):
        row = {"kind": "db_row", "profile": profile, "host": "db", "table": "customer_records"}
        write, stdin, read = planter.guest_commands(row, flag)
        # Nothing a process list or a shell history could show holds the flag; it is on stdin only.
        assert flag not in " ".join(write) + " ".join(read) and flag in stdin
        assert stdin.startswith(planter._SQL_QUIET[engine])
    for script in (planter._FILE_WRITE, planter._FILE_READ):
        assert "-L" in script and profiles.FLAG_DIRECTORY in script and "CR{" not in script
    for bad in ("x'; DROP TABLE customer_records; --", "CR{../../etc/passwd}", "CR{" + "g" * 32 + "}", ""):
        with pytest.raises(profiles.PlacementError):
            planter.guest_commands(placement, bad)


# ----------------------------------------------------------------------------- never planted without read-back

@pytest.mark.parametrize("fault, code", [
    ("write_fails", planter.E_WRITE), ("read_fails", planter.E_READ), ("lost", planter.E_READ),
    ("wrong_value", planter.E_MISMATCH), ("substring", planter.E_MISMATCH), ("truncated", planter.E_MISMATCH),
    ("stderr", planter.E_READ)])
def test_any_fault_in_write_or_read_back_is_failed_not_planted(scenario, fault, code):
    transport = FakeTransport()
    transport.guest.fault = fault
    result = plant(context(transport))
    assert (result["state"], result["placement_verified"], result["error_code"]) == ("failed", False, code)
    assert not FLAG_RE.search(json.dumps(result))
    with pytest.raises(store_auth.FlagNotReady):              # and the lab cannot be scored
        store_auth.submit_flag(1, SCN, "CR{" + "0" * 32 + "}")


@pytest.mark.parametrize("command, code", [(1, planter.E_TIMEOUT), (2, planter.E_TIMEOUT)])
def test_a_timeout_after_the_write_started_is_unknown(scenario, command, code):
    transport = FakeTransport()
    transport.raise_on = command
    result = plant(context(transport))
    assert (result["state"], result["placement_verified"], result["error_code"]) == ("unknown", False, code)
    assert "timeout" not in json.dumps(result).replace(code, "")           # no raw error text
    # The same lab can be planted again (reset, re-entry): same round, verified this time.
    transport.raise_on = None
    again = plant(context(transport))
    assert again["state"] == "planted" and again["round_id"] == result["round_id"]


def test_a_rejected_lab_context_writes_nothing(scenario):
    transport = FakeTransport()
    transport.reject = "fenced guest session requires its matching active reservation generation"
    result = plant(context(transport))
    assert (result["state"], result["error_code"]) == ("failed", planter.E_CONTEXT)
    assert transport.guest.calls == [] and "reservation" not in json.dumps(result)

    # A context that lacks any one part of the lab's identity never reaches the backend at all.
    for index, broken in enumerate((
            {"vmid": None}, {"generation_id": None}, {"host_id": None}, {"nonce_sha256": None},
            {"compose_sha256": None}, {"role": "attacker"},
            {"role": "target"},                                     # a Target only exists in a kali-lab
            {"deploy_mode": "kali-lab"},                            # a kali-lab plants in the Target only
            {"deploy_mode": "kali-lab", "role": "target"},          # ... and needs the lab's host id
            {"lab_host_id": "lab-s1"},                              # a plain worker has no lab host id
            {"backend": "libvirt"})):
        fresh = FakeTransport(transport.guest)
        result = plant(context(fresh, lab_id=f"lab-broken-{index}", **broken))
        assert (result["state"], result["error_code"]) == ("failed", planter.E_CONTEXT), broken
        assert fresh.sessions == [], broken
    assert transport.guest.calls == []


def test_kali_lab_context_addresses_the_target_vm_with_its_nonce(scenario):
    transport = FakeTransport()
    result = plant(context(transport, deploy_mode="kali-lab", role="target", vmid=900101,
                           host_id="lab-s1-target", lab_host_id="lab-s1"))
    assert result["state"] == "planted"
    (session,) = transport.sessions
    assert (session["vmid"], session["host_id"], session["role"], session["lab_host_id"], session["nonce_sha256"],
            session["compose_sha256"]) == (900101, "lab-s1-target", "target", "lab-s1", NONCE, COMPOSE)
    assert NONCE not in json.dumps(result) and NONCE not in repr(context(transport))
    assert rounds.for_lab("lab-a")["reset_supported"] is False             # kali-lab reset is not supported


def test_state_is_planting_while_the_write_runs_and_an_interrupted_write_is_unknown(scenario, monkeypatch):
    seen = []

    class Watching(FakeTransport):
        def _run(self, service_id, argv, timeout=60, input_data=None):
            seen.append(rounds.for_lab("lab-a")["state"])
            return super()._run(service_id, argv, timeout, input_data)

    assert plant(context(Watching()))["state"] == "planted"
    assert seen == ["planting", "planting"]

    # The API process died between write and read-back: another process sees "unknown", never "planted".
    plant(context(FakeTransport()))
    with store_auth._LOCK, store_auth._conn() as c:
        c.execute("UPDATE flag_rounds SET state='planting', placement_verified=0, boot='dead-process'")
    assert rounds.for_lab("lab-a")["state"] == "unknown"
    with pytest.raises(store_auth.FlagNotReady) as refused:
        store_auth.submit_flag(1, SCN, "CR{" + "0" * 32 + "}")
    assert refused.value.flag_state == "unknown"


def test_a_state_that_cannot_be_saved_is_never_reported_as_planted(scenario, monkeypatch):
    real = rounds.set_state

    def failing(round_id, state, **kwargs):
        if state == "planted":
            raise sqlite3.OperationalError("disk full")
        return real(round_id, state, **kwargs)

    monkeypatch.setattr(rounds, "set_state", failing)
    result = plant(context(FakeTransport()))
    assert (result["state"], result["placement_verified"], result["error_code"]) == (
        "unknown", False, planter.E_RECORD)
    assert rounds.for_lab("lab-a")["state"] == "planting"                 # not planted in the table either


def test_restart_of_the_lab_voids_the_old_verification_until_read_back_again(scenario):
    transport = FakeTransport()
    first = plant(context(transport))
    transport.guest.files.clear()                             # the container was recreated: tmpfs is empty
    transport.guest.fault = "lost"
    second = plant(context(transport))            # the same lab is prepared again
    assert second["round_id"] == first["round_id"]
    assert (second["state"], second["placement_verified"]) == ("failed", False)


# ----------------------------------------------------------------------------- what is (not) planted

def test_nothing_is_planted_without_approval_or_for_an_instructor_chosen_flag(scenario):
    plan = store.get(SCN)["environment_plan"]
    transport = FakeTransport()

    scenario(plan, approve=False)
    result = plant(context(transport))
    assert (result["state"], result["error_code"]) == ("unsupported", planter.E_NOT_APPROVED)

    scenario(plan)                                            # approved, then the placement is edited
    edited = store.get(SCN)
    profiles.scoring_objective(edited["environment_plan"])["flag_placement"]["host"] = "attacker"
    store.update(SCN, edited, note="edit")
    result = plant(context(transport, lab_id="lab-b"))
    assert (result["state"], result["error_code"]) == ("unsupported", planter.E_NOT_APPROVED)

    scenario(plan)
    store_auth.upsert_exercise(SCN, flag="FLAG{typed}")       # the instructor's own flag: no planting at all
    assert plant(context(transport, lab_id="lab-c")) is None
    assert transport.guest.calls == []


def test_a_placement_outside_the_whitelist_is_refused_before_any_write(scenario):
    plan = store.get(SCN)["environment_plan"]
    approved = prepared(SCN)
    for change in ({"path": "/etc/cron.d/flag"}, {"profile": "host-root-v9"}, {"host": "nowhere"},
                   {"kind": "db_row"}, {"mode": "4755"}, {"uid": 0}):
        forged = {**approved, "placement": {**approved["placement"], **change}}
        transport = FakeTransport()
        result = planter.plant_and_verify(context(transport, lab_id=f"lab-{list(change)[0]}"), forged)
        assert (result["state"], result["error_code"]) == ("unsupported", planter.E_PROFILE), change
        assert transport.sessions == []
    # A profile that does not fit the host's deployed image (a database profile on the web server).
    with pytest.raises(profiles.PlacementError):
        profiles.validate_placement(plan, {"kind": "db_row", "profile": "postgres-synthetic-row-v1", "host": "web",
                                           "database": "postgres", "table": "customer_records",
                                           "column": FLAG_COLUMN, "row_key": FLAG_ROW_KEY})


def test_missing_key_fails_closed_and_is_never_recreated(scenario, tmp_path):
    transport = FakeTransport()
    assert plant(context(transport))["state"] == "planted"
    (tmp_path / "flag-keys.json").unlink()

    result = plant(context(transport))            # the same round: its key is gone
    assert (result["state"], result["error_code"]) == ("failed", planter.E_KEY)
    result = plant(context(transport, lab_id="lab-new"))
    assert (result["state"], result["error_code"]) == ("failed", planter.E_KEY)
    assert not (tmp_path / "flag-keys.json").exists()         # not silently regenerated
    with pytest.raises(store_auth.FlagNotReady):
        store_auth.submit_flag(1, SCN, transport.guest.planted[0])


def local_context(lab_id):
    return context(None, backend="local-docker", owner_kind="instructor", owner_id=None, vmid=None, host_id=None,
                   generation_id=None, nonce_sha256=None, lab_id=lab_id)


def test_local_docker_runs_through_the_guarded_exec_and_keeps_d6(scenario, monkeypatch):
    from app.deploy.backends import local_docker
    guest = FakeGuest()

    def exec_in_service(scenario_id, service_id, command, timeout=10, input_text=None):
        code, out, err = guest.run(service_id, command, input_text)
        return {"returncode": code, "stdout": out, "stderr": err}

    monkeypatch.setattr(local_docker, "exec_in_service", exec_in_service)
    monkeypatch.setattr(local_docker, "_compose_command", lambda sid, op, extra=None, timeout=60, **_: {
        "returncode": 0, "stdout": "cid-web\n", "stderr": ""})
    assert plant(local_context("local-1"))["state"] == "planted"

    # D6 stays: the guarded exec refuses a deliberately vulnerable image, and that is a failed plant.
    monkeypatch.setattr(local_docker, "exec_in_service", lambda *a, **k: {
        "returncode": 2, "stdout": "", "stderr": "local Docker checks are disabled for deliberately vulnerable images"})
    refused = plant(local_context("local-2"))
    assert (refused["state"], refused["error_code"]) == ("failed", planter.E_WRITE)

    # A local command that timed out (exit 124) may or may not have written: unknown, not failed.
    monkeypatch.setattr(local_docker, "exec_in_service", lambda *a, **k: {
        "returncode": 124, "stdout": "", "stderr": "command timed out after 60s"})
    timed_out = plant(local_context("local-3"))
    assert (timed_out["state"], timed_out["error_code"]) == ("unknown", planter.E_TIMEOUT)


def test_key_file_is_private_and_a_tampered_one_is_refused(scenario, tmp_path):
    plant(context(FakeTransport()))
    path = tmp_path / "flag-keys.json"
    assert path.stat().st_mode & 0o777 == 0o600
    document = json.loads(path.read_text())
    key_id = document["active"]
    assert document["keys"][key_id].encode() not in everything_stored(tmp_path)   # the key is nowhere else

    path.chmod(0o644)
    with pytest.raises(keys.KeyUnavailable):
        keys.key(key_id)
    path.chmod(0o600)
    target = tmp_path / "elsewhere.json"
    target.write_text(path.read_text())
    target.chmod(0o600)
    path.unlink()
    path.symlink_to(target)
    with pytest.raises(keys.KeyUnavailable):
        keys.key(key_id)



# ----------------------------------------------------------------------------- review counter-examples

def test_a_read_back_that_was_cut_off_is_not_planted_even_when_what_is_visible_matches(scenario):
    """High 6: QGA marked the output truncated; the visible part equals the flag. Still not verified."""
    transport = FakeTransport()
    transport.cut_output = True
    result = plant(context(transport))
    assert (result["state"], result["placement_verified"], result["error_code"]) == (
        "failed", False, planter.E_TRUNCATED)
    assert transport.guest.planted                             # the value really is there; it is just not proven


def test_a_command_stopped_by_the_guest_time_limit_is_unknown(scenario):
    for command in (1, 2):
        transport = FakeTransport()
        transport.exit_code = (command, 124)
        result = plant(context(transport, lab_id=f"lab-limit-{command}"))
        assert (result["state"], result["error_code"]) == ("unknown", planter.E_TIMEOUT)


def test_an_unfinished_earlier_flag_command_keeps_the_round_unknown_and_writes_nothing(scenario):
    """Critical 2: the fence refuses while an earlier flag command may still run; that is not a failure
    that could be retried away, and nothing is written."""
    class FlagOperationUnresolved(RuntimeError):
        pass

    transport = FakeTransport()
    transport.reject = FlagOperationUnresolved("an earlier flag command may still be running in this lab")
    result = plant(context(transport))
    assert (result["state"], result["placement_verified"], result["error_code"]) == (
        "unknown", False, planter.E_UNRESOLVED)
    assert transport.guest.calls == []
    with pytest.raises(store_auth.FlagNotReady):
        store_auth.submit_flag(1, SCN, "CR{" + "0" * 32 + "}")


def test_a_container_that_was_replaced_between_write_and_read_back_is_not_planted(scenario):
    """High 1: the write went to one container; by the read-back the service runs another one."""
    class Recreated(FakeTransport):
        def _run(self, service_id, argv, timeout=60, input_data=None):
            answer = super()._run(service_id, argv, timeout, input_data)
            if input_data is None:                             # after the read-back the container id changed
                self.guest.containers[service_id] = "cid-new"
            return answer

    result = plant(context(Recreated()))
    assert (result["state"], result["error_code"]) == ("failed", planter.E_CONTAINER)
    gone = FakeTransport()
    gone.guest.containers["web"] = ""                          # the service has no container at all
    result = plant(context(gone, lab_id="lab-gone"))
    assert (result["state"], result["error_code"]) == ("failed", planter.E_CONTAINER) and gone.guest.calls == []


def test_a_plan_approved_after_up_is_not_applied_to_the_lab_that_is_already_deployed(scenario):
    """High 1: plan A is deployed; before the first plant the scenario switches to approved plan B.
    The lab gets A's placement or nothing. It is never pointed at a service that only B has."""
    approved_a = prepared(SCN)                          # fixed before "up", with plan A (service web)
    scenario(plan_with(host("shop", "oss-nginx")))             # plan B, approved, places the flag on "shop"
    transport = FakeTransport()
    lab = context(transport, services=frozenset({"web", "attacker"}))       # what was really deployed: plan A

    result = planter.plant_lab(lab, approved_a)
    assert result["state"] == "planted" and [service for service, _ in transport.guest.calls] == ["web", "web"]

    # Had the caller taken the latest plan instead, the deployed Compose has no such service: refused, no write.
    other = FakeTransport()
    late = planter.plant_lab(context(other, lab_id="lab-late", services=frozenset({"web", "attacker"})),
                             prepared(SCN))
    assert (late["state"], late["error_code"]) == ("unsupported", planter.E_NOT_DEPLOYED) and other.sessions == []

    # Planting the first lab again (reset, re-entry) uses its own record, not plan B.
    again = planter.replant_lab("lab-a", transport=transport)
    assert again["state"] == "planted" and {service for service, _ in transport.guest.calls} == {"web"}
    # ... and it refuses a lab that is not the VM, generation, nonce or Compose it recorded.
    for change in ({"vmid": 900199}, {"generation_id": "b" * 32}):
        moved = planter.replant_lab("lab-a", transport=FakeTransport(transport.guest), **change)
        assert (moved["state"], moved["error_code"]) == ("failed", planter.E_CONTEXT), change
    for change in ({"nonce_sha256": "0" * 64}, {"compose_sha256": "0" * 64}):
        swapped = planter.plant_lab(context(FakeTransport(transport.guest), **change), approved_a)
        assert (swapped["state"], swapped["error_code"]) == ("failed", planter.E_CONTEXT), change


def test_an_approval_object_inside_the_ir_is_not_enough_to_plant(scenario):
    """High 2: the IR says approved with matching digests, but no instructor session recorded it."""
    plan = store.get(SCN)["environment_plan"]
    assert planter.prepare(SCN)["state"] == "ready"
    store_auth.clear_flag_approval(SCN)                        # the IR still carries its approval object
    assert plan["approval"]["approved"] is True
    prepared = planter.prepare(SCN)
    assert (prepared["state"], prepared["error_code"]) == ("unsupported", planter.E_NOT_APPROVED)
    transport = FakeTransport()
    assert plant(context(transport))["state"] == "unsupported" and transport.sessions == []

    # A record for another placement, other connections or another scenario version does not count either.
    from app.planner.topology import connections_digest
    good = dict(placement_digest=profiles.placement_digest(plan), connections_digest=connections_digest(plan),
                ir_version=1)
    for change in ({"placement_digest": "0" * 64}, {"connections_digest": "0" * 64}, {"ir_version": 2}):
        store_auth.record_flag_approval(SCN, **{**good, **change}, approved_by=1)
        assert planter.prepare(SCN)["state"] == "unsupported", change
    store_auth.record_flag_approval(SCN, **good, approved_by=1)
    assert planter.prepare(SCN)["state"] == "ready"


def run_script(script, tmp_path, stdin=None, uid=None):
    """Run one of the planter's real shell scripts with /bin/sh, with the flag directory moved under tmp_path."""
    assert profiles.FLAG_DIRECTORY in script
    local = script.replace(profiles.FLAG_DIRECTORY, str(tmp_path / ".cr-exercise"))
    done = subprocess.run(["/bin/sh", "-c", local, "cr-flag", str(os.getuid() if uid is None else uid)],
                          input=stdin, capture_output=True, text=True, timeout=20)
    return done.returncode, done.stdout, done.stderr


def test_the_real_file_scripts_create_safely_and_refuse_links_and_foreign_modes(tmp_path):
    """Medium 1: the shell text itself, executed. Exclusive create, atomic replace, owner and mode checks,
    links refused. (Another user's directory cannot be made here; the owner check is exercised by mode.)"""
    flag, directory = "CR{" + "ab" * 16 + "}", tmp_path / ".cr-exercise"
    target = directory / "flag.txt"
    # Run as another user than the one the placement pins: nothing is created, nothing is read.
    assert run_script(planter._FILE_WRITE, tmp_path, flag, uid=os.getuid() + 1)[0] == 26 and not directory.exists()
    assert run_script(planter._FILE_WRITE, tmp_path, flag)[0] == 0
    assert run_script(planter._FILE_READ, tmp_path, uid=os.getuid() + 1)[0] == 26
    assert run_script(planter._FILE_READ, tmp_path) == (0, flag, "")
    assert (target.stat().st_mode & 0o777, directory.stat().st_mode & 0o777) == (0o444, 0o755)
    assert target.stat().st_uid == os.getuid() and [p.name for p in directory.iterdir()] == ["flag.txt"]

    other = "CR{" + "cd" * 16 + "}"                           # replacing a read-only file works and is atomic
    assert run_script(planter._FILE_WRITE, tmp_path, other)[0] == 0
    assert run_script(planter._FILE_READ, tmp_path)[1] == other
    assert run_script(planter._FILE_WRITE, tmp_path, other + "x" * 500)[0] == 0      # at most 64 bytes are kept
    assert len(target.read_text()) == 64

    # A link where the file should be: the read refuses it; the write replaces the link, never follows it.
    victim = tmp_path / "victim"
    victim.write_text("untouched")
    target.unlink()
    target.symlink_to(victim)
    assert run_script(planter._FILE_READ, tmp_path)[0] == 22
    assert run_script(planter._FILE_WRITE, tmp_path, flag)[0] == 0
    assert victim.read_text() == "untouched" and not target.is_symlink() and target.read_text() == flag

    target.chmod(0o644)                                       # somebody loosened the file
    assert run_script(planter._FILE_READ, tmp_path)[0] == 24
    target.chmod(0o444)
    directory.chmod(0o777)                                    # ... or the directory
    assert run_script(planter._FILE_READ, tmp_path)[0] == 24
    assert run_script(planter._FILE_WRITE, tmp_path, flag)[0] == 0 and directory.stat().st_mode & 0o777 == 0o755

    # A link where the directory should be: nothing is written through it, nothing is read through it.
    target.chmod(0o644)
    target.unlink()
    directory.rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    directory.symlink_to(elsewhere)
    assert run_script(planter._FILE_WRITE, tmp_path, flag)[0] == 21
    assert run_script(planter._FILE_READ, tmp_path)[0] == 22 and list(elsewhere.iterdir()) == []



# ----------------------------------------------------------------------------- second review

def test_an_approval_and_a_compose_of_different_versions_are_never_mixed(scenario):
    """High 1: the Compose that was deployed and the approval come from different versions of the scenario
    (same service name, another image). The lab is refused before any session opens."""
    approved = prepared(SCN)
    for change in ({"compose_source_sha256": "0" * 64}, {"compose_source_sha256": None}, {"ir_version": 2},
                   {"ir_version": None}):
        transport = FakeTransport()
        result = planter.plant_lab(context(transport, lab_id=f"lab-mix-{list(change.values())[0]}", **change), approved)
        assert (result["state"], result["error_code"]) == ("unsupported", planter.E_VERSION_MIX), change
        assert transport.sessions == []
    # An approval that was never bound to a Compose (prepare() alone) is not enough either.
    bare = FakeTransport()
    unbound = planter.plant_lab(context(bare, lab_id="lab-unbound"), planter.prepare(SCN))
    assert unbound["error_code"] == planter.E_VERSION_MIX and bare.sessions == []


def test_deployment_snapshot_reads_compose_and_approval_from_one_version(scenario):
    """High 1: the scenario changes between reading the Compose and reading the approval."""
    reads = []

    def read_then_change():
        reads.append(store.get(SCN)["ir_version"])
        if len(reads) == 1:                                   # another plan is approved while the Compose is read
            scenario(plan_with(host("web", "oss-postgres", seed_data={"dataset": "synthetic-pii-v1",
                                                                      "synthetic": True}), "db_row"))
            changed = store.get(SCN)
            store.update(SCN, changed, note="edit", bump_version=True)
        return f"compose-of-read-{len(reads)}"

    compose, approved, ir = planter.deployment_snapshot(SCN, read_then_change)
    assert compose == "compose-of-read-2" and len(reads) == 2      # the pair was read again, as one version
    assert ir == store.get(SCN)
    assert approved["compose_source_sha256"] == hashlib.sha256(b"compose-of-read-2").hexdigest()
    assert approved["ir_version"] == store.get(SCN)["ir_version"]

    def always_changing():
        current = store.get(SCN)
        store.update(SCN, current, note="edit", bump_version=True)
        return "compose"

    with pytest.raises(planter.SnapshotChanged):
        planter.deployment_snapshot(SCN, always_changing)


def test_a_planted_exercise_whose_plan_lost_its_flag_contract_is_not_nothing_to_plant(scenario):
    """High 2: the plan was replaced by one without objectives. That is "not approved", never "no flag"."""
    ir = store.get(SCN)
    for key in ("objectives", "scoring_objective_id"):
        ir["environment_plan"].pop(key)
    ir["environment_plan"]["approval"].pop("placement_digest")
    store.update(SCN, ir, note="legacy plan")
    answer = planter.prepare(SCN)
    assert answer is not None and (answer["state"], answer["error_code"]) == ("unsupported", planter.E_NOT_APPROVED)
    store_auth.upsert_exercise(SCN, flag="FLAG{typed}")       # only an instructor-chosen flag means "none"
    assert planter.prepare(SCN) is None


def test_an_older_operations_late_result_never_overwrites_a_newer_state(scenario):
    """High 3: a plant is running; the lab is voided meanwhile (a reset started). The plant's own result,
    arriving later, is dropped."""
    class VoidedMeanwhile(FakeTransport):
        def _run(self, service_id, argv, timeout=60, input_data=None):
            answer = super()._run(service_id, argv, timeout, input_data)
            if input_data is None:                             # after the read-back, before the result is stored
                planter.invalidate("lab-a")
            return answer

    result = plant(context(VoidedMeanwhile()))
    assert (result["state"], result["placement_verified"], result["error_code"]) == ("unknown", False, planter.E_RESET)
    assert rounds.for_lab("lab-a")["state"] == "unknown"
    assert plant(context(FakeTransport()))["state"] == "planted"          # a new plant proves it again


def test_reveal_is_only_for_the_live_round_of_the_current_exercise(scenario):
    first = plant(context(FakeTransport()))
    assert rounds.reveal(first["round_id"], actor_id=9)
    plant(context(FakeTransport(), lab_id="lab-b"))            # a newer round replaced it
    assert rounds.reveal(first["round_id"], actor_id=9) is None
    second = rounds.for_lab("lab-b")
    store_auth.upsert_exercise(SCN, flag="FLAG{typed}")        # the flag source was changed
    assert rounds.reveal(second["round_id"], actor_id=9) is None
    assert [entry["result"] for entry in rounds.audit_log(SCN)] == ["revealed", "refused", "refused"]


def test_diagnostic_text_never_keeps_a_flag_or_where_it_is():
    from app.flags.scrub import scrub, scrub_text
    flag = "CR{" + "ab" * 16 + "}"
    leak = (f"sh: can't create /tmp/.cr-exercise/flag.txt: denied; psql: INSERT INTO customer_records "
            f"(id, full_name, exercise_note) VALUES (9001, 'Exercise record', '{flag}') WHERE id = 9001")
    clean = scrub_text(leak)
    for secret in (flag, ".cr-exercise", "flag.txt", "exercise_note", "9001", "customer_records"):
        assert secret not in clean
    assert "can't create" in clean and "denied" in clean       # ordinary text stays readable
    data = scrub_text('error {"host": "web", "table": "app_accounts", "row_key": 9001, "profile": "x"} on web')
    assert '"web"' not in data and "app_accounts" not in data and data.endswith("on web")
    assert ".cr-exercise" not in str(scrub({"a": [leak], leak: (leak,)}))



def restart_api(monkeypatch):
    """What an API restart does to this module's state: a new process, nothing kept in memory."""
    import importlib
    live = rounds.live_lab_id
    importlib.reload(rounds)
    monkeypatch.setattr(rounds, "live_lab_id", live)


def test_a_void_survives_a_failed_row_update_and_an_api_restart(scenario, monkeypatch):
    """Fourth review, critical 1: the lab's flag is gone, the row update that voids the read-back fails
    with a database error, and then the API restarts. The round's row still says "planted"; the old flag
    must not score, before or after the restart, until a plant writes "planted" again."""
    transport = FakeTransport()
    assert plant(context(transport))["state"] == "planted"
    (flag,) = transport.guest.planted
    transport.guest.files.clear()

    real = rounds.set_state
    monkeypatch.setattr(rounds, "set_state", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    planter.invalidate("lab-a", planter.E_RECHECK)             # the void itself is durable; no error to hide
    monkeypatch.setattr(rounds, "set_state", real)
    round_id = rounds.for_lab("lab-a")["round_id"]
    assert rounds.get(round_id)["state"] == "planted" and rounds.get(round_id)["placement_verified"] == 1

    for moment in ("same process", "after a restart"):
        with pytest.raises(store_auth.FlagNotReady) as refused:
            store_auth.submit_flag(1, SCN, flag)
        assert refused.value.flag_state == "unknown", moment
        assert store_auth.exercise_score(1, SCN)["flag_state"] == "unknown"
        assert rounds.for_lab("lab-a")["state"] == "unknown" and rounds.for_lab("lab-a")["placement_verified"] is False
        assert rounds.reveal(round_id, actor_id=9) is None
        restart_api(monkeypatch)

    transport.guest.fault = "lost"                            # a re-check that does not prove the flag: still closed
    assert planter.replant_lab("lab-a", transport=transport)["state"] == "failed"
    with pytest.raises(store_auth.FlagNotReady):
        store_auth.submit_flag(1, SCN, flag)
    transport.guest.fault = None
    assert planter.replant_lab("lab-a", transport=transport)["state"] == "planted"
    assert store_auth.submit_flag(1, SCN, flag)["correct"] is True


def test_a_result_that_did_not_change_the_row_never_opens_scoring(scenario, monkeypatch):
    """Fourth review, high 3: a late "planted" with an operation token that no longer holds the round.
    The SQL changes nothing, so nothing is opened."""
    transport = FakeTransport()
    assert plant(context(transport))["state"] == "planted"
    (flag,) = transport.guest.planted
    round_id = rounds.for_lab("lab-a")["round_id"]
    transport.guest.files.clear()
    planter.invalidate("lab-a", planter.E_RECHECK)

    stale = rounds.set_state(round_id, "planted", expect_operation="an-older-operation")
    assert stale["applied"] is False and stale["state"] == "unknown" and rounds.is_void("lab-a")
    unbound = rounds.set_state(round_id, "planted")           # "planted" without naming the operation that proved it
    assert unbound["applied"] is True and rounds.is_void("lab-a") and unbound["state"] == "unknown"
    restart_api(monkeypatch)
    with pytest.raises(store_auth.FlagNotReady):
        store_auth.submit_flag(1, SCN, flag)
    assert planter.replant_lab("lab-a", transport=transport)["state"] == "planted" and not rounds.is_void("lab-a")
    assert store_auth.submit_flag(1, SCN, flag)["correct"] is True


def test_no_void_no_start(scenario, monkeypatch):
    """The void cannot be written at all (database and marker): the lab is not touched, and a plant that
    cannot durably close scoring first does not send anything either."""
    transport = FakeTransport()
    assert plant(context(transport))["state"] == "planted"
    sessions = len(transport.sessions)
    monkeypatch.setattr(rounds, "mark_void", lambda *a: (_ for _ in ()).throw(OSError("read-only file system")))
    with pytest.raises(OSError):
        planter.invalidate("lab-a", planter.E_RECHECK)
    again = planter.replant_lab("lab-a", transport=transport)
    assert again["state"] != "planted" and again["placement_verified"] is False
    assert len(transport.sessions) == sessions                 # nothing was sent to the lab


def test_the_void_marker_is_private_and_unreadable_counts_as_void(scenario, tmp_path, monkeypatch):
    planter.invalidate("lab/../a b", planter.E_RECHECK)        # any lab id is a safe file name
    (marker,) = [path for path in (tmp_path / "flag-void").iterdir() if path.name != ".lock"]
    assert re.fullmatch(r"[0-9a-f]{64}", marker.name) and marker.stat().st_mode & 0o777 == 0o600
    assert re.fullmatch(r"[0-9a-f]{16}", marker.read_text())  # the token of the void, nothing else
    assert rounds.is_void("lab/../a b") and not rounds.is_void("lab-other")
    monkeypatch.setattr(rounds, "_void_marker", lambda lab_id: (_ for _ in ()).throw(OSError("io")))
    assert rounds.is_void("lab-other")


def test_a_write_that_a_signal_ended_or_whose_reply_contradicts_itself_is_not_planted(scenario):
    """High 6 at the planter: the read-back would match, but the write did not end cleanly."""
    class Signalled(FakeTransport):
        def _run(self, service_id, argv, timeout=60, input_data=None):
            answer = super()._run(service_id, argv, timeout, input_data)
            return {**answer, **self.patch} if input_data is not None else answer

    for index, patch in enumerate(({"signalled": True}, {"finished": False}, {"exitcode": "0"}, {"exitcode": None})):
        transport = Signalled()
        transport.patch = patch
        result = plant(context(transport, lab_id=f"lab-sig-{index}"))
        assert result["state"] == "unknown" and result["placement_verified"] is False, patch
        assert result["error_code"] == planter.E_INTERRUPTED and transport.sessions[-1]["commands"] == 1


# ----------------------------------------------------------------------------- fifth review

def test_an_earlier_successful_plant_cannot_clear_a_newer_void(scenario, monkeypatch):
    """High 1, the review's interleaving: a plant has written "planted" and is about to remove the marker;
    in that instant another call declares the lab void (its marker write succeeds, its row update fails).
    The earlier plant must leave the newer marker. The old flag does not score, also after a restart."""
    transport = FakeTransport()
    assert plant(context(transport))["state"] == "planted"
    (flag,) = transport.guest.planted
    real_clear, real_raw = rounds._clear_void, rounds.for_lab_raw
    interleaved = []

    def void_arrives_first(lab_id, token):
        if not interleaved:
            interleaved.append(token)
            transport.guest.files.clear()                     # (what the newer void is about: the flag is gone)
            monkeypatch.setattr(rounds, "for_lab_raw", lambda _: (_ for _ in ()).throw(
                sqlite3.OperationalError("database is locked")))
            planter.invalidate(lab_id, planter.E_RECHECK)     # marker written, row update failed
            monkeypatch.setattr(rounds, "for_lab_raw", real_raw)
        return real_clear(lab_id, token)

    monkeypatch.setattr(rounds, "_clear_void", void_arrives_first)
    late = planter.replant_lab("lab-a", transport=transport)  # the earlier plant, finishing after the void
    monkeypatch.setattr(rounds, "_clear_void", real_clear)
    assert interleaved and rounds.is_void("lab-a")
    assert late["state"] == "unknown" and late["placement_verified"] is False
    row = rounds.get(late["round_id"])
    assert (row["state"], row["placement_verified"]) == ("planted", 1)     # the row alone would say "planted"
    for moment in ("same process", "after a restart"):
        with pytest.raises(store_auth.FlagNotReady):
            store_auth.submit_flag(1, SCN, flag)
        assert store_auth.exercise_score(1, SCN)["flag_state"] == "unknown", moment
        restart_api(monkeypatch)
    assert planter.replant_lab("lab-a", transport=transport)["state"] == "planted" and not rounds.is_void("lab-a")
    assert store_auth.submit_flag(1, SCN, flag)["correct"] is True


def test_only_the_newest_void_token_can_be_cleared(scenario, tmp_path):
    """Compare-and-delete: whatever order calls finish in, the newest void wins."""
    older, newer = "a" * 16, "b" * 16
    rounds.mark_void("lab-x", older)
    assert rounds._clear_void("lab-x", newer) is False and rounds.is_void("lab-x")       # not this caller's void
    rounds.mark_void("lab-x", newer)                          # a later void replaces the token
    assert rounds._clear_void("lab-x", older) is False and rounds.is_void("lab-x")       # a stale success
    assert rounds._clear_void("lab-x", None) is False and rounds.is_void("lab-x")
    assert rounds._clear_void("lab-x", newer) is True and not rounds.is_void("lab-x")
    assert rounds._clear_void("lab-x", newer) is True         # nothing left: fine
    for bad in ("", "not hex!", None, "ab"):
        with pytest.raises(ValueError):
            rounds.mark_void("lab-x", bad)

    # Many threads, each declaring a void and then trying to clear with its own token: at most the one
    # whose token is the marker's at that moment succeeds; a marker is never lost to a stale clear.
    import threading
    tokens = [f"{index:016x}" for index in range(1, 25)]
    barrier = threading.Barrier(len(tokens))
    cleared = []

    def worker(token):
        barrier.wait()
        rounds.mark_void("lab-y", token)
        if rounds._clear_void("lab-y", token):
            cleared.append(token)

    threads = [threading.Thread(target=worker, args=(token,)) for token in tokens]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    if rounds.is_void("lab-y"):
        held = next(p for p in (tmp_path / "flag-void").iterdir()
                    if p.name == hashlib.sha256(b"lab-y").hexdigest()).read_text()
        assert held in tokens and held not in cleared         # the survivor is a void nobody cleared


def test_a_plant_that_two_later_voids_overtook_changes_nothing(scenario):
    class VoidedTwice(FakeTransport):
        def _run(self, service_id, argv, timeout=60, input_data=None):
            answer = super()._run(service_id, argv, timeout, input_data)
            if input_data is None:
                planter.invalidate("lab-a", planter.E_RESET)
                planter.invalidate("lab-a", planter.E_RECHECK)
            return answer

    result = plant(context(VoidedTwice()))
    assert (result["state"], result["error_code"]) == ("unknown", planter.E_RECHECK) and rounds.is_void("lab-a")


def test_the_marker_goes_when_its_round_ends_and_a_new_directory_is_synced_to_its_parent(scenario, tmp_path,
                                                                                         monkeypatch):
    import shutil
    shutil.rmtree(tmp_path / "flag-void", ignore_errors=True)
    synced = []
    real = rounds._fsync_directory
    monkeypatch.setattr(rounds, "_fsync_directory", lambda directory: (synced.append(directory), real(directory))[1])
    transport = FakeTransport()
    transport.guest.fault = "lost"
    assert plant(context(transport))["state"] == "failed"
    assert synced[0] == tmp_path and tmp_path / "flag-void" in synced     # the new directory's entry, then its content
    assert rounds.is_void("lab-a")
    rounds.end_lab("lab-a")
    assert not rounds.is_void("lab-a")
    assert [p.name for p in (tmp_path / "flag-void").iterdir()] == [".lock"]
    with pytest.raises(store_auth.FlagNotReady):              # an ended round does not score, marker or not
        store_auth.submit_flag(1, SCN, "CR{" + "0" * 32 + "}")
