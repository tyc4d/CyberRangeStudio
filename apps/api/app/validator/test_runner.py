"""Offline checks for level aggregation, action fidelity, and segmentation evidence."""
from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import config
from app.validator import runner


IR = {
    "schema_version": "1.0",
    "id": "runner-test",
    "name": "validator unit test",
    "provenance": {"input_kind": "text", "input_sha256": "0" * 64},
    "actions": [
        {"id": "a1", "name": "Reach the web service", "target_host_ref": "web"},
        {"id": "a2", "name": "Access the database", "target_host_ref": "db"},
    ],
    "relations": [],
    "environment_plan": {
        "hosts": [
            {"id": "attacker", "role": "attacker", "image_hint": "demo-client", "component_mode": "substitute",
             "networks": ["external"]},
            {"id": "web", "role": "web", "image_hint": "demo-api", "component_mode": "substitute",
             "services": [{"name": "http", "port": 8080, "protocol": "tcp"}],
             "networks": ["external", "internal"]},
            {"id": "db", "role": "database", "image_hint": "oss-postgres", "component_mode": "real",
             "services": [{"name": "postgres", "port": 5432, "protocol": "tcp"}],
             "networks": ["internal"]},
        ],
        "networks": [
            {"id": "external", "internal": True},
            {"id": "internal", "internal": True},
        ],
        "connections": [
            {"from_host": "attacker", "to_host": "web", "port": 8080, "protocol": "tcp",
             "reason": "Scenario action(s) a1 require access to web."},
        ],
        "verify_blocked": [
            {"from_host": "attacker", "to_host": "db", "port": 5432, "protocol": "tcp",
             "reason": "attacker must not connect directly to the database"},
        ],
    },
}


def _compose_ps_result():
    return {
        "returncode": 0,
        "stdout": (
            '[{"Service":"attacker","Name":"cr-demo-runner-test-attacker","State":"running"},'
            '{"Service":"web","Name":"cr-demo-runner-test-web","State":"running"},'
            '{"Service":"db","Name":"cr-demo-runner-test-db","State":"running"}]'
        ),
        "stderr": "",
    }


class ValidationRunnerTests(unittest.TestCase):
    def _run_report(self, blocked_marker: str = "BLOCKED:OSError:[Errno 101] Network is unreachable",
                    target_ip: str | None = "172.20.0.5"):
        temporary = tempfile.TemporaryDirectory(prefix="cr-validator-unit-")
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        probe_results = [
            {"returncode": 0, "stdout": "CONNECTED", "stderr": ""},
            {"returncode": 0, "stdout": "HTTP_STATUS:200\nBODY:cr-demo-demo-ok", "stderr": ""},
            {"returncode": 0, "stdout": blocked_marker, "stderr": ""},
        ]

        def exec_result(_scenario_id, service_id, command, timeout=10):
            if service_id == "db":
                return {"returncode": 0, "stdout": "postgres (PostgreSQL) 16.16", "stderr": ""}
            return {"returncode": 0, "stdout": "python-runtime-ok", "stderr": ""}

        with patch.object(config, "DATA_DIR", data_dir), \
                patch.object(runner.store, "get", return_value=IR), \
                patch.object(runner, "get_generated", return_value={"compose": "stub"}), \
                patch.object(runner.manager, "compose_ps_result", return_value=_compose_ps_result()), \
                patch.object(runner.manager, "probe_in_service", side_effect=probe_results), \
                patch.object(runner.manager, "container_ipv4_addresses",
                             return_value=([{"network": "internal", "ip": target_ip}] if target_ip else [])), \
                patch.object(runner.manager, "exec_in_service", side_effect=exec_result):
            return runner.run("runner-test")

    def test_full_chain_cannot_pass_when_attack_actions_are_only_partially_observed(self):
        report = self._run_report()
        self.assertEqual(report["levels"]["env_build"], "PASS")
        self.assertEqual(report["levels"]["full_chain"], "PARTIAL")
        self.assertEqual(report["fidelity"]["partial"], ["a1"])
        self.assertEqual(report["fidelity"]["not_tested"], ["a2"])
        action_checks = {check["action_ref"]: check for check in report["checks"] if check.get("action_ref")
                         and check["id"].startswith("action-")}
        self.assertEqual(action_checks["a1"]["status"], "PARTIAL")
        self.assertEqual(action_checks["a2"]["status"], "NOT_TESTED")
        self.assertIn("not reproduced", action_checks["a1"]["observed"])
        self.assertTrue(all("action_ref" in check for check in action_checks.values()))
        self.assertIn("every Scenario IR action", report["level_criteria"]["full_chain"])

    def test_every_check_records_the_host_it_ran_against_and_what_that_host_deployed(self):
        report = self._run_report()
        by_id = {check["id"]: check for check in report["checks"]}
        # Every check names its target host; a path check also names the probing host and the port.
        self.assertTrue(all(check.get("host_ref") for check in report["checks"]), by_id.keys())
        self.assertEqual(by_id["service-up-db"]["host_ref"], "db")
        connectivity = by_id["connectivity-1"]
        self.assertEqual((connectivity["source_host_ref"], connectivity["host_ref"], connectivity["port"]),
                         ("attacker", "web", 8080))
        segmentation = by_id["segmentation-1"]
        self.assertEqual((segmentation["source_host_ref"], segmentation["host_ref"], segmentation["port"]),
                         ("attacker", "db", 5432))
        self.assertEqual(by_id["action-a1"]["host_ref"], "web")
        # A result on a substitute stays marked as a substitute; the real image is the original.
        self.assertEqual(by_id["action-a1"]["target"]["kind"], "substitute")
        self.assertEqual(by_id["connectivity-1"]["target"]["kind"], "substitute")
        self.assertEqual(by_id["service-up-db"]["target"]["kind"], "original")
        self.assertEqual(by_id["service-up-db"]["target"]["deployed"], "oss-postgres")

    def _fake_probe_report(self, actions, relations=(), reason="a1", chain_passes=False, web=None, probe=None):
        """Module 8 with one FAKE attack probe that always passes. It checks the roll-up only;
        nothing is attacked and a PASS here is not a real test result."""
        temporary = tempfile.TemporaryDirectory(prefix="cr-validator-unit-")
        self.addCleanup(temporary.cleanup)
        ir = copy.deepcopy(IR)
        plan = ir["environment_plan"]
        plan.pop("verify_blocked")
        plan["hosts"][1].update(web or {"image_hint": "vuln-struts2-s2-045", "component_mode": "real"})
        plan["connections"] = [
            {"from_host": "attacker", "to_host": "web", "port": 8080, "protocol": "tcp", "reason": reason},
            {"from_host": "web", "to_host": "db", "port": 5432, "protocol": "tcp", "reason": "data"},
        ]
        ir.update(actions=actions, relations=list(relations),
                  evidence=[{"id": "q1", "quote": "QA-A", "locator": {"kind": "paragraph", "ref": "1"}}])
        with patch.object(config, "DATA_DIR", Path(temporary.name)), \
                patch.object(runner.store, "get", return_value=ir), \
                patch.object(runner, "get_generated", return_value={}), \
                patch.object(runner.manager, "compose_ps_result", return_value=_compose_ps_result()), \
                patch.object(runner.manager, "vulnerable_hosts", return_value=[]), \
                patch.object(runner.manager, "probe_in_service",
                             return_value={"returncode": 0, "stdout": "CONNECTED", "stderr": ""}), \
                patch.object(runner.manager, "exec_in_service", return_value={
                    "returncode": 0, "stdout": "python-runtime-ok accepting connections 16.16", "stderr": ""}), \
                patch.object(runner, "_attack_isolation_ok", return_value=(True, "QA fake")), \
                patch.object(runner, "_ATTACK_PROBES",
                             {"vuln-struts2-s2-045": probe or (lambda *a: ("PASS", "QA", "fake observation", True))}), \
                patch.object(runner, "_ATTACK_PROBE_TECHNIQUE", {"vuln-struts2-s2-045": "T1190"}), \
                patch.object(runner, "_module9_chain_passes", return_value=(chain_passes, "j" * 32)) as module9:
            report = runner.run("runner-test")
        return report, {check["id"]: check for check in report["checks"]}, module9

    def test_no_stage_reads_done_while_the_attack_probe_is_still_running(self):
        """Round 3 second review P1: the stage that holds the attack probe is 'running' until the probe returned."""
        from app import progress

        seen = {}

        def probe(*args):
            seen.update(progress.read("validation:probe-test"))     # read while the probe has not returned
            return "PASS", "QA", "fake observation", True

        one = [{"id": "a1", "name": "QA-one", "target_host_ref": "web", "attack_technique": "T1190"}]
        with patch.object(progress, "_records", type(progress._records)()):
            with progress.track("validation:probe-test", ["precondition", "environment", "probes", "rollup"]):
                progress.stage("precondition")
                report, checks, _ = self._fake_probe_report(one, probe=probe)
            after = progress.read("validation:probe-test")
        self.assertEqual([(s["id"], s["state"]) for s in seen["stages"]],
                         [("precondition", "done"), ("environment", "done"), ("probes", "running"), ("rollup", "not_reached")])
        self.assertNotIn("behavior", [s["id"] for s in after["stages"]])     # no stage claims behavior apart from its probes
        self.assertEqual({s["state"] for s in after["stages"]}, {"done"})
        self.assertEqual((checks["attack-1"]["status"], report["levels"]["behavior_repro"]), ("PASS", "PASS"))

    def test_one_probe_never_makes_the_whole_chain_pass(self):
        """Review 07: module 8 alone cannot say the chain passed; module 9's rules decide."""
        one = [{"id": "a1", "name": "QA-one", "target_host_ref": "web", "attack_technique": "T1190"}]
        report, checks, module9 = self._fake_probe_report(one)
        # The single check is reported as that check, and the step it reproduces.
        self.assertEqual((checks["attack-1"]["status"], checks["action-a1"]["status"]), ("PASS", "PASS"))
        self.assertEqual(report["fidelity"]["reproduced"], ["a1"])
        # The whole chain is not passed: no predecessor, hand-over or run evidence rule said so.
        self.assertEqual((report["levels"]["full_chain"], report["full_chain_capped"]), ("PARTIAL", True))
        module9.assert_called_once()
        # Only when the existing chain validation passes may the level be PASS.
        allowed, _, _ = self._fake_probe_report(one, chain_passes=True)
        self.assertEqual((allowed["levels"]["full_chain"], allowed["full_chain_capped"]), ("PASS", False))

    def test_the_real_chain_rules_refuse_a_chain_without_runs(self):
        ir = {"id": "runner-test", "actions": [{"id": "a1"}], "relations": []}
        with patch("app.poc.store.get_runs", return_value=[]), \
                patch("app.poc.chain.validation.latest_execute_job", return_value=None):
            self.assertEqual(runner._module9_chain_passes("runner-test", ir), (False, None))
        with patch("app.poc.store.get_runs", side_effect=OSError("unreadable")), \
                patch("app.poc.chain.validation.latest_execute_job", return_value=None):
            self.assertEqual(runner._module9_chain_passes("runner-test", ir), (False, None))

    def test_one_probe_does_not_reproduce_two_steps(self):
        """Review 07/08: two steps match one probe; it cannot tell them apart."""
        two = [{"id": "a1", "name": "QA-one", "target_host_ref": "web", "attack_technique": "T1190"},
               {"id": "a2", "name": "QA-two", "target_host_ref": "web", "attack_technique": "T1190"}]
        report, checks, _ = self._fake_probe_report(
            two, [{"id": "r1", "kind": "dependency", "from_action": "a1", "to_action": "a2"}], reason="a1 a2")
        self.assertEqual(report["fidelity"]["reproduced"], [])
        self.assertEqual((checks["action-a1"]["status"], checks["action-a2"]["status"]),
                         ("NOT_TESTED", "NOT_TESTED"))
        # The shared check names both steps and picks neither.
        self.assertEqual(checks["attack-1"]["action_refs"], ["a1", "a2"])
        self.assertNotIn("action_ref", checks["attack-1"])
        self.assertNotIn("action_ref", checks["connectivity-1"])
        self.assertNotEqual(report["levels"]["full_chain"], "PASS")

    def test_a_probe_points_at_the_step_it_matches_not_the_first_listed(self):
        """Review 08."""
        mixed = [{"id": "a1", "name": "scan", "target_host_ref": "web", "attack_technique": "T1046",
                  "evidence_refs": ["q1"]},
                 {"id": "a2", "name": "exploit", "target_host_ref": "web", "attack_technique": "T1190"}]
        report, checks, _ = self._fake_probe_report(mixed, reason="a1 a2")
        self.assertEqual(checks["attack-1"]["action_ref"], "a2")
        self.assertEqual((checks["action-a1"]["status"], checks["action-a2"]["status"]), ("NOT_TESTED", "PASS"))
        # The probe names the one step it matches and nothing else (review D): never both fields.
        self.assertNotIn("action_refs", checks["attack-1"])
        self.assertEqual(checks["connectivity-1"]["action_refs"], ["a1", "a2"])
        self.assertNotIn("action_ref", checks["connectivity-1"])
        # a2 rests on the probe; the open connection is only a prerequisite. a1 has no probe of its own.
        self.assertEqual((checks["action-a2"]["supported_by"], checks["action-a2"]["prerequisites"]),
                         (["attack-1"], ["connectivity-1"]))
        self.assertEqual((checks["action-a1"]["supported_by"], checks["action-a1"]["result_key"]), ([], "indirect"))
        # The quotes a reader is shown for the probe are a2's, not a1's.
        cited = {step["action_id"]: [q["quote"] for q in step["quotes"]] for step in report["steps"]}
        self.assertEqual((cited["a1"], cited[checks["attack-1"]["action_ref"]]), (["QA-A"], []))
        self.assertIn("攻擊探針", checks["chain-1"]["expected"])
        # A single candidate whose technique openly differs from the probe is not a match.
        conflict, conflict_checks, _ = self._fake_probe_report(mixed[:1])
        self.assertEqual(conflict["fidelity"]["reproduced"], [])
        self.assertNotIn("action_ref", conflict_checks["attack-1"])

    def test_a_probe_pass_on_a_substitute_is_not_a_reproduction_of_the_original(self):
        """Re-review E: the probe's check passes on what is deployed; the step is not counted as reproduced."""
        one = [{"id": "a1", "name": "QA-one", "target_host_ref": "web", "attack_technique": "T1190"}]
        report, checks, _ = self._fake_probe_report(one, web={
            "image_hint": "vuln-struts2-s2-045", "component_mode": "real", "substitute_for": "Oracle WebLogic"})
        self.assertEqual((checks["attack-1"]["status"], checks["attack-1"]["target"]["kind"]), ("PASS", "substitute"))
        action = checks["action-a1"]
        self.assertEqual((action["status"], action["result_key"]), ("PARTIAL", "substitute"))
        self.assertIn("Oracle WebLogic", action["observed"])
        self.assertNotIn("real target", action["observed"])
        self.assertEqual((report["fidelity"]["reproduced"], report["fidelity"]["partial"]), ([], ["a1"]))
        self.assertNotEqual(report["levels"]["full_chain"], "PASS")

    def test_report_records_the_rules_and_the_chain_check_it_was_judged_by(self):
        """Re-review G: a report says which rules judged it, so an older one is not read as a current PASS."""
        one = [{"id": "a1", "name": "QA-one", "target_host_ref": "web", "attack_technique": "T1190"}]
        capped, _, _ = self._fake_probe_report(one)
        self.assertEqual(capped["criteria_version"], runner.CRITERIA_VERSION)
        self.assertEqual((capped["chain_validation"]["checked"], capped["chain_validation"]["passes"],
                          capped["chain_validation"]["job_id"]), (True, False, "j" * 32))
        untouched, _, _ = self._fake_probe_report([{"id": "a1", "name": "QA", "target_host_ref": "db"}])
        self.assertEqual(untouched["chain_validation"], {"checked": False})

    def test_report_records_the_topology_its_checks_ran_on(self):
        """Round 2 review P1: a graph of a report must draw what the run saw, bound by endpoints, not by position."""
        report = self._run_report()
        topology = report["topology"]
        self.assertEqual([h["id"] for h in topology["hosts"]], ["attacker", "web", "db"])
        self.assertEqual([n["id"] for n in topology["networks"]], ["external", "internal"])
        self.assertEqual((topology["connections"], topology["verify_blocked"]), (
            [{"from_host": "attacker", "to_host": "web", "port": 8080, "protocol": "tcp",
              "reason": "Scenario action(s) a1 require access to web."}],
            [{"from_host": "attacker", "to_host": "db", "port": 5432, "protocol": "tcp",
              "reason": "attacker must not connect directly to the database"}]))
        self.assertNotIn("approval", topology)
        # How a version or an entry point was arrived at is part of the record (assumed is not stated).
        plan = copy.deepcopy(IR["environment_plan"])
        plan["hosts"][1].update(version_basis="assumed", deployed_version="2.3.31", exposure_basis="inferred_entry_point")
        kept = runner._topology_snapshot(plan)["hosts"][1]
        self.assertEqual((kept["version_basis"], kept["deployed_version"], kept["exposure_basis"]),
                         ("assumed", "2.3.31", "inferred_entry_point"))
        # Every path check names its own endpoints, port and protocol: enough to find its line without an index.
        by_id = {check["id"]: check for check in report["checks"]}
        for check_id, path in (("connectivity-1", topology["connections"][0]), ("segmentation-1", topology["verify_blocked"][0])):
            check = by_id[check_id]
            self.assertEqual((check["source_host_ref"], check["host_ref"], check["port"], check["protocol"]),
                             (path["from_host"], path["to_host"], path["port"], path["protocol"]))
        # The record is a copy: a later change of the plan does not reach into the stored report.
        IR["environment_plan"]["hosts"][1]["role"], kept = "changed", IR["environment_plan"]["hosts"][1]["role"]
        try:
            self.assertEqual(topology["hosts"][1]["role"], kept)
        finally:
            IR["environment_plan"]["hosts"][1]["role"] = kept

    def test_reading_a_report_creates_no_database(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(config, "DATA_DIR", Path(temporary)):
            self.assertIsNone(runner.get_latest_report("runner-test"))
            self.assertEqual(list(Path(temporary).iterdir()), [])

    def test_probe_source_and_substitute_wording_follow_what_ran(self):
        """Review 13."""
        actions = [{"id": "a1", "name": "QA-one", "target_host_ref": "web"},
                   {"id": "a2", "name": "QA-two", "target_host_ref": "db"}]
        _, checks, _ = self._fake_probe_report(
            actions, reason="a1", web={"image_hint": "demo-api", "component_mode": "substitute"})
        # pg_isready runs inside the database host, not from the web host.
        self.assertEqual(checks["service-liveness-2"]["source_host_ref"], "db")
        self.assertEqual(checks["connectivity-2"]["source_host_ref"], "web")
        # No probe fits the real database: that is "no probe", not "substitute".
        self.assertEqual(checks["attack-2"]["target"]["kind"], "original")
        self.assertIn("無適用探針", checks["attack-2"]["name"])
        self.assertNotIn("substitute", checks["attack-2"]["observed"])
        self.assertIn("教學替代", checks["attack-1"]["name"])

    def test_a_step_finds_its_plan_host_through_the_planners_id_folding(self):
        """Review 12: the IR says "Web", the plan host is "web"."""
        actions = [{"id": "a1", "name": "QA-one", "target_host_ref": "Web", "attack_technique": "T1190"}]
        report, checks, _ = self._fake_probe_report(actions)
        self.assertEqual((checks["action-a1"]["host_ref"], checks["action-a1"]["status"]), ("web", "PASS"))
        self.assertTrue(runner._host_ref_eq("Web-01", "web_01"))
        self.assertFalse(runner._host_ref_eq("web", "db"))

    def test_report_keeps_each_step_as_it_stood_and_names_checks_by_kind(self):
        """Review 10/14: the report carries its own quotes, service and check kind."""
        actions = [{"id": "a1", "name": "QA-one", "target_host_ref": "web", "attack_technique": "T1190",
                    "evidence_refs": ["q1"]}]
        report, checks, _ = self._fake_probe_report(actions)
        step = report["steps"][0]
        self.assertEqual((step["action_id"], step["host_ref"], step["target"]["kind"]), ("a1", "web", "original"))
        self.assertEqual(step["quotes"][0]["quote"], "QA-A")
        self.assertEqual(checks["connectivity-1"]["service"], {"name": "http", "port": 8080, "protocol": "tcp"})
        self.assertEqual([checks[i]["kind"] for i in ("service-up-web", "connectivity-1", "attack-1", "chain-1",
                                                      "service-liveness-2", "action-a1")],
                         ["service_up", "connectivity", "attack", "path", "liveness", "action"])

    def test_blocked_probe_passes_only_when_the_tcp_path_is_unreachable(self):
        blocked_report = self._run_report()
        blocked = next(check for check in blocked_report["checks"] if check["category"] == "segmentation")
        self.assertEqual(blocked["status"], "PASS")
        self.assertIn("BLOCKED:", blocked["observed"])

        reachable_report = self._run_report("CONNECTED")
        reachable = next(check for check in reachable_report["checks"] if check["category"] == "segmentation")
        self.assertEqual(reachable["status"], "FAIL")
        self.assertIn("CONNECTED", reachable["observed"])

    def test_refused_connection_is_not_a_segmentation_pass(self):
        # ConnectionRefused means the host was reachable and only the port was closed:
        # the two endpoints share a network, so segmentation is NOT proven (R6).
        report = self._run_report("BLOCKED:ConnectionRefusedError:[Errno 111] Connection refused")
        blocked = next(check for check in report["checks"] if check["category"] == "segmentation")
        self.assertEqual(blocked["status"], "NOT_TESTED")
        self.assertIn("refused", blocked["observed"].lower())

    def test_full_chain_is_never_pass_without_declared_attack_actions(self):
        # R1: an environment with zero attack actions must not inherit a full_chain
        # PASS from plumbing (TCP reachable + HTTP 200). No chain -> NOT_TESTED.
        ir = {
            "schema_version": "1.0", "id": "no-actions", "name": "no actions",
            "provenance": {"input_kind": "text", "input_sha256": "0" * 64},
            "actions": [], "relations": [],
            "environment_plan": {
                "hosts": [
                    {"id": "attacker", "role": "attacker", "image_hint": "demo-client",
                     "component_mode": "substitute", "networks": ["external"]},
                    {"id": "web", "role": "web", "image_hint": "demo-api", "component_mode": "substitute",
                     "services": [{"name": "http", "port": 8080, "protocol": "tcp"}],
                     "networks": ["external"]},
                ],
                "networks": [{"id": "external", "internal": True}],
                "connections": [
                    {"from_host": "attacker", "to_host": "web", "port": 8080, "protocol": "tcp",
                     "reason": "reach web"},
                ],
                "verify_blocked": [],
            },
        }
        ps = {"returncode": 0, "stdout": (
            '[{"Service":"attacker","Name":"cr-demo-no-actions-attacker","State":"running"},'
            '{"Service":"web","Name":"cr-demo-no-actions-web","State":"running"}]'), "stderr": ""}
        probe_results = [
            {"returncode": 0, "stdout": "CONNECTED", "stderr": ""},
            {"returncode": 0, "stdout": "HTTP_STATUS:200\nBODY:cr-demo-demo-ok", "stderr": ""},
        ]
        temporary = tempfile.TemporaryDirectory(prefix="cr-validator-unit-")
        self.addCleanup(temporary.cleanup)
        with patch.object(config, "DATA_DIR", Path(temporary.name)), \
                patch.object(runner.store, "get", return_value=ir), \
                patch.object(runner, "get_generated", return_value={"compose": "stub"}), \
                patch.object(runner.manager, "compose_ps_result", return_value=ps), \
                patch.object(runner.manager, "probe_in_service", side_effect=probe_results), \
                patch.object(runner.manager, "container_ipv4_addresses",
                             return_value=[{"network": "internal", "ip": "172.20.0.9"}]), \
                patch.object(runner.manager, "exec_in_service",
                             return_value={"returncode": 0, "stdout": "python-runtime-ok", "stderr": ""}):
            report = runner.run("no-actions")
        self.assertEqual(report["levels"]["env_build"], "PASS")
        self.assertEqual(report["levels"]["full_chain"], "NOT_TESTED")
        self.assertNotEqual(report["levels"]["full_chain"], "PASS")

    def test_unhealthy_container_fails_env_build(self):
        # R7: a running-but-unhealthy container is not a stood-up service.
        temporary = tempfile.TemporaryDirectory(prefix="cr-validator-unit-")
        self.addCleanup(temporary.cleanup)
        ps = {"returncode": 0, "stdout": (
            '[{"Service":"attacker","Name":"cr-demo-runner-test-attacker","State":"running"},'
            '{"Service":"web","Name":"cr-demo-runner-test-web","State":"running","Health":"unhealthy"},'
            '{"Service":"db","Name":"cr-demo-runner-test-db","State":"running"}]'), "stderr": ""}
        probe_results = [
            {"returncode": 0, "stdout": "CONNECTED", "stderr": ""},
            {"returncode": 0, "stdout": "HTTP_STATUS:200\nBODY:cr-demo-demo-ok", "stderr": ""},
            {"returncode": 0, "stdout": "BLOCKED:OSError:[Errno 101] Network is unreachable", "stderr": ""},
        ]

        def exec_result(_sid, service_id, command, timeout=10):
            if service_id == "db":
                return {"returncode": 0, "stdout": "postgres (PostgreSQL) 16.16", "stderr": ""}
            return {"returncode": 0, "stdout": "python-runtime-ok", "stderr": ""}

        with patch.object(config, "DATA_DIR", Path(temporary.name)), \
                patch.object(runner.store, "get", return_value=IR), \
                patch.object(runner, "get_generated", return_value={"compose": "stub"}), \
                patch.object(runner.manager, "compose_ps_result", return_value=ps), \
                patch.object(runner.manager, "probe_in_service", side_effect=probe_results), \
                patch.object(runner.manager, "container_ipv4_addresses",
                             return_value=[{"network": "internal", "ip": "172.20.0.5"}]), \
                patch.object(runner.manager, "exec_in_service", side_effect=exec_result):
            report = runner.run("runner-test")
        web_up = next(c for c in report["checks"] if c["id"] == "service-up-web")
        self.assertEqual(web_up["status"], "FAIL")
        self.assertEqual(report["levels"]["env_build"], "FAIL")

    def test_action_without_explicit_mapping_is_not_tested_not_partial(self):
        # R3: an action is PARTIAL only when a connection names its id AND the action
        # targets that connection's host. a1 targets web and is named -> PARTIAL.
        # a2 targets db, not named on the attacker->web path -> NOT_TESTED.
        report = self._run_report()
        action_checks = {c["action_ref"]: c for c in report["checks"]
                         if c["id"].startswith("action-")}
        self.assertEqual(action_checks["a1"]["status"], "PARTIAL")
        self.assertEqual(action_checks["a2"]["status"], "NOT_TESTED")

    def test_real_planner_reason_with_targetless_actions_is_not_tested(self):
        # Reviewer P1: the real planner writes ONE reason listing every action id for
        # a host, and these scenario actions have no target_host_ref. id-in-reason
        # alone would mark all four PARTIAL; requiring a target match makes them all
        # NOT_TESTED, which is honest -- only the attacker->web TCP path was proven.
        connection = {"from_host": "attacker", "to_host": "web", "port": 8080, "protocol": "tcp",
                      "reason": "Scenario action(s) a1, a2, a3, a4 require access to web server (substitute)."}
        actions = [{"id": f"a{i}", "name": f"step {i}", "target_host_ref": None} for i in range(1, 5)]
        self.assertEqual(runner._explicit_action_refs(connection, actions), [])

    def test_substitutes_name_the_original_software(self):
        # Module 5 substitute_for must surface as the "real" (original) name, so the
        # report reads "以 <substitute> 頂替 <real>", not the stand-in's own image id.
        components = [
            {"host_id": "web", "component": "nginx", "image_hint": "oss-nginx",
             "substitute": True, "substitute_for": "Microsoft IIS",
             "substitute_basis": "catalogue_substitute",
             "fidelity_difference": "deployed as nginx in place of Microsoft IIS; "
                                    "does not reproduce that software or its vulnerabilities"},
            {"host_id": "db", "component": "oss-postgres", "image_hint": "oss-postgres",
             "substitute": False},  # real component, not a substitute -> excluded
            {"host_id": "h1", "component": "demo-api", "image_hint": "demo-api",
             "substitute": True},  # plain harmless demo substitute, no original named
        ]
        subs = runner._build_substitutes(components)
        by_ref = {s["service_ref"]: s for s in subs}
        self.assertNotIn("db", by_ref)
        self.assertEqual(by_ref["web"]["real"], "Microsoft IIS")
        self.assertEqual(by_ref["web"]["substitute"], "nginx")
        self.assertIn("Microsoft IIS", by_ref["web"]["difference"])
        # Plain substitute with no original falls back to its component/image hint.
        # Who chose a substitute is its own field, also when the difference is a stock sentence (fifth review).
        self.assertEqual((by_ref["web"]["chosen_by"], by_ref["web"].get("difference_default")),
                         ("catalogue_substitute", True))
        chosen = runner._build_substitutes([
            {"host_id": "a", "component": "nginx", "substitute_for": "IIS", "substitute_basis": "user_chosen"},
            {"host_id": "b", "component": "nginx", "substitute_for": "IIS", "substitute_basis": "user_chosen",
             "substitute_origin": "machine"},
            {"host_id": "c", "component": "nginx", "substitute_for": "IIS", "substitute_basis": "user_chosen",
             "fidelity_difference": "TLS 1.0 is not offered"}])
        self.assertEqual([s["chosen_by"] for s in chosen], ["user_chosen", "machine", "user_chosen"])
        self.assertEqual([s.get("difference_default") for s in chosen], [True, True, None])
        self.assertIn("TLS 1.0 is not offered", chosen[2]["difference"])
        # No original is recorded for the plain demo host: it stays unknown, never "demo-api".
        self.assertNotIn("real", by_ref["h1"])

    def test_explicit_mapping_requires_matching_target_host(self):
        # When an action both is named and targets the connection's host, it maps.
        connection = {"from_host": "attacker", "to_host": "web", "port": 80, "protocol": "tcp",
                      "reason": "Scenario action(s) a1, a2 require access to web."}
        actions = [{"id": "a1", "target_host_ref": "web"}, {"id": "a2", "target_host_ref": "db"}]
        self.assertEqual(runner._explicit_action_refs(connection, actions), ["a1"])

    def test_name_resolution_failure_is_not_counted_as_blocked(self):
        # A DNS/gaierror failure proves nothing about the network path: must be NOT_TESTED, never PASS.
        report = self._run_report("UNRESOLVED:[Errno -3] Temporary failure in name resolution")
        blocked = next(check for check in report["checks"] if check["category"] == "segmentation")
        self.assertEqual(blocked["status"], "NOT_TESTED")

    def test_segmentation_is_not_tested_without_a_target_ip(self):
        # If the target container IP cannot be determined, segmentation is not proven at the TCP layer.
        report = self._run_report(target_ip=None)
        blocked = next(check for check in report["checks"] if check["category"] == "segmentation")
        self.assertEqual(blocked["status"], "NOT_TESTED")


if __name__ == "__main__":
    unittest.main()
