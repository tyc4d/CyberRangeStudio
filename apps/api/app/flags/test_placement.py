"""Where the flag goes: a planner decision made before approval, from a fixed whitelist, bound by a digest."""
from __future__ import annotations

import copy
import json

import pytest
from cr_contracts import iter_errors

from app.flags import profiles
from app.iac.generator import compose_document
from app.planner.approval import topology_approval_state
from app.planner.synthetic_data import FLAG_COLUMN, FLAG_ROW_KEY
from app.planner.test_composition import NGINX, scenario
from app.planner.topology import attach_environment_plan, connections_digest


def planned(ir, mode="training"):
    return attach_environment_plan(ir, mode=mode)["environment_plan"]


def scoring(plan):
    return profiles.scoring_objective(plan)


def approve(ir):
    plan = ir["environment_plan"]
    plan["approval"] = {"approved": True, "approved_ir_version": ir["ir_version"],
                        "connections_digest": connections_digest(plan),
                        **({"placement_digest": profiles.placement_digest(plan)}
                           if profiles.placement_digest(plan) else {})}
    return ir


# ----------------------------------------------------------------------------- planner / honesty

def test_analysis_mode_gets_no_objective_and_no_placement():
    plan = planned(scenario(), mode="analysis")
    assert "objectives" not in plan and "scoring_objective_id" not in plan
    assert profiles.placement_digest(plan) is None and "flag" not in json.dumps(plan)


def test_personal_data_objective_gets_one_row_in_its_synthetic_table():
    ir = attach_environment_plan(scenario())
    plan = ir["environment_plan"]
    assert iter_errors("scenario-ir", ir) == []
    (objective,) = plan["objectives"]
    assert plan["scoring_objective_id"] == objective["id"] == "composed-exfil-pii"
    placement = objective["flag_placement"]
    assert placement == {
        "kind": "db_row", "profile": "postgres-synthetic-row-v1", "host": "composed_pii_db", "database": "postgres",
        "table": "customer_records", "column": FLAG_COLUMN, "row_key": FLAG_ROW_KEY,
        "basis": "source_sensitive_data", "epistemic_status": "composed",
        "evidence_refs": placement["evidence_refs"], "rationale": placement["rationale"]}
    assert "evidence-a2" in placement["evidence_refs"] and "not source data" in placement["rationale"]
    assert objective["student_brief"] == "exfiltration"


@pytest.mark.parametrize("name, image, profile", [("PostgreSQL", "oss-postgres", "postgres-synthetic-row-v1"),
                                                  ("MySQL", "oss-mysql", "mysql-synthetic-row-v1"),
                                                  ("MariaDB", "oss-mariadb", "mariadb-synthetic-row-v1")])
def test_a_reused_source_database_is_planted_through_its_own_engine_profile(name, image, profile):
    ir = scenario(hosts=[{"id": "h2", "role": "internal database server"}],
                  services=[{"id": "s2", "name": name, "host_ref": "h2"}])
    plan = planned(ir)
    placement = scoring(plan)["flag_placement"]
    assert next(h for h in plan["hosts"] if h["id"] == "h2")["image_hint"] == image
    assert (placement["host"], placement["profile"], placement["table"]) == ("h2", profile, "customer_records")


def test_no_sensitive_data_evidence_gets_a_separate_platform_artifact_objective():
    plan = planned(scenario(service="nginx", actions=NGINX))
    (objective,) = plan["objectives"]
    assert (objective["id"], objective["kind"]) == (profiles.CAPTURE_OBJECTIVE_ID, "capture_artifact")
    placement = objective["flag_placement"]
    assert (placement["kind"], placement["profile"], placement["host"], placement["path"], placement["mode"]) == (
        "file", profiles.FILE_PROFILE, "h1", "/tmp/.cr-exercise/flag.txt", "0444")
    assert placement["basis"] == "exercise_artifact" and placement["evidence_refs"] == []
    # Never described as the report's sensitive data, and nothing is seeded or exposed for it.
    text = json.dumps(objective).casefold()
    assert "platform" in text and "personal" not in text and "pii" not in text
    assert not any(host.get("seed_data") for host in plan["hosts"])


def test_login_wording_alone_never_makes_the_account_store_the_flag_place():
    plan = planned(scenario(service="nginx", actions=[("a1", "exploited the nginx login portal", "h1", "T1190")]))
    assert "composed_identity_db" in [host["id"] for host in plan["hosts"]]
    assert [(o["kind"], o["flag_placement"]["host"]) for o in plan["objectives"]] == [("capture_artifact", "h1")]


def test_login_and_personal_data_score_the_personal_data_objective_only():
    plan = planned(scenario(service="nginx", actions=[("a1", "exploited the nginx login portal", "h1", "T1190"),
                                                      ("a2", "extracted PII from databases", "h1", "T1213")]))
    assert plan["scoring_objective_id"] == "composed-exfil-pii" and len(plan["objectives"]) == 1
    assert scoring(plan)["flag_placement"]["table"] == "customer_records"


def test_no_supported_host_gives_a_null_placement_with_the_reason():
    plan = planned(scenario(service="MOVEit Transfer", role="file transfer application",
                            actions=[("a1", "stole customer records from MOVEit Transfer", "h1", "T1041")]))
    objective = scoring(plan)
    assert objective["flag_placement"] is None and objective["flag_placement_note"] in plan["notes"]
    assert iter_errors("environment-plan", plan) == []


def test_vm_and_undeployed_hosts_are_never_a_flag_place():
    windows = {"id": "dc", "role": "server", "networks": ["scenario-internal"], "runtime": "vm",
               "image_hint": "windows-server-eval-vm", "component_mode": "vm"}
    off = {"id": "web", "role": "web", "networks": ["scenario-internal"], "image_hint": "oss-nginx",
           "component_mode": "real", "deployable": False}
    stand_in = {"id": "api", "role": "api", "networks": ["scenario-internal"], "image_hint": "demo-api",
                "component_mode": "substitute"}
    attacker = {"id": "kali", "role": "attacker", "networks": ["external"], "image_hint": "oss-nginx",
                "component_mode": "real"}
    for host, reason in ((windows, "virtual-machine"), (off, "not deployed"), (stand_in, "stand-in")):
        assert profiles.file_placement(host) is None and profiles.db_row_placement(host) is None
        assert reason in profiles.unsupported_reason(host)
    assert profiles.file_placement(attacker) is None
    plan = {"hosts": [attacker, windows, off, stand_in], "networks": [{"id": "external"}],
            "connections": [{"from_host": "kali", "to_host": host["id"], "port": 80} for host in (windows, off, stand_in)]}
    profiles.add_flag_objective(plan)
    objective = scoring(plan)
    assert objective["flag_placement"] is None and "Windows" in objective["flag_placement_note"]


def test_a_host_the_attacker_cannot_reach_is_not_chosen_and_the_deepest_reachable_one_is():
    def web(host_id):
        return {"id": host_id, "role": "web", "networks": ["scenario-internal"], "image_hint": "oss-nginx",
                "component_mode": "real", "runtime": "container"}
    attacker = {"id": "kali", "role": "attacker", "networks": ["external"]}
    plan = {"hosts": [attacker, web("front"), web("inner"), web("island")], "networks": [{"id": "external"}],
            "connections": [{"from_host": "kali", "to_host": "front", "port": 80},
                            {"from_host": "front", "to_host": "inner", "port": 80}]}
    profiles.add_flag_objective(plan)
    assert scoring(plan)["flag_placement"]["host"] == "inner" and scoring(plan)["reachable"] is True

    plan = {"hosts": [attacker, web("island")], "networks": [{"id": "external"}], "connections": []}
    profiles.add_flag_objective(plan)                         # no confirmed path: nothing is opened for the flag
    assert scoring(plan)["flag_placement"] is None and plan["connections"] == []


def test_the_flag_changes_nothing_but_one_nullable_column_in_the_generated_compose():
    ir = attach_environment_plan(scenario())
    document = compose_document(ir["environment_plan"], "scn_c")
    assert "CR{" not in document and "flag.txt" not in document and "cr-exercise" not in document
    assert f"{FLAG_COLUMN} VARCHAR(64)" in document           # the schema, decided before approval; no value
    without = copy.deepcopy(ir["environment_plan"])
    for objective in without["objectives"]:
        objective.pop("flag_placement")
    without.pop("scoring_objective_id")
    assert compose_document(without, "scn_c") == document     # no mount, port, privilege or read_only change


# ----------------------------------------------------------------------------- schema

def test_schema_rejects_placements_outside_the_whitelist():
    plan = planned(scenario())
    assert iter_errors("environment-plan", plan) == []
    good = scoring(plan)["flag_placement"]
    for change in ({"kind": "registry_key"}, {"profile": "anything-v1"}, {"table": "users"}, {"column": "ssn"},
                   {"row_key": 1}, {"database": "mysql"}, {"path": "/etc/passwd"}, {"flag": "CR{x}"},
                   {"epistemic_status": "supported"}, {"host": 7}, {"basis": "exercise_artifact"}):
        forged = copy.deepcopy(plan)
        scoring(forged)["flag_placement"] = {**good, **change}
        assert iter_errors("environment-plan", forged), change
    for missing in ("host", "profile", "rationale", "evidence_refs", "basis", "column"):
        forged = copy.deepcopy(plan)
        scoring(forged)["flag_placement"].pop(missing)
        assert iter_errors("environment-plan", forged), missing
    forged = copy.deepcopy(plan)
    scoring(forged)["flag_placement"] = None                  # null needs its reason
    assert iter_errors("environment-plan", forged)
    scoring(forged)["flag_placement_note"] = "No flag can be planted."
    assert iter_errors("environment-plan", forged) == []
    forged["objectives"][0]["kind"] = "root_flag"             # staged user/root flags are not part of the contract
    assert iter_errors("environment-plan", forged)


def test_file_placement_schema_pins_the_path():
    plan = planned(scenario(service="nginx", actions=NGINX))
    good = scoring(plan)["flag_placement"]
    for change in ({"path": "/tmp/.cr-exercise/../../etc/shadow"}, {"path": "/root/flag.txt"}, {"mode": "0777"},
                   {"table": "customer_records"}):
        forged = copy.deepcopy(plan)
        scoring(forged)["flag_placement"] = {**good, **change}
        assert iter_errors("environment-plan", forged), change


# ----------------------------------------------------------------------------- approval

def test_placement_is_part_of_the_approval():
    ir = approve(attach_environment_plan(scenario()))
    assert topology_approval_state(ir)["deployable"] is True

    for change in ({"host": "h1"}, {"profile": "mysql-synthetic-row-v1"}, {"table": "app_accounts"}):
        edited = copy.deepcopy(ir)
        scoring(edited["environment_plan"])["flag_placement"].update(change)
        state = topology_approval_state(edited)
        assert (state["deployable"], state["stale"], state["code"]) == (False, True, "placement_changed"), change

    removed = copy.deepcopy(ir)
    scoring(removed["environment_plan"])["flag_placement"] = None
    assert topology_approval_state(removed)["code"] == "placement_changed"
    moved = copy.deepcopy(ir)
    moved["environment_plan"]["scoring_objective_id"] = "another"
    assert topology_approval_state(moved)["code"] == "placement_changed"


def test_an_old_plan_stays_approved_but_gaining_a_placement_needs_a_new_approval():
    legacy = approve(attach_environment_plan(scenario(), mode="analysis"))
    assert "placement_digest" not in legacy["environment_plan"]["approval"]
    assert topology_approval_state(legacy)["deployable"] is True

    upgraded = copy.deepcopy(legacy)                          # the placement is added in place, after approval
    profiles.add_flag_objective(upgraded["environment_plan"])
    state = topology_approval_state(upgraded)
    assert (state["deployable"], state["code"]) == (False, "placement_changed")


def test_runtime_state_is_not_in_the_digest_or_the_plan():
    ir = approve(attach_environment_plan(scenario()))
    before = (json.dumps(ir, sort_keys=True), profiles.placement_digest(ir["environment_plan"]))
    assert not any(word in before[0] for word in ("planted", "flag_state", "round_id", "CR{"))
    ir["environment_plan"]["notes"].append("an unrelated note")
    assert profiles.placement_digest(ir["environment_plan"]) == before[1]


# ----------------------------------------------------------------------------- what a student may see

def test_hidden_view_keeps_the_kind_and_drops_every_location():
    ir = attach_environment_plan(scenario())
    hidden = profiles.hide_placement({"scenario": ir, "versions": [ir["environment_plan"]]})
    text = json.dumps(hidden["scenario"]["environment_plan"]["objectives"])
    assert "composed_pii_db" not in text and "customer_records" not in text and FLAG_COLUMN not in text
    (objective,) = hidden["versions"][0]["objectives"]
    assert objective["kind"] == "exfiltration" and objective["student_brief"] == "exfiltration"
    assert set(objective) <= {"id", "kind", "student_brief", "reachable", "related_actions", "epistemic_status"}
    assert ir["environment_plan"]["objectives"][0]["flag_placement"]          # the original is untouched

    nulled = planned(scenario(service="MOVEit Transfer", role="file transfer application",
                              actions=[("a1", "stole customer records from MOVEit Transfer", "h1", "T1041")]))
    assert not any("flag" in note.casefold() for note in profiles.hide_placement(nulled).get("notes", []))
