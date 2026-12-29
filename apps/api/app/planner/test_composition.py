"""Composition pass: supporting infrastructure is complete, internal-only and always labelled."""
import copy
import re

import pytest
import yaml
from cr_contracts import iter_errors

from app.iac import generator
from app.iac.generator import PlanError, compose_document, inspect_plan, inventory_plan_blockers
from app.planner.dependencies import plan_dependencies
from app.planner.synthetic_data import SEED_SQL
from app.planner.topology import attach_environment_plan, build_environment_plan, compose_environment_plan


def scenario(*, actions=None, service="Apache Struts", version=None, hosts=(), services=(), role="internet-facing dispute portal"):
    fact = {"epistemic_status": "supported", "source": "llm"}
    actions = actions or [("a1", "exploited a vulnerability in Apache Struts", "h1", "T1190"),
                          ("a2", "extracted PII from databases", "h1", "T1213")]
    ir = {"schema_version": "1.0", "id": "scn_c", "name": "c", "ir_version": 1,
          "provenance": {"input_kind": "text", "input_sha256": "0"}, "relations": [], "evidence": [], "missing_items": [],
          "actions": [{"id": i, "name": n, "target_host_ref": h, "attack_technique": t, **fact} for i, n, h, t in actions],
          "hosts": [{"id": "h1", "role": role, **fact}, *({**h, **fact} for h in hosts)],
          "services": [{"id": "s1", "name": service, "host_ref": "h1", **fact}, *({**s, **fact} for s in services)]}
    for item in [*ir["actions"], *ir["hosts"], *ir["services"]]:
        ref = f"evidence-{item['id']}"
        quote = item.get("name") or item["role"]
        ir["evidence"].append({"id": ref, "quote": quote, "locator": {}, "quote_verified": True})
        item["evidence_refs"] = [ref]
    return plan_dependencies(ir)


def composed(items):
    return [item for item in items if item.get("epistemic_status") == "composed"]


def host(plan, host_id):
    return next(item for item in plan["hosts"] if item["id"] == host_id)


def capture_only(plan):
    """The plan without the platform's own capture objective, after proving that is all there is."""
    (objective,) = plan["objectives"]
    assert objective["kind"] == "capture_artifact" and plan["scoring_objective_id"] == objective["id"]
    rest = {key: value for key, value in plan.items() if key not in {"objectives", "scoring_objective_id"}}
    rest["notes"] = [note for note in rest.get("notes", []) if not note.startswith("No automatic flag")]
    return rest if rest["notes"] else {key: value for key, value in rest.items() if key != "notes"}


NGINX = [("a1", "exploited the nginx web server", "h1", "T1190")]


def test_pii_scenario_gains_a_labelled_internal_database_and_a_reachable_objective():
    ir = attach_environment_plan(scenario())
    plan = ir["environment_plan"]
    assert iter_errors("scenario-ir", ir) == []

    assert [h["id"] for h in composed(plan["hosts"])] == ["composed_pii_db"]
    database = host(plan, "composed_pii_db")
    assert database["image_hint"] == "oss-postgres" and database["networks"] == ["scenario-internal"]
    assert database["rationale"] and database["seed_data"]["synthetic"] is True
    assert database["implied_by"]["host"] == "h1" and "evidence-s1" in database["implied_by"]["evidence_refs"]
    assert "evidence-a2" in database["implied_by"]["evidence_refs"]
    assert composed(database["services"]) == database["services"]
    (connection,) = composed(plan["connections"])
    assert (connection["from_host"], connection["to_host"], connection["port"]) == ("h1", "composed_pii_db", 5432)
    assert connection["rationale"]
    # The validator credits a path to actions named in its reason; a composed path names none.
    assert not any(re.search(rf"\b{a['id']}\b", connection["reason"]) for a in ir["actions"])

    (objective,) = plan["objectives"]
    assert objective["epistemic_status"] == "composed" and objective["target_host"] == "composed_pii_db"
    assert objective["path"] == ["attacker", "h1", "composed_pii_db"] and objective["reachable"] is True
    assert "a2" in objective["related_actions"]
    assert any(b["from_host"] == "attacker" and b["to_host"] == "composed_pii_db" and b["port"] == 5432
               for b in plan["verify_blocked"])


def test_composition_is_additive_and_leaves_extracted_facts_alone():
    ir = scenario(hosts=[{"id": "h2", "role": "databases containing PII"}])
    before = copy.deepcopy(ir)
    base = build_environment_plan(ir)
    assert "composed" not in str(base)
    plan = attach_environment_plan(ir)["environment_plan"]
    assert ir == before
    for key in ("hosts", "connections", "access_rules"):
        assert plan[key][:len(base[key])] == base[key]
        assert composed(plan[key]) == plan[key][len(base[key]):]
    # The described database keeps its own "not deployed" record; the composed one stands beside it.
    assert host(plan, "h2")["deployable"] is False
    assert host(plan, "composed_pii_db")["stands_in_for"] == ["h2"]
    result = attach_environment_plan(ir)
    assert {k: v for k, v in result.items() if k != "environment_plan"} == before


def test_analysis_mode_is_the_faithful_plan_and_unknown_modes_are_refused():
    ir = scenario()
    base = build_environment_plan(ir)
    assert compose_environment_plan(ir, base, mode="analysis") == base
    assert compose_environment_plan(ir, base, mode="kali-lab") == compose_environment_plan(ir, base)
    with pytest.raises(ValueError):
        compose_environment_plan(ir, base, mode="anything")


def test_generate_writes_a_safe_multi_host_compose_with_an_internal_only_database(monkeypatch, tmp_path):
    ir = attach_environment_plan(scenario(service="nginx", actions=[
        *NGINX, ("a2", "stole customer records", "h1", "T1041")]))
    monkeypatch.setattr(generator.store, "get", lambda _: ir)
    monkeypatch.setattr(generator.config, "REPO_ROOT", tmp_path)
    result = generator.generate("scn_c")
    assert result["report"]["deployable"] and len(result["report"]["deployed_host_ids"]) >= 2
    report = next(c for c in result["report"]["components"] if c["host_id"] == "composed_pii_db")
    assert report["epistemic_status"] == "composed" and report["published"] is False
    assert report["exposure"] == "internal_only"

    document = yaml.safe_load(result["compose"])
    database = document["services"]["composed_pii_db"]
    assert database["networks"] == ["scenario-internal"] and "ports" not in database and "volumes" not in database
    assert document["networks"]["scenario-internal"]["internal"] is True
    assert "customer_records" in database["environment"]["CR_SEED_SQL"]
    # The web target is published through the gateway; the database is not one of its routes.
    assert not any("composed_pii_db" in part for part in document["services"]["cr-gateway"]["command"])
    assert "edge" not in database["networks"]
    assert generator.get_generated("scn_c")["compose"] == result["compose"]


@pytest.mark.parametrize("name", [
    "defaced the public home page",
    "exploited nginx, but no personal data was accessed",
    "exploited nginx; PII was not affected",
])
def test_no_database_without_an_affirmed_personal_data_signal(name):
    ir = scenario(service="nginx", actions=[("a1", name, "h1", "T1190")])
    # Nothing from the source is added. The exercise still gets the platform's own capture objective.
    assert capture_only(attach_environment_plan(ir)["environment_plan"]) == build_environment_plan(ir)


def test_only_verified_evidence_counts_as_a_signal():
    ir = scenario(service="nginx", actions=NGINX)
    ir["evidence"].append({"id": "e1", "quote": "Customer records were stolen.", "locator": {}, "quote_verified": False})
    assert not composed(attach_environment_plan(ir)["environment_plan"]["hosts"])
    ir["evidence"][-1]["quote_verified"] = True
    assert composed(attach_environment_plan(ir)["environment_plan"]["hosts"])


def test_nothing_is_composed_without_a_deployable_application():
    plan = attach_environment_plan(scenario(service="MOVEit Transfer", role="file transfer application", actions=[
        ("a1", "stole customer records from MOVEit Transfer", "h1", "T1041")]))["environment_plan"]
    assert not composed(plan["hosts"])
    assert any("no application target can be deployed" in note for note in plan["notes"])
    (objective,) = plan["objectives"]            # nothing deployable: no flag, and the plan says why
    assert objective["kind"] == "capture_artifact" and objective["flag_placement"] is None
    assert objective["flag_placement_note"] in plan["notes"]


def test_an_extracted_internal_database_is_reused_not_duplicated():
    ir = scenario(hosts=[{"id": "h2", "role": "internal database server"}],
                  services=[{"id": "s2", "name": "PostgreSQL", "host_ref": "h2"}])
    plan = attach_environment_plan(ir)["environment_plan"]
    assert not composed(plan["hosts"])
    assert host(plan, "h2")["seed_data"]["epistemic_status"] == "composed"
    assert "epistemic_status" not in host(plan, "h2")
    assert [(c["from_host"], c["to_host"]) for c in composed(plan["connections"])] == [("h1", "h2")]
    assert plan["objectives"][0]["path"] == ["attacker", "h1", "h2"]


def test_a_dependency_waiting_for_the_user_is_not_bypassed():
    ir = scenario(hosts=[{"id": "h2", "role": "internal database server"}],
                  services=[{"id": "s2", "name": "PostgreSQL", "host_ref": "h2"}],
                  actions=[("a1", "exploited Apache Struts", "h1", "T1190"), ("a2", "extracted PII", "h2", "T1213")])
    ir["relations"] = [{"id": "r1", "from_action": "a1", "to_action": "a2", "kind": "dependency",
                        "epistemic_status": "inferred", "source": "llm", "confirmed": False}]
    plan = attach_environment_plan(ir)["environment_plan"]
    assert not any(c["to_host"] == "h2" for c in plan["connections"])
    assert plan["objectives"][0]["reachable"] is False
    assert any("still needs confirmation" in note for note in plan["notes"])


def test_wordpress_gets_its_required_database_and_keeps_the_personal_data_there():
    ir = scenario(service="WordPress", role="public web site",
                  actions=[("a1", "exploited WordPress", "h1", "T1190"), ("a2", "stole customer data", "h1", "T1041")])
    _, before = inspect_plan(build_environment_plan(ir), "wp")
    assert "missing_backing_service" in {b["code"] for b in before["blockers"]}
    result = attach_environment_plan(ir)
    plan = result["environment_plan"]
    assert [h["id"] for h in composed(plan["hosts"])] == ["composed_app_db"]
    assert host(plan, "composed_app_db")["image_hint"] == "oss-mysql"
    assert plan["objectives"][0]["target_host"] == "composed_app_db"
    assert inventory_plan_blockers(result) == []
    database = yaml.safe_load(compose_document(plan, "wp"))["services"]["composed_app_db"]
    assert database["entrypoint"][-1].endswith("docker-entrypoint.sh mysqld")


def test_application_accounts_imply_an_identity_store_unless_the_source_names_one():
    actions = [("a1", "exploited the nginx login portal", "h1", "T1190")]
    plan = attach_environment_plan(scenario(service="nginx", actions=actions))["environment_plan"]
    assert [h["id"] for h in composed(plan["hosts"])] == ["composed_identity_db"]
    # An account store is no personal-data objective, and the flag never becomes an account in it.
    assert [(o["kind"], o["flag_placement"]["host"]) for o in plan["objectives"]] == [("capture_artifact", "h1")]
    named = scenario(service="nginx", actions=actions, hosts=[{"id": "h2", "role": "Active Directory domain controller"}])
    assert not composed(attach_environment_plan(named)["environment_plan"]["hosts"])


def test_composed_id_never_collides_with_a_source_host():
    plan = attach_environment_plan(scenario(hosts=[{"id": "composed-pii-db", "role": "mail relay"}]))["environment_plan"]
    assert [h["id"] for h in composed(plan["hosts"])] == ["composed_pii_db_2"]


def test_composed_label_does_not_bypass_inventory_checks():
    ir = attach_environment_plan(scenario())
    assert inventory_plan_blockers(ir) == []
    for change in ({"image_hint": "vuln-log4shell-solr"}, {"epistemic_status": "supported"}):
        forged = copy.deepcopy(ir)
        host(forged["environment_plan"], "composed_pii_db").update(change)
        assert inventory_plan_blockers(forged)
    forged = copy.deepcopy(ir)
    forged["hosts"].append({"id": "composed_pii_db", "role": "database"})
    assert inventory_plan_blockers(forged)


def test_exposed_or_unknown_seed_data_is_refused():
    plan = attach_environment_plan(scenario())["environment_plan"]
    exposed = copy.deepcopy(plan)
    host(exposed, "composed_pii_db")["networks"].append("external")
    unknown = copy.deepcopy(plan)
    host(unknown, "composed_pii_db")["seed_data"]["dataset"] = "DROP TABLE x"
    for bad, code in ((exposed, "composed_host_exposed"), (unknown, "unsupported_seed_data")):
        _, report = inspect_plan(bad, "bad")
        assert code in {b["code"] for b in report["blockers"]}
        with pytest.raises(PlanError):
            compose_document(bad, "bad")


def test_seed_data_is_visibly_fake():
    for sql in SEED_SQL.values():
        assert "$" not in sql  # Compose would interpolate it
        assert set(re.findall(r"\d{3}-\d{2}-\d{4}", sql)) == set(re.findall(r"000-00-\d{4}", sql))
        assert all(address.endswith("@example.invalid") for address in re.findall(r"[\w.]+@[\w.]+", sql))
        assert "Test User" in sql


# csa-2023-231213 (AA23-347A): the attackers' C2 domain carried a dummy WordPress site. The planner
# used to put WordPress on the TeamCity victim, because that is the host the step targets.
def teamcity_report():
    quotes = {
        "e-host": "SVR cyber actors exploited Internet-connected JetBrains TeamCity servers",
        "e-sql": "the SVR was observed exfiltrating files from a host running Microsoft SQL Server",
        "e-c2": "To legitimize the C2 channel, SVR used a re-registered expired domain set up with dummy WordPress website.",
    }
    fact = {"epistemic_status": "supported", "source": "llm"}
    return {
        "schema_version": "1.0", "id": "scn_tc", "name": "tc", "ir_version": 1,
        "provenance": {"input_kind": "text", "input_sha256": "0"}, "relations": [], "missing_items": [],
        "evidence": [{"id": k, "quote": q, "locator": {}, "quote_verified": True} for k, q in quotes.items()],
        "hosts": [{"id": "h1", "name": "JetBrains TeamCity server", "evidence_refs": ["e-host"], **fact,
                   "role": "Internet-connected JetBrains TeamCity servers exploited for initial access"},
                  {"id": "h2", "name": "Compromised hosts with Microsoft SQL Server", "evidence_refs": ["e-sql"], **fact,
                   "role": "Hosts running Microsoft SQL Server targeted for file exfiltration"}],
        "services": [{"id": "s1", "name": "JetBrains TeamCity", "host_ref": "h1", "cve": ["CVE-2023-42793"],
                      "evidence_refs": ["e-host"], **fact},
                     {"id": "s2", "name": "Microsoft SQL Server", "host_ref": "h2", "evidence_refs": ["e-sql"], **fact}],
        "actions": [{"id": "a1", "name": "Exploit JetBrains TeamCity", "target_host_ref": "h1", "attack_technique": "T1190",
                     "evidence_refs": ["e-host"], **fact},
                    {"id": "a18", "name": "Use GraphicalProton HTTPS variant for C2 communication", "target_host_ref": "h1",
                     "description": "The SVR introduced a variant of GraphicalProton backdoor that uses HTTPS requests to a "
                                    "re-registered expired domain with a dummy WordPress website as C2 channel, split into "
                                    "stager and encrypted binary files.",
                     "attack_tactic": "command-and-control", "evidence_refs": ["e-c2"], **fact}]}


def test_attacker_wordpress_site_is_not_attached_to_the_teamcity_victim(monkeypatch, tmp_path):
    planned = plan_dependencies(teamcity_report())
    assert not any(s.get("catalogue_component") == "oss-wordpress" for s in planned["services"])
    assert [(m["name"], m["host_ref"]) for m in planned["unattached_mentions"]] == [("WordPress", "h1")]
    assert "attacker's own infrastructure" in planned["unattached_mentions"][0]["reason"]
    assert plan_dependencies(planned)["services"] == planned["services"]
    for service in planned["services"]:
        assert service.get("evidence_refs"), service

    result = attach_environment_plan(planned)
    plan = result["environment_plan"]
    assert not composed(plan["hosts"]) and not composed(plan["connections"])
    assert host(plan, "h1")["deployable"] is False and "image_hint" not in host(plan, "h1")

    monkeypatch.setattr(generator.store, "get", lambda _: result)
    monkeypatch.setattr(generator.config, "REPO_ROOT", tmp_path)
    generated = generator.generate("scn_tc")
    assert generated["report"]["deployable"] is True
    services = yaml.safe_load(generated["compose"])["services"]
    assert "wordpress" not in generated["compose"] and "h1" not in services and "composed_app_db" not in services


@pytest.mark.parametrize("sentence,attached", [
    ("The actors exploited WordPress to gain access.", True),
    ("The actors used a dummy WordPress website as a C2 channel.", False),
    ("The C2 server was running WordPress.", False),
    ("The actors used WordPress as their command and control channel.", False),
    ("The actors read wordpress.php from disk.", False),
])
def test_prose_attaches_software_only_when_it_describes_the_victim(sentence, attached):
    ir = teamcity_report()
    ir["services"], ir["hosts"] = [], [{**ir["hosts"][0], "name": "portal", "role": "victim system"}]
    ir["evidence"][2]["quote"] = ir["actions"][1]["description"] = sentence
    found = [s for s in plan_dependencies(ir)["services"] if s.get("catalogue_component") == "oss-wordpress"]
    assert bool(found) is attached
    assert all(s["evidence_refs"] == ["e-c2"] for s in found)


def test_software_named_only_in_the_summary_needs_a_quote_and_a_free_host():
    ir = teamcity_report()
    ir["actions"][1]["description"] = "The actors exploited WordPress."
    ir["evidence"][2]["quote"] = "The actors exploited a web application."
    reason = plan_dependencies(ir)["unattached_mentions"][0]["reason"]
    assert reason == "no verified source quote names it"
    ir["evidence"][2]["quote"] = "The actors exploited WordPress."
    reason = plan_dependencies(ir)["unattached_mentions"][0]["reason"]
    assert "records JetBrains TeamCity on this host" in reason


def test_composer_refuses_an_application_that_is_only_a_guess():
    ir = scenario(service="WordPress", role="public web site", actions=[("a1", "exploited WordPress", "h1", "T1190")])
    assert composed(attach_environment_plan(ir)["environment_plan"]["hosts"])
    ir["services"][0].update({"source": "program", "epistemic_status": "inferred"})
    ir["services"][0].pop("evidence_refs")
    assert not composed(attach_environment_plan(ir)["environment_plan"]["hosts"])
