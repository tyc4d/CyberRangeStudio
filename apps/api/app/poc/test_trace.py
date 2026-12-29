"""Traceability joins only; synthetic artifacts, no payload, network or deployment is exercised."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app.poc import trace
from app.poc.chain.test_chain import ArtifactFixture
from app.traceability import target_descriptor, targets_by_host


class TargetDescriptorTests(unittest.TestCase):
    def test_substitute_original_and_not_deployed_stay_distinct(self):
        report = {"components": [
            {"host_id": "web", "component": "demo-api", "component_mode": "substitute", "substitute": True,
             "substitute_for": "Apache Struts 2.3", "substitute_basis": "user_chosen", "deployable": True},
            {"host_id": "auto", "component": "oss-nginx", "component_mode": "real", "substitute": True,
             "substitute_for": "IIS", "substitute_basis": "user_chosen", "substitute_origin": "machine",
             "deployable": True},
            {"host_id": "db", "component": "oss-postgres", "component_mode": "real", "substitute": False,
             "version": "16", "deployable": True, "runtime": "container"},
            {"host_id": "dc", "component": "not_deployed", "component_mode": "not_deployed",
             "substitute": False, "reason": "no image"},
            {"host_id": "odd", "component": "unsupported", "component_mode": "real", "substitute": False,
             "deployable": False},
        ]}
        targets = targets_by_host(report)
        self.assertEqual(targets["web"], {"kind": "substitute", "original": "Apache Struts 2.3",
                                          "chosen_by": "user_chosen", "deployed": "demo-api",
                                          "runtime": "container"})
        # A real image that stands in for other software is still a substitute, and the
        # one-click fill is never reported as a person's choice.
        self.assertEqual((targets["auto"]["kind"], targets["auto"]["chosen_by"]), ("substitute", "machine"))
        self.assertEqual((targets["db"]["kind"], targets["db"]["version"]), ("original", "16"))
        self.assertEqual(targets["dc"], {"kind": "not_deployed", "reason": "no image"})
        self.assertEqual(targets["odd"], {"kind": "unknown"})
        self.assertEqual(target_descriptor(None), {"kind": "unknown"})


class TraceTests(ArtifactFixture):
    def setUp(self):
        super().setUp()
        self.ir.update({
            "actions": [
                {"id": "a1", "name": "Exploit the web application", "attack_technique": "T1190",
                 "target_host_ref": "web", "evidence_refs": ["ev1", "gone"]},
                {"id": "a2", "name": "Read the database", "target_host_ref": "db"},
            ],
            "evidence": [{"id": "ev1", "quote": "The actor exploited the web application.",
                          "locator": {"kind": "paragraph", "ref": "3"}, "quote_match": "exact"}],
            "hosts": [{"id": "web", "role": "web server"}, {"id": "db", "role": "database"}],
            "services": [{"id": "svc-web", "host_ref": "web", "name": "Apache Struts", "version": "2.3.31",
                          "cve": ["CVE-2017-5638"]}],
            "environment_plan": {
                "hosts": [
                    {"id": "web", "role": "web", "image_hint": "demo-api", "component_mode": "substitute",
                     "substitute_for": "Apache Struts", "substitute_basis": "user_chosen",
                     "services": [{"name": "http", "port": 8080, "protocol": "tcp"}], "networks": ["internal"]},
                    {"id": "db", "role": "database", "image_hint": "oss-postgres", "component_mode": "real",
                     "services": [{"name": "postgres", "port": 5432, "protocol": "tcp"}],
                     "networks": ["internal"]},
                ],
                "networks": [{"id": "internal", "internal": True}],
            },
        })
        self.plan = {"scenario_id": "s1", "generated_at": "2026-11-16T00:00:00Z", "items": [
            {"action_id": "a1", "strategy": "poc_exec", "poc_required": True, "required_predecessors": [],
             "preconditions": [], "expected_evidence": "echoed marker", "target_host_ref": "web",
             "service_ref": "svc-web"},
            {"action_id": "a2", "strategy": "poc_exec", "poc_required": True, "required_predecessors": ["a1"],
             "preconditions": [], "expected_evidence": "row read", "target_host_ref": "db"},
        ]}
        self.runs: list[dict] = []
        self.report = None
        for target, options in (
            ("app.poc.service.plan", {"side_effect": lambda sid: self.plan}),
            ("app.poc.store.get_runs", {"side_effect": lambda sid: self.runs}),
            ("app.validator.runner.get_latest_report", {"side_effect": lambda sid: self.report}),
        ):
            mock = patch(target, **options)
            mock.start()
            self.addCleanup(mock.stop)

    def step(self, action_id="a1"):
        return next(s for s in trace.build_trace("s1")["steps"] if s["action_id"] == action_id)

    def test_step_is_joined_to_host_service_quote_and_target(self):
        step = self.step()
        self.assertEqual(step["host"], {"id": "web", "role": "web server"})
        self.assertEqual(step["service"], {"id": "svc-web", "name": "Apache Struts", "version": "2.3.31",
                                           "cve": ["CVE-2017-5638"]})
        self.assertEqual((step["target"]["kind"], step["target"]["original"], step["target"]["deployed"]),
                         ("substitute", "Apache Struts", "demo-api"))
        self.assertEqual(step["quotes"][0]["quote"], "The actor exploited the web application.")
        self.assertEqual(step["quotes"][0]["locator"], {"kind": "paragraph", "ref": "3"})
        # A cited quote that has no record is reported as missing, not dropped.
        self.assertEqual(step["quotes"][1], {"id": "gone", "found": False})
        self.assertEqual(self.step("a2")["target"]["kind"], "original")

    def test_a_step_with_no_run_claims_no_test(self):
        step = self.step()
        self.assertIsNone(step["poc"])
        with self.assertRaises(KeyError):
            trace.read_evidence("s1", "a1", 0)

    def test_run_shows_the_verified_status_the_real_target_and_readable_evidence(self):
        self.runs = [self.run_result("a1")]
        poc = self.step()["poc"]
        self.assertEqual((poc["status"], poc["reported_status"], poc["tested"]), ("PASS", "PASS", True))
        self.assertTrue(poc["log_verified"] and poc["ownership_verified"])
        # The run's target comes from its hashed log, and keeps the substitute mark.
        self.assertEqual(poc["ran_against"]["host_ref"], "web")
        self.assertEqual(poc["ran_against"]["target"]["kind"], "substitute")
        effect, log = poc["evidence"]
        self.assertEqual((effect["kind"], effect["readable"], effect["proves_effect"]),
                         ("exploit_effect", True, True))
        self.assertEqual((log["kind"], log["readable"], log["proves_effect"]), ("log", True, False))
        shown = trace.read_evidence("s1", "a1", effect["index"])
        self.assertEqual(shown["text"], self.proof["expected_marker"])
        self.assertFalse(shown["truncated"])
        # The log entry shows the target's output, not the runner's internal record.
        self.assertEqual(trace.read_evidence("s1", "a1", log["index"])["text"], self.proof["expected_marker"])
        self.assertNotIn("path", effect)

    def test_trace_never_upgrades_a_status(self):
        # a2 passed by itself, but its required predecessor did not run: the chain blocks it.
        self.runs = [self.run_result("a2")]
        poc = self.step("a2")["poc"]
        self.assertEqual((poc["reported_status"], poc["status"]), ("PASS", "BLOCKED"))

    def test_changed_or_unbound_evidence_is_not_shown(self):
        run = self.run_result("a1")
        self.runs = [run]
        (self.root / run["evidence"][0]["path"]).write_bytes(b"changed after the run")
        poc = self.step()["poc"]
        self.assertFalse(poc["log_verified"])
        self.assertTrue(all(not item["readable"] and not item["proves_effect"] for item in poc["evidence"]))
        self.assertNotEqual(poc["status"], "PASS")
        with self.assertRaises(trace.EvidenceUnavailable):
            trace.read_evidence("s1", "a1", 0)

    def test_evidence_is_found_by_position_only(self):
        self.runs = [self.run_result("a1")]
        for index in (-1, 2, 99):
            with self.assertRaises(KeyError):
                trace.read_evidence("s1", "a1", index)
        with self.assertRaises(KeyError):
            trace.read_evidence("s1", "../../etc/passwd", 0)
        with self.assertRaises(KeyError):
            trace.read_evidence("unknown", "a1", 0)

    def test_unredacted_evidence_is_not_served(self):
        run = self.run_result("a1")
        run["evidence"][0]["redacted"] = False
        self.seal(run)
        self.runs = [run]
        self.assertFalse(self.step()["poc"]["evidence"][0]["readable"])
        with self.assertRaises(trace.EvidenceUnavailable):
            trace.read_evidence("s1", "a1", 0)

    def test_two_attempts_for_one_action_choose_none(self):
        self.runs = [self.run_result("a1"), self.run_result("a1")]
        poc = self.step()["poc"]
        self.assertEqual((poc["ambiguous"], poc["tested"], poc["status"], poc["evidence"]),
                         (True, False, "BLOCKED", []))
        with self.assertRaises(KeyError):
            trace.read_evidence("s1", "a1", 0)

    def test_module8_checks_follow_their_action(self):
        self.report = {"run_at": "2026-11-16T00:00:00Z", "checks": [
            {"id": "action-a1", "name": "x", "category": "chain", "status": "PARTIAL", "action_ref": "a1",
             "host_ref": "web", "target": {"kind": "substitute"}},
            {"id": "service-up-db", "name": "y", "category": "service_up", "status": "PASS"}]}
        built = trace.build_trace("s1")
        self.assertEqual([c["id"] for c in built["steps"][0]["checks"]], ["action-a1"])
        self.assertEqual(built["steps"][1]["checks"], [])
        self.assertEqual(built["validation_run_at"], "2026-11-16T00:00:00Z")

    def test_routes_map_errors(self):
        from app.routers import poc as router

        with self.assertRaises(HTTPException) as missing:
            router.poc_trace("unknown")
        self.assertEqual(missing.exception.status_code, 404)
        with self.assertRaises(HTTPException) as none:
            router.poc_trace_evidence("s1", "a1", 0)
        self.assertEqual(none.exception.status_code, 404)
        run = self.run_result("a1")
        self.runs = [run]
        self.assertEqual(router.poc_trace_evidence("s1", "a1", 0)["kind"], "exploit_effect")
        (self.root / run["evidence"][0]["path"]).unlink()
        with self.assertRaises(HTTPException) as changed:
            router.poc_trace_evidence("s1", "a1", 0)
        self.assertEqual(changed.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
