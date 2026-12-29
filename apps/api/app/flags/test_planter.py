"""plant_and_verify: fenced write + exact read-back, honest states, nothing secret in what it returns.

Fakes only. ``FakeGuest`` stands in for the containers of one lab and understands nothing but the
planter's fixed commands; ``FakeTransport`` stands in for the backend's fenced guest session.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager

import pytest

from app import store, store_auth
from app.flags import keys, planter, profiles, rounds
from app.planner.synthetic_data import FLAG_COLUMN, FLAG_ROW_KEY, SEED_SQL

SCN = "scn-flag"
FLAG_RE = re.compile(r"CR\{[0-9a-f]{32}\}")


class FakeGuest:
    """The containers of one lab. Runs only the planter's whitelisted commands; anything else is an error."""

    def __init__(self):
        self.files, self.rows, self.calls = {}, {}, []
        self.fault = None           # write_fails | read_fails | wrong_value | stderr | substring | truncated | lost

    def run(self, service, argv):
        self.calls.append((service, list(argv)))
        if argv[:2] == ["sh", "-c"] and argv[2] == planter._FILE_WRITE:
            return self._write(self.files, (service, profiles.PROFILES[profiles.FILE_PROFILE]["path"]), argv[4])
        if argv[:2] == ["sh", "-c"] and argv[2] == planter._FILE_READ:
            return self._read(self.files.get((service, profiles.PROFILES[profiles.FILE_PROFILE]["path"])), 22)
        if argv[0] == "psql" and argv[-2] == "-c":
            return self._sql(service, argv[-1])
        if argv[:2] == ["sh", "-c"] and argv[2] in planter._MYSQL_CLIENT.values():
            return self._sql(service, argv[4])
        raise AssertionError(f"not a whitelisted flag command: {argv[:3]}")

    def _sql(self, service, sql):
        write = re.fullmatch(
            rf"BEGIN; DELETE FROM (\w+) WHERE id = {FLAG_ROW_KEY}; INSERT INTO \1 \([\w, ]+{FLAG_COLUMN}\) "
            rf"VALUES \({FLAG_ROW_KEY}, [^;]*'(CR\{{[0-9a-f]{{32}}\}})'\); COMMIT;", sql)
        if write:
            return self._write(self.rows, (service, write[1]), write[2])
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
        self.reject, self.raise_on = None, None

    @contextmanager
    def fenced_guest_session(self, scenario_id, **identity):
        self.sessions.append({"scenario_id": scenario_id, **identity, "commands": 0})
        if self.reject:
            raise RuntimeError(self.reject)
        self.inside = True
        try:
            yield self._run
        finally:
            self.inside = False

    def _run(self, service_id, argv, timeout=60):
        assert self.inside, "a flag command ran outside its fence"
        self.sessions[-1]["commands"] += 1
        if self.raise_on == self.sessions[-1]["commands"]:
            raise RuntimeError("guest process exceeded timeout")
        code, out, err = self.guest.run(service_id, argv)
        return {"exitcode": code, "stdout": out, "stderr": err}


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
    store_auth.create_user("alice", "pw", "student")
    store_auth.create_user("bob", "pw", "student")

    def install(plan, approve=True, exercise=True):
        from app.planner.topology import connections_digest
        plan["approval"] = {"approved": approve, "connections_digest": connections_digest(plan),
                            "placement_digest": profiles.placement_digest(plan)}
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


def context(transport, *, lab_id="lab-a", student=1, **changes):
    fields = dict(backend="proxmox", scenario_id=SCN, lab_id=lab_id, owner_kind="student", owner_id=student,
                  deploy_mode="analysis", role="worker", transport=transport, vmid=900100,
                  host_id=f"lab-s{student}", generation_id="a" * 32)
    return planter.LabContext(**{**fields, **changes})


def everything_stored(tmp_path):
    """Every byte the platform keeps on disk, except the key file."""
    return b"\n".join(path.read_bytes() for path in sorted(tmp_path.iterdir()) if path.name != "flag-keys.json")


# ----------------------------------------------------------------------------- the happy path

def test_file_flag_is_written_and_read_back_inside_one_fence(scenario, tmp_path):
    transport = FakeTransport()
    result = planter.plant_lab(context(transport))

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
    assert planter.plant_lab(context(transport))["state"] == "planted"
    assert planter.plant_lab(context(transport))["state"] == "planted"     # planting again is idempotent
    assert list(transport.guest.rows) == [("db", "customer_records")]
    write = transport.guest.calls[0][1]
    assert (database in write) if image == "oss-postgres" else (" app " in write[2])


@pytest.mark.parametrize("dataset", list(SEED_SQL))
def test_planted_row_fits_the_real_seed_schema_and_keeps_the_synthetic_rows(dataset):
    """The planter's SQL against the real seed SQL (SQLite stands in for the engines' shared SQL subset)."""
    from app.planner.synthetic_data import SEED_TABLES
    table, flag = SEED_TABLES[dataset], "CR{" + "ab" * 16 + "}"
    write, read = planter._sql(table, flag)
    db = sqlite3.connect(":memory:")
    db.executescript(SEED_SQL[dataset])
    for _ in range(2):                                        # a retry leaves exactly one row
        db.executescript(write)
    assert db.execute(read).fetchall() == [(flag,)]
    assert db.execute(f"SELECT COUNT(*), COUNT({FLAG_COLUMN}) FROM {table}").fetchone() == (26, 1)
    width = int(re.search(rf"{FLAG_COLUMN} VARCHAR\((\d+)\)", SEED_SQL[dataset])[1])
    assert len(flag) <= width and flag not in SEED_SQL[dataset]
    if table == "app_accounts":                               # never an account someone could log in with
        assert db.execute("SELECT account_role FROM app_accounts WHERE id=?", (FLAG_ROW_KEY,)).fetchone() == ("none",)


def test_commands_are_fixed_text_and_refuse_anything_but_a_platform_flag(scenario):
    placement = profiles.scoring_objective(store.get(SCN)["environment_plan"])["flag_placement"]
    write, read = planter.guest_commands(placement, "CR{" + "1" * 32 + "}")
    assert write[:3] == ["sh", "-c", planter._FILE_WRITE] and write[-1] == "CR{" + "1" * 32 + "}"
    assert "CR{" not in planter._FILE_WRITE and read == ["sh", "-c", planter._FILE_READ, "cr-flag"]
    for script in (planter._FILE_WRITE, planter._FILE_READ):
        assert "-L" in script and profiles.FLAG_DIRECTORY in script        # symlink refused, fixed directory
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
    result = planter.plant_lab(context(transport))
    assert (result["state"], result["placement_verified"], result["error_code"]) == ("failed", False, code)
    assert not FLAG_RE.search(json.dumps(result))
    with pytest.raises(store_auth.FlagNotReady):              # and the lab cannot be scored
        store_auth.submit_flag(1, SCN, "CR{" + "0" * 32 + "}")


@pytest.mark.parametrize("command, code", [(1, planter.E_TIMEOUT), (2, planter.E_TIMEOUT)])
def test_a_timeout_after_the_write_started_is_unknown(scenario, command, code):
    transport = FakeTransport()
    transport.raise_on = command
    result = planter.plant_lab(context(transport))
    assert (result["state"], result["placement_verified"], result["error_code"]) == ("unknown", False, code)
    assert "timeout" not in json.dumps(result).replace(code, "")           # no raw error text
    # The same lab can be planted again (reset, re-entry): same round, verified this time.
    transport.raise_on = None
    again = planter.plant_lab(context(transport))
    assert again["state"] == "planted" and again["round_id"] == result["round_id"]


def test_a_rejected_lab_context_writes_nothing(scenario):
    transport = FakeTransport()
    transport.reject = "fenced guest session requires its matching active reservation generation"
    result = planter.plant_lab(context(transport))
    assert (result["state"], result["error_code"]) == ("failed", planter.E_CONTEXT)
    assert transport.guest.calls == [] and "reservation" not in json.dumps(result)

    for broken in ({"vmid": None}, {"generation_id": None}, {"host_id": None}, {"role": "attacker"},
                   {"role": "target"},                                     # a Target only exists in a kali-lab
                   {"deploy_mode": "kali-lab"},                            # a kali-lab plants in the Target only
                   {"deploy_mode": "kali-lab", "role": "target"},          # ... and needs the lab nonce
                   {"backend": "libvirt"}):
        result = planter.plant_lab(context(FakeTransport(transport.guest), lab_id=f"lab-{len(broken)}{list(broken)}",
                                           **broken))
        assert (result["state"], result["error_code"]) == ("failed", planter.E_CONTEXT), broken
    assert transport.guest.calls == []


def test_kali_lab_context_addresses_the_target_vm_with_its_nonce(scenario):
    transport = FakeTransport()
    result = planter.plant_lab(context(transport, deploy_mode="kali-lab", role="target", vmid=900101,
                                       host_id="lab-s1-target", lab_host_id="lab-s1", lab_nonce="n" * 32))
    assert result["state"] == "planted"
    (session,) = transport.sessions
    assert (session["vmid"], session["host_id"], session["lab_host_id"], session["lab_nonce"]) == (
        900101, "lab-s1-target", "lab-s1", "n" * 32)
    assert "n" * 32 not in json.dumps(result) and "n" * 32 not in repr(context(transport, lab_nonce="n" * 32))
    assert rounds.for_lab("lab-a")["reset_supported"] is False             # kali-lab reset is not supported


def test_state_is_planting_while_the_write_runs_and_an_interrupted_write_is_unknown(scenario, monkeypatch):
    seen = []

    class Watching(FakeTransport):
        def _run(self, service_id, argv, timeout=60):
            seen.append(rounds.for_lab("lab-a")["state"])
            return super()._run(service_id, argv, timeout)

    assert planter.plant_lab(context(Watching()))["state"] == "planted"
    assert seen == ["planting", "planting"]

    # The API process died between write and read-back: another process sees "unknown", never "planted".
    planter.plant_lab(context(FakeTransport()))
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
    result = planter.plant_lab(context(FakeTransport()))
    assert (result["state"], result["placement_verified"], result["error_code"]) == (
        "unknown", False, planter.E_RECORD)
    assert rounds.for_lab("lab-a")["state"] == "planting"                 # not planted in the table either


def test_restart_of_the_lab_voids_the_old_verification_until_read_back_again(scenario):
    transport = FakeTransport()
    first = planter.plant_lab(context(transport))
    transport.guest.files.clear()                             # the container was recreated: tmpfs is empty
    transport.guest.fault = "lost"
    second = planter.plant_lab(context(transport))            # the same lab is prepared again
    assert second["round_id"] == first["round_id"]
    assert (second["state"], second["placement_verified"]) == ("failed", False)


# ----------------------------------------------------------------------------- what is (not) planted

def test_nothing_is_planted_without_approval_or_for_an_instructor_chosen_flag(scenario):
    plan = store.get(SCN)["environment_plan"]
    transport = FakeTransport()

    scenario(plan, approve=False)
    result = planter.plant_lab(context(transport))
    assert (result["state"], result["error_code"]) == ("unsupported", planter.E_NOT_APPROVED)

    scenario(plan)                                            # approved, then the placement is edited
    edited = store.get(SCN)
    profiles.scoring_objective(edited["environment_plan"])["flag_placement"]["host"] = "attacker"
    store.update(SCN, edited, note="edit")
    result = planter.plant_lab(context(transport, lab_id="lab-b"))
    assert (result["state"], result["error_code"]) == ("unsupported", planter.E_NOT_APPROVED)

    scenario(plan)
    store_auth.upsert_exercise(SCN, flag="FLAG{typed}")       # the instructor's own flag: no planting at all
    assert planter.plant_lab(context(transport, lab_id="lab-c")) is None
    assert transport.guest.calls == []


def test_a_placement_outside_the_whitelist_is_refused_before_any_write(scenario):
    plan = store.get(SCN)["environment_plan"]
    approved = planter.approved_placement(SCN)
    for change in ({"path": "/etc/cron.d/flag"}, {"profile": "host-root-v9"}, {"host": "nowhere"},
                   {"kind": "db_row"}, {"mode": "4755"}):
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
    assert planter.plant_lab(context(transport))["state"] == "planted"
    (tmp_path / "flag-keys.json").unlink()

    result = planter.plant_lab(context(transport))            # the same round: its key is gone
    assert (result["state"], result["error_code"]) == ("failed", planter.E_KEY)
    result = planter.plant_lab(context(transport, lab_id="lab-new"))
    assert (result["state"], result["error_code"]) == ("failed", planter.E_KEY)
    assert not (tmp_path / "flag-keys.json").exists()         # not silently regenerated
    with pytest.raises(store_auth.FlagNotReady):
        store_auth.submit_flag(1, SCN, transport.guest.planted[0])


def test_local_docker_runs_through_the_guarded_exec_and_keeps_d6(scenario, monkeypatch):
    from app.deploy.backends import local_docker
    guest = FakeGuest()

    def exec_in_service(scenario_id, service_id, command, timeout=10):
        code, out, err = guest.run(service_id, command)
        return {"returncode": code, "stdout": out, "stderr": err}

    monkeypatch.setattr(local_docker, "exec_in_service", exec_in_service)
    local = context(None, backend="local-docker", owner_kind="instructor", owner_id=None, vmid=None, host_id=None,
                    generation_id=None, lab_id="local-1")
    assert planter.plant_lab(local)["state"] == "planted"

    # D6 stays: the guarded exec refuses a deliberately vulnerable image, and that is a failed plant.
    monkeypatch.setattr(local_docker, "exec_in_service", lambda *a, **k: {
        "returncode": 2, "stdout": "", "stderr": "local Docker checks are disabled for deliberately vulnerable images"})
    refused = planter.plant_lab(context(None, backend="local-docker", owner_kind="instructor", owner_id=None,
                                        vmid=None, host_id=None, generation_id=None, lab_id="local-2"))
    assert (refused["state"], refused["error_code"]) == ("failed", planter.E_WRITE)


def test_key_file_is_private_and_a_tampered_one_is_refused(scenario, tmp_path):
    planter.plant_lab(context(FakeTransport()))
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
