"""Traceability joins and access; synthetic artifacts only. No payload, network or deployment is exercised."""
from __future__ import annotations

import copy
import json
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import store_auth
from app.poc import service, trace
from app.poc import store as poc_store
from app.poc.chain.evidence import execution_log
from app.poc.chain.test_chain import ArtifactFixture
from app.poc.runner import runner as poc_runner
from app.poc.runner.models import ExecutionRequest
from app.traceability import (
    plan_host_id, plan_targets, resolve_service, run_host, step_snapshot, target_descriptor, targets_by_host,
)

JOB_A, JOB_B = "a" * 32, "b" * 32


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
        # The attacker client is a lab tool: not a substitute for anything, and not "not recorded".
        helper = {"host_id": "atk", "component": "demo-client", "component_mode": "substitute",
                  "substitute": False, "deployable": True}
        self.assertEqual(target_descriptor(helper)["kind"], "helper")
        self.assertEqual(target_descriptor(None), {"kind": "unknown"})

    def test_a_vm_guest_the_report_cannot_deploy_is_not_called_the_original_product(self):
        plan = {"hosts": [{"id": "guest", "role": "server", "runtime": "vm", "networks": ["int"],
                           "substitute_for": "QA"}],
                "networks": [{"id": "int", "internal": True}]}
        self.assertEqual(plan_targets({"environment_plan": plan}, "qa")["guest"], {"kind": "unknown"})

    def test_host_and_service_are_resolved_only_when_unique(self):
        ir = {"hosts": [{"id": "Web-01"}],
              "services": [{"id": "svc-web", "name": "nginx", "host_ref": "Web-01"},
                           {"id": "svc-off", "name": "disabled", "host_ref": "Web-01", "cve": ["QA"],
                            "lab_enabled": False}],
              "environment_plan": {"hosts": [{"id": "web_01"}, {"id": "db"}]}}
        # The planner folds "Web-01" to "web_01"; the trace follows the same folding.
        self.assertEqual(plan_host_id(ir, "Web-01"), "web_01")
        self.assertIsNone(plan_host_id(ir, "mail"))
        # A service the lab does not run is never offered, even when it carries the CVE.
        self.assertEqual(resolve_service(ir, {"target_host_ref": "Web-01"})["id"], "svc-web")
        # A choice that no longer fits is a conflict. The step is not pointed at another service.
        self.assertIsNone(resolve_service(ir, {"target_host_ref": "Web-01"}, "svc-off"))
        # No host: no service and no target, never the first one in the list.
        self.assertIsNone(resolve_service(ir, {}))
        snapshot = step_snapshot({**ir, "actions": [{"id": "a1"}]}, "qa", "a1")
        self.assertEqual((snapshot["host_ref"], snapshot["target"], snapshot["service"]),
                         (None, {"kind": "unknown"}, None))
        # Two fitting services and no plan choice: none is picked, unless exactly one carries a CVE.
        ir["services"].append({"id": "svc-2", "name": "other", "host_ref": "Web-01"})
        self.assertIsNone(resolve_service(ir, {"target_host_ref": "Web-01"}))
        ir["services"][-1]["cve"] = ["CVE-QA"]
        self.assertEqual(resolve_service(ir, {"target_host_ref": "Web-01"})["id"], "svc-2")

    def test_a_scenario_that_disagrees_about_a_service_host_is_refused_not_resolved(self):
        """Third review: the step says host web, the host lists the service, the service says host db."""
        ir = {"id": "qa", "relations": [],
              "hosts": [{"id": "web", "service_refs": ["struts"]}, {"id": "db"}],
              "services": [{"id": "struts", "name": "Struts", "host_ref": "db", "cve": ["CVE-2017-5638"],
                            "catalogue_component": "vuln-struts2-s2-045"}],
              "actions": [{"id": "a1", "name": "Exploit Struts", "target_host_ref": "web",
                           "attack_technique": "T1190"}],
              "environment_plan": {"hosts": [{"id": "web"}, {"id": "db"}]}}
        item = service.build_plan("qa", ir)["items"][0]
        # The plan picks neither side: no service for the step, so nothing to run against "db".
        self.assertNotIn("service_ref", item)
        self.assertNotEqual(item["strategy"], "poc_exec")
        self.assertIsNone(run_host(ir, ir["actions"][0], "struts"))
        self.assertEqual(service._compose_service_ref(ir, {**item, "service_ref": "struts"}), "")
        self.assertIsNone(step_snapshot(ir, "qa", "a1", None, "struts")["service"])
        # A request that names "db" anyway is refused by the runner before any target is inspected.
        request = ExecutionRequest(action_id="a1", scenario_id="qa", service_ref="db", ir_service_ref="struts",
                                   source_url="local://qa", ref={}, sha256="0" * 64, exec_method="http_seq",
                                   payload="x", expected_marker="m", job_id="c" * 32)
        with tempfile.TemporaryDirectory() as tmp, patch("app.config.DATA_DIR", Path(tmp)), \
                patch("app.store.get", return_value=ir), \
                patch("app.poc.runner.runner.assert_target_owned", side_effect=AssertionError("must not reach the guard")):
            result = poc_runner.SandboxRunner().execute(request)
            log = execution_log(poc_runner._result_dict(result))
        self.assertEqual((result.status, result.target_ownership_verified, log["blocked_by"]),
                         ("BLOCKED", False, "target_mismatch"))
        self.assertIn("do not agree", result.failure_reason)
        # The consistent scenario still runs where the plan says.
        ir["services"][0]["host_ref"] = "web"
        self.assertEqual(run_host(ir, ir["actions"][0], "struts"), "web")
        self.assertEqual(poc_runner._target_mismatch(
            ExecutionRequest(**{**request.__dict__, "service_ref": "web"})), None)

    def test_plan_runner_and_trace_resolve_host_and_service_the_same_way(self):
        """Re-review C: one resolver. The plan does not pick what the trace would refuse."""
        ir = {"id": "qa", "relations": [], "hosts": [{"id": "Web-01"}],
              "services": [{"id": "svc-web", "name": "nginx", "host_ref": "Web-01"},
                           {"id": "svc-off", "name": "disabled", "host_ref": "Web-01", "cve": ["QA"],
                            "lab_enabled": False}],
              "actions": [{"id": "a1", "name": "Read nginx", "target_host_ref": "Web-01"},
                          {"id": "a2", "name": "No host"}],
              "environment_plan": {"hosts": [{"id": "web_01"}, {"id": "db"}]}}
        items = {item["action_id"]: item for item in service.build_plan("qa", ir)["items"]}
        # The disabled service with the CVE is not chosen, and the host is the planner's folded id.
        self.assertEqual(items["a1"]["service_ref"], "svc-web")
        self.assertEqual(service._compose_service_ref(ir, items["a1"]), "web_01")
        self.assertEqual(step_snapshot(ir, "qa", "a1", None, items["a1"]["service_ref"])["host_ref"], "web_01")
        # A step with no host gets no service and no host anywhere; a lone plan host is not a guess.
        self.assertNotIn("service_ref", items["a2"])
        self.assertEqual(service._compose_service_ref(ir, items["a2"]), "")
        self.assertEqual(service._compose_service_ref({**ir, "environment_plan": {"hosts": [{"id": "only"}]}},
                                                      items["a2"]), "")


def _plan(web: dict) -> dict:
    return {"hosts": [{"id": "web", "role": "web", "networks": ["internal"],
                       "services": [{"name": "http", "port": 8080, "protocol": "tcp"}], **web},
                      {"id": "db", "role": "database", "image_hint": "oss-postgres", "component_mode": "real",
                       "services": [{"name": "postgres", "port": 5432, "protocol": "tcp"}],
                       "networks": ["internal"]}],
            "networks": [{"id": "internal", "internal": True}]}


ORIGINAL = {"image_hint": "oss-nginx", "component_mode": "real",
            "services": [{"name": "http", "port": 80, "protocol": "tcp"}]}
SUBSTITUTE = {"image_hint": "demo-api", "component_mode": "substitute", "substitute_for": "Apache Struts",
              "substitute_basis": "user_chosen"}


class TraceFixture(ArtifactFixture):
    def setUp(self):
        super().setUp()
        self.ir.update({
            "ir_version": 3,
            "actions": [
                {"id": "a1", "name": "Exploit the web application", "attack_technique": "T1190",
                 "target_host_ref": "web", "evidence_refs": ["ev1", "gone"]},
                {"id": "a2", "name": "Read the database", "target_host_ref": "db"},
            ],
            "evidence": [{"id": "ev1", "quote": "QA-A", "locator": {"kind": "paragraph", "ref": "3"},
                          "quote_match": "exact"}],
            "hosts": [{"id": "web", "role": "web server"}, {"id": "db", "role": "database"}],
            "services": [{"id": "svc-web", "host_ref": "web", "name": "Apache Struts", "version": "2.3.31",
                          "cve": ["CVE-2017-5638"]}],
            "environment_plan": _plan(SUBSTITUTE),
        })
        self.irs = {"s1": self.ir}
        self.plan = {"scenario_id": "s1", "generated_at": "2026-11-16T00:00:00Z", "items": [
            {"action_id": "a1", "strategy": "poc_exec", "poc_required": True, "required_predecessors": [],
             "preconditions": [], "expected_evidence": "echoed marker", "target_host_ref": "web",
             "service_ref": "svc-web"},
            {"action_id": "a2", "strategy": "poc_exec", "poc_required": True, "required_predecessors": ["a1"],
             "preconditions": [], "expected_evidence": "row read", "target_host_ref": "db"},
        ]}
        self.rows: dict[str, list[dict]] = {"s1": []}
        for target, options in (
            ("app.store.get", {"side_effect": lambda sid: self.irs.get(sid)}),
            ("app.poc.service.build_plan", {"side_effect": lambda sid, ir: {**self.plan, "scenario_id": sid}}),
            ("app.poc.store.get_runs", {"side_effect": lambda sid: self.rows.get(sid, [])}),
            ("app.store_auth._DB", {"new": self.root / "auth.db"}),
        ):
            mock = patch(target, **options)
            mock.start()
            self.addCleanup(mock.stop)

    def job(self, job_id=JOB_A):
        poc_store.create_job(job_id, "s1", "execute")
        return job_id

    def run_in(self, job_id, action_id="a1", status="PASS", snapshot=True, **kw):
        """A sealed synthetic run. Its log carries the target snapshot the real runner writes."""
        run = self.run_result(action_id, status, job=job_id, **kw)
        if snapshot:
            self.logs[id(run)]["snapshot"] = step_snapshot(self.ir, "s1", action_id, "web", "svc-web")
            self.seal(run)
        self.rows["s1"].append(run)
        return run

    def step(self, action_id="a1"):
        return next(s for s in trace.build_trace("s1")["steps"] if s["action_id"] == action_id)

    def read(self, poc, index=0, action_id="a1", scenario="s1"):
        return trace.read_evidence(scenario, action_id, index, poc["run_id"], poc["evidence"][index]["sha256"])


class TraceTests(TraceFixture):
    def test_planned_target_is_the_plan_and_a_step_with_no_run_claims_no_test(self):
        step = self.step()
        self.assertEqual(step["host"], {"id": "web", "role": "web server"})
        planned = step["planned"]
        self.assertEqual((planned["host_ref"], planned["target"]["kind"], planned["target"]["original"]),
                         ("web", "substitute", "Apache Struts"))
        self.assertEqual(planned["service"], {"id": "svc-web", "name": "Apache Struts", "version": "2.3.31",
                                              "cve": ["CVE-2017-5638"]})
        self.assertEqual(planned["quotes"][0]["quote"], "QA-A")
        self.assertEqual(planned["quotes"][1], {"id": "gone", "found": False})
        self.assertEqual(self.step("a2")["planned"]["target"]["kind"], "original")
        self.assertEqual((step["poc"], step["status"]), (None, "NOT_TESTED"))
        with self.assertRaises(KeyError):
            trace.read_evidence("s1", "a1", 0, "0" * 32, "0" * 64)

    def test_run_shows_its_own_record_and_only_verified_evidence_is_marked(self):
        self.run_in(self.job())
        poc = self.step()["poc"]
        self.assertEqual((poc["state"], poc["status"], poc["reported_status"], poc["tested"], poc["ownership"]),
                         ("run", "PASS", "PASS", True, "verified"))
        self.assertEqual((poc["job_id"], poc["scenario_changed"]), (JOB_A, False))
        self.assertEqual((poc["recorded"]["host_ref"], poc["recorded"]["target"]["kind"]), ("web", "substitute"))
        effect, log = poc["evidence"]
        self.assertEqual((effect["kind"], effect["readable"], effect["verified"]), ("exploit_effect", True, "effect"))
        self.assertEqual((log["kind"], log["readable"], log["verified"]), ("log", True, None))
        shown = self.read(poc, 0)
        self.assertEqual((shown["text"], shown["content"], shown["run_id"], shown["job_id"]),
                         (self.proof["expected_marker"], "file", poc["run_id"], JOB_A))
        # The log entry is an excerpt (the target's output); the hash is the whole file's.
        excerpt = self.read(poc, 1)
        self.assertEqual((excerpt["content"], excerpt["text"]), ("output_excerpt", self.proof["expected_marker"]))
        self.assertNotIn("path", json.dumps(poc))

    def test_old_run_keeps_its_own_target_and_quotes_when_the_plan_changes(self):
        """Review 02: editing the plan must not relabel a run that was made before the edit."""
        self.ir["environment_plan"] = _plan(ORIGINAL)
        self.run_in(self.job())
        before = self.step()
        self.assertEqual(before["poc"]["recorded"]["target"]["kind"], "original")
        self.assertEqual(before["poc"]["status"], "PASS")
        # The scenario is edited after the run: a substitute now, and another quote.
        self.ir["environment_plan"] = _plan(SUBSTITUTE)
        self.ir["evidence"][0]["quote"] = "QA-B"
        after = self.step()
        self.assertTrue(after["poc"]["scenario_changed"])
        self.assertNotEqual(after["poc"]["status"], "PASS")
        # The run still says what it was aimed at then; today's plan is shown apart, as the plan.
        self.assertEqual(after["poc"]["recorded"]["target"]["kind"], "original")
        self.assertEqual(after["poc"]["recorded"]["quotes"][0]["quote"], "QA-A")
        self.assertEqual(after["planned"]["target"]["kind"], "substitute")
        self.assertEqual(after["planned"]["quotes"][0]["quote"], "QA-B")

    def test_run_without_a_snapshot_is_not_filled_in_from_the_plan(self):
        self.run_in(self.job(), snapshot=False)
        self.assertIsNone(self.step()["poc"]["recorded"])

    def test_evidence_of_another_run_is_refused(self):
        """Review 03: the dialog holds batch A; batch B must not be served under A's label."""
        self.run_in(self.job(JOB_A))
        seen = self.step()["poc"]
        self.assertEqual(self.read(seen)["run_id"], seen["run_id"])
        # A second batch replaces the selected run. Same URL shape, different run.
        self.run_in(self.job(JOB_B))
        with self.assertRaises(trace.EvidenceStale):
            self.read(seen)
        now = self.step()["poc"]
        self.assertEqual((now["job_id"], self.read(now)["run_id"]), (JOB_B, now["run_id"]))
        self.assertNotEqual(now["run_id"], seen["run_id"])
        with self.assertRaises(trace.EvidenceStale):
            trace.read_evidence("s1", "a1", 0, now["run_id"], "f" * 64)

    def test_a_row_of_another_scenario_is_never_used(self):
        """Review 04a: a misplaced row cannot be read through a scenario that has no run."""
        run = self.run_in(self.job())
        seen = self.step()["poc"]
        self.irs["s2"] = {"id": "s2", "actions": [{"id": "a1", "name": "other"}], "relations": []}
        self.rows["s2"] = [run]
        other = trace.build_trace("s2")["steps"][0]["poc"]
        self.assertEqual(other["state"], "unverifiable")
        with self.assertRaises(KeyError):
            self.read(seen, scenario="s2")

    def test_an_extra_log_file_is_not_this_runs_evidence(self):
        """Review 04b."""
        old = self.run_in(self.job(JOB_A))
        run = self.run_in(self.job(JOB_B))
        run["evidence"].append(old["evidence"][1])
        poc = self.step()["poc"]
        self.assertEqual([e["readable"] for e in poc["evidence"]], [True, True, False])
        with self.assertRaises(trace.EvidenceUnavailable):
            self.read(poc, 2)

    def test_redaction_must_hold_in_the_result_and_in_the_sealed_log(self):
        """Review 04c."""
        run = self.run_in(self.job())
        run["evidence"][0]["redacted"] = False
        self.seal(run)                         # sealed as NOT redacted
        run["evidence"][0]["redacted"] = True  # the result row alone is flipped afterwards
        poc = self.step()["poc"]
        self.assertFalse(poc["evidence"][0]["readable"])
        with self.assertRaises(trace.EvidenceUnavailable):
            self.read(poc, 0)

    def test_a_changed_file_is_unverifiable_not_untested(self):
        """Review 04d: with a stored job, a tampered run must not read as 'no run'."""
        run = self.run_in(self.job())
        (self.root / run["evidence"][0]["path"]).write_bytes(b"changed after the run")
        poc = self.step()["poc"]
        self.assertEqual((poc["state"], poc["status"]), ("unverifiable", "NOT_TESTED"))
        self.assertNotIn("evidence", poc)
        with self.assertRaises(KeyError):
            trace.read_evidence("s1", "a1", 0, "0" * 32, run["evidence"][0]["sha256"])
        # An unreadable row of an older job is history, once a newer job has its own verified row.
        self.run_in(self.job(JOB_B), start=30)
        self.assertEqual(self.step()["poc"]["state"], "run")

    def test_a_readable_file_is_not_proof(self):
        """Review 05: a valid hash on a file without the marker verifies nothing."""
        run = self.run_in(self.job())
        directory = (self.root / run["logs_path"]).parent.relative_to(self.root)
        run["evidence"][0] = self.artifact(directory, "effect.txt", b"QA-B")
        self.seal(run)
        poc = self.step()["poc"]
        self.assertNotEqual(poc["status"], "PASS")
        self.assertEqual((poc["evidence"][0]["readable"], poc["evidence"][0]["verified"]), (True, None))

    def test_ownership_checked_is_not_delivered(self):
        """Review 06: a blocked run with a verified owner did not test anything."""
        run = self.run_in(self.job(), status="BLOCKED")
        run["stages"] = dict.fromkeys(run["stages"], False)
        self.seal(run)
        poc = self.step()["poc"]
        self.assertEqual((poc["ownership"], poc["tested"], poc["status"]), ("verified", False, "BLOCKED"))

    def test_unmet_predecessor_is_not_an_ownership_failure(self):
        """Review 16: the real runner record for a gated step says which gate stopped it."""
        request = ExecutionRequest(action_id="a2", scenario_id="s1", service_ref="db", source_url="local://qa",
                                   ref={}, sha256="0" * 64, exec_method="http_seq", payload="x",
                                   expected_marker="m", job_id=self.job(), required_predecessors=("a1",))
        result = poc_runner._result_dict(poc_runner._blocked_predecessor_result(request, ["a1"]))
        log = execution_log(result)
        self.assertEqual((log["blocked_by"], log["unmet_predecessors"]), ("predecessor", ["a1"]))
        # The runner wrote the target as it stood in the scenario it hashed.
        self.assertEqual((log["snapshot"]["host_ref"], log["snapshot"]["target"]["kind"]), ("db", "original"))
        self.assertNotIn("snapshot", log["context"])
        self.rows["s1"].append(result)
        poc = self.step("a2")["poc"]
        self.assertEqual((poc["ownership"], poc["blocked_by"], poc["unmet_predecessors"], poc["tested"]),
                         ("not_checked", "predecessor", ["a1"], False))

    def test_trace_never_upgrades_a_status(self):
        # a2 passed by itself, but its required predecessor did not run: the chain blocks it.
        self.run_in(self.job(), "a2")
        poc = self.step("a2")["poc"]
        self.assertEqual((poc["reported_status"], poc["status"]), ("PASS", "BLOCKED"))

    def test_two_attempts_for_one_action_choose_none(self):
        """Re-review B: neither attempt is selected, for the summary or for a file."""
        job = self.job()
        first, last = self.run_in(job), self.run_in(job)
        self.assertEqual(self.step()["poc"], {"state": "ambiguous", "status": "BLOCKED"})
        for run in (first, last):
            run_id = execution_log(run)["context"]["run_id"]
            with self.assertRaises(KeyError):
                trace.read_evidence("s1", "a1", 0, run_id, run["evidence"][0]["sha256"])

    def test_a_log_that_contradicts_itself_or_its_row_is_unverifiable(self):
        """Re-review C: a valid hash does not make the fields agree."""
        # The log says ownership was verified for "web", its snapshot says the target was "db".
        run = self.run_in(self.job(JOB_A), snapshot=False)
        self.logs[id(run)]["snapshot"] = step_snapshot(self.ir, "s1", "a2", "db")
        self.seal(run)
        self.assertEqual(self.step()["poc"]["state"], "unverifiable")
        # The log sealed the stages; the result row alone was changed afterwards.
        self.rows["s1"].clear()
        run = self.run_in(self.job(JOB_B), start=30)
        self.logs[id(run)]["stages"] = dict(run["stages"])
        self.seal(run)
        self.assertEqual(self.step()["poc"]["state"], "run")
        run["stages"]["delivered"] = False
        poc = self.step()["poc"]
        self.assertEqual(poc["state"], "unverifiable")
        self.assertNotIn("tested", poc)

    def test_a_result_row_is_matched_to_its_trace_by_its_own_log_hash(self):
        """Re-review A: the page links a result card to a trace entry only through this hash."""
        first = self.run_in(self.job(JOB_A))
        log_hash = lambda run: next(e["sha256"] for e in run["evidence"] if e["kind"] == "log")
        self.assertEqual(self.step()["poc"]["log_sha256"], log_hash(first))
        second = self.run_in(self.job(JOB_B), start=30)
        now = self.step()["poc"]["log_sha256"]
        self.assertEqual(now, log_hash(second))
        self.assertNotEqual(now, log_hash(first))

    def test_the_real_runner_seals_stages_and_ownership_in_the_log(self):
        request = ExecutionRequest(action_id="a2", scenario_id="s1", service_ref="db", source_url="local://qa",
                                   ref={}, sha256="0" * 64, exec_method="http_seq", payload="x",
                                   expected_marker="m", job_id=self.job(), required_predecessors=("a1",))
        result = poc_runner._result_dict(poc_runner._blocked_predecessor_result(request, ["a1"]))
        log = execution_log(result)
        self.assertEqual((log["stages"], log["target_ownership_verified"]), (result["stages"], False))

    def test_evidence_is_found_by_position_only(self):
        self.run_in(self.job())
        poc = self.step()["poc"]
        for index in (-1, 2, 99):
            with self.assertRaises(KeyError):
                trace.read_evidence("s1", "a1", index, poc["run_id"], "0" * 64)
        with self.assertRaises(KeyError):
            trace.read_evidence("s1", "../../etc/passwd", 0, poc["run_id"], "0" * 64)
        with self.assertRaises(KeyError):
            trace.read_evidence("unknown", "a1", 0, poc["run_id"], "0" * 64)


class ProvenanceTests(TraceFixture):
    """Round 3: why a step exists, what it needs, what it was handed, and what stops it."""

    def steps(self):
        built = trace.build_trace("s1")
        return {step["action_id"]: step for step in built["steps"]}, built["chain"]

    def test_a_step_says_why_it_exists_and_keeps_order_apart_from_dependency(self):
        # a2 depends on a1 (cited, carries a credential). A second relation only says a2 came before a1 in the report.
        self.ir["relations"].append({"id": "t1", "kind": "temporal", "from_action": "a2", "to_action": "a1"})
        steps, _ = self.steps()
        self.assertEqual(steps["a2"]["why"]["depends_on"], [{"action_id": "a1", "relation_id": None, "cited": True,
                                                              "epistemic_status": None, "carried": "cred"}])
        self.assertEqual((steps["a1"]["why"]["after"], steps["a1"]["why"]["depends_on"]), (["a2"], []))
        # Time order is never a precondition: a1 waits on nothing but its own run.
        self.assertFalse([c for c in steps["a1"]["preconditions"] if c["kind"] in ("predecessor", "handover")])
        self.assertEqual(steps["a1"]["waiting"], {"state": "not_run", "blockers": [{"key": "not_run_yet"}]})
        self.assertEqual((steps["a1"]["why"]["quotes_found"], steps["a1"]["why"]["quotes_missing"]), (1, 1))

    def test_a_waiting_step_names_the_step_it_waits_for(self):
        self.job()                                             # a batch is recorded as pending
        steps, chain = self.steps()
        self.assertEqual(steps["a2"]["waiting"], {"state": "waiting", "blockers": [
            {"key": "predecessor", "action_id": "a1", "status": "NOT_TESTED"}]})
        self.assertEqual(steps["a1"]["waiting"], {"state": "waiting", "blockers": [{"key": "batch_running"}]})
        # A record for the scenario confirms nothing about this host: not "deployed", and the condition is unknown.
        self.assertEqual(steps["a2"]["facts"], {"inferred": "unknown", "deployed": "scenario_record_only", "tested": "not_run"})
        self.assertEqual([c for c in steps["a2"]["preconditions"] if c["kind"] == "target"],
                         [{"kind": "target", "detail": "scenario_record_only", "state": "unknown"}])
        self.assertEqual(chain["why"]["steps_not_passed"], ["a1", "a2"])

    def test_a_step_of_an_ended_batch_is_not_waiting(self):
        for state in ("done", "cancelled", "error"):
            with self.subTest(state=state):
                poc_store.set_job_state(self.job(f"job-{state}"), state)
                steps, _ = self.steps()
                self.assertEqual(steps["a1"]["waiting"], {"state": "not_run", "blockers": [{"key": "batch_ended", "job_state": state}]})
                self.assertEqual(steps["a2"]["waiting"], {"state": "not_run", "blockers": [
                    {"key": "batch_ended", "job_state": state}, {"key": "predecessor", "action_id": "a1", "status": "NOT_TESTED"}]})
        # With no batch at all nothing is in progress either.
        with patch.object(trace, "latest_execute_job", lambda scenario_id: None):
            self.assertEqual(self.steps()[0]["a1"]["waiting"], {"state": "not_run", "blockers": [{"key": "not_run_yet"}]})

    def test_a_host_added_to_the_plan_after_the_deployment_is_not_called_deployed(self):
        # The old deployment is still recorded as running; today's plan aims a2 at a host it never had.
        self.ir["environment_plan"]["hosts"].append({**self.ir["environment_plan"]["hosts"][-1], "id": "new_host", "name": "new_host"})
        self.ir["hosts"].append({"id": "new_host", "role": "new"})
        self.ir["actions"][1]["target_host_ref"] = "new_host"
        step = self.steps()[0]["a2"]
        self.assertNotIn(step["facts"]["deployed"], ("verified_at_run", "recorded_running"))
        self.assertFalse([c for c in step["preconditions"] if c["kind"] == "target" and c["state"] == "met"])

    def test_two_states_between_the_same_two_steps_keep_their_own_verdicts(self):
        # a1 hands a2 a credential AND a token. Only the credential has a verified hand-over.
        self.ir["relations"].append({**self.ir["relations"][0], "id": "r-token", "carried": "token"})
        job = self.job()
        first, second = self.run_in(job), self.run_in(job, "a2")
        self.state_pair(first, second)
        steps, chain = self.steps()
        self.assertFalse(chain["passes"])
        self.assertEqual([(r["carried"], r["recorded"], r["verified"]) for r in steps["a2"]["received"]],
                         [("cred", True, True), ("token", True, False)])
        self.assertEqual(chain["why"]["handovers_unverified"], [{"from_action": "a1", "to_action": "a2", "carried": "token"}])
        self.assertEqual([(c["carried"], c["state"]) for c in steps["a2"]["preconditions"] if c["kind"] == "handover"],
                         [("cred", "met"), ("token", "unmet")])
        self.assertEqual(steps["a2"]["waiting"], {"state": "done", "blockers": [{"key": "handover", "action_id": "a1", "carried": "token"}]})
        self.assertTrue(chain["why"]["complete"])

    def test_a_step_that_no_dependency_joins_is_named(self):
        # a1 -> a2 is cited, verified and in order; a3 stands alone. The chain does not pass, and it says why.
        self.ir["actions"].append({"id": "a3", "name": "Stand alone", "target_host_ref": "web"})
        job = self.job()
        first, second = self.run_in(job), self.run_in(job, "a2")
        self.state_pair(first, second)
        _, chain = self.steps()
        self.assertFalse(chain["passes"])
        self.assertEqual(chain["why"]["disconnected_steps"], ["a3"])
        self.assertEqual((chain["why"]["out_of_order"], chain["why"]["handovers_unverified"], chain["why"]["complete"]), ([], [], True))

    def test_no_dependency_is_not_reported_as_a_wrong_order(self):
        self.ir["relations"] = []
        self.plan["items"][1]["required_predecessors"] = []
        job = self.job()
        self.run_in(job)
        self.run_in(job, "a2")
        _, chain = self.steps()
        self.assertEqual((chain["order_ok"], chain["passes"]), (False, False))
        self.assertEqual((chain["why"]["dependencies"], chain["why"]["out_of_order"], chain["why"]["steps_not_passed"]), (0, [], []))
        self.assertTrue(chain["why"]["complete"])

    def test_order_is_stated_only_from_the_recorded_run_times(self):
        job = self.job()
        first, second = self.run_in(job), self.run_in(job, "a2")
        _, chain = self.steps()
        self.assertEqual(chain["why"]["out_of_order"], [])
        # A new batch in which the recorded run of a2 began before the run of a1 ended.
        self.rows["s1"].clear()
        job = self.job(JOB_B)
        self.run_in(job)
        self.run_in(job, "a2", start=0)
        _, chain = self.steps()
        self.assertEqual(chain["why"]["out_of_order"], [{"from_action": "a1", "to_action": "a2"}])
        self.assertFalse(chain["passes"])

    def test_the_reasons_always_account_for_the_verdict(self):
        """Whatever the state, a chain that did not pass has at least one reason, and a passed one has none."""
        job = self.job()
        self.assertTrue(self.steps()[1]["why"]["complete"])
        first = self.run_in(job)
        self.assertTrue(self.steps()[1]["why"]["complete"])
        second = self.run_in(job, "a2")
        self.assertTrue(self.steps()[1]["why"]["complete"])
        self.state_pair(first, second)
        chain = self.steps()[1]
        self.assertTrue(chain["passes"] and chain["why"]["complete"])

    def test_inferred_deployed_and_tested_stay_three_facts(self):
        self.ir["actions"][0]["epistemic_status"] = "inferred"
        self.records.clear()                                   # no deployment is recorded
        steps, _ = self.steps()
        self.assertEqual(steps["a1"]["facts"], {"inferred": "inferred", "deployed": "no_deployment", "tested": "not_run"})
        self.assertEqual(steps["a1"]["waiting"]["blockers"], [{"key": "no_deployment"}])
        self.assertEqual([c["state"] for c in steps["a1"]["preconditions"] if c["kind"] == "target"], ["unmet"])
        self.records.append({"id": 7, "action": "up", "state": "running", "details": {"backend": "proxmox"}})
        self.run_in(self.job())
        steps, _ = self.steps()
        # Deployed is now what the run's ownership guard saw; tested is that the payload got there. Still "inferred".
        self.assertEqual(steps["a1"]["facts"], {"inferred": "inferred", "deployed": "verified_at_run", "tested": "tested"})

    def test_a_blocked_step_says_which_predecessor_did_not_pass(self):
        self.run_in(self.job(), "a2")                          # a2 ran alone; a1 never ran in this job
        steps, _ = self.steps()
        self.assertEqual(steps["a2"]["waiting"], {"state": "blocked", "blockers": [
            {"key": "predecessor", "action_id": "a1", "status": "NOT_TESTED"}]})
        self.assertEqual([c["state"] for c in steps["a2"]["preconditions"] if c["kind"] == "predecessor"], ["unmet"])

    def test_a_passed_step_with_an_unverified_hand_over_still_shows_what_the_chain_lacks(self):
        job = self.job()
        self.run_in(job)
        self.run_in(job, "a2")
        steps, chain = self.steps()
        self.assertEqual((steps["a2"]["status"], chain["passes"]), ("PASS", False))
        # What a1 handed to a2: a credential was expected; no receipt verifies it.
        self.assertEqual(steps["a2"]["received"], [{"from_action": "a1", "carried": "cred", "recorded": True,
                                                    "verified": False, "has_evidence": False}])
        self.assertTrue(chain["why"]["complete"])
        self.assertEqual(steps["a2"]["waiting"], {"state": "done", "blockers": [
            {"key": "handover", "action_id": "a1", "carried": "cred"}]})
        self.assertEqual(chain["why"]["handovers_unverified"], [{"from_action": "a1", "to_action": "a2", "carried": "cred"}])
        self.assertEqual((chain["why"]["steps_not_passed"], chain["why"]["dependencies"]), ([], 1))

    def test_a_verified_hand_over_is_what_makes_the_chain_pass(self):
        job = self.job()
        first, second = self.run_in(job), self.run_in(job, "a2")
        self.state_pair(first, second)
        steps, chain = self.steps()
        self.assertTrue(chain["passes"])
        self.assertEqual((steps["a2"]["received"][0]["verified"], steps["a2"]["received"][0]["has_evidence"]), (True, True))
        self.assertEqual(steps["a2"]["waiting"], {"state": "done", "blockers": []})
        self.assertEqual(chain["why"], {
            "steps_not_passed": [], "unknown_step_dependencies": [], "uncited_dependencies": [], "cyclic_steps": [],
            "disconnected_steps": [], "undeclared_predecessors": [], "out_of_order": [], "no_state_declared": [],
            "handovers_unverified": [], "no_steps": False, "duplicate_step_ids": False, "dependencies": 1, "complete": True})

    def test_an_uncited_dependency_is_named_as_the_reason(self):
        self.ir["relations"][0]["evidence_refs"] = []          # the dependency cites no quote
        job = self.job()
        self.run_in(job)
        self.run_in(job, "a2")
        steps, chain = self.steps()
        self.assertEqual(chain["why"]["uncited_dependencies"], [{"from_action": "a1", "to_action": "a2"}])
        self.assertEqual((chain["why"]["handovers_unverified"], chain["why"]["no_state_declared"]), ([], []))
        self.assertEqual(steps["a2"]["received"][0], {"from_action": "a1", "carried": "cred", "recorded": False,
                                                      "verified": False, "has_evidence": False})
        self.assertFalse(chain["passes"])

    def test_failed_and_not_runnable_steps_say_so(self):
        self.run_in(self.job(), status="FAIL")
        self.plan["items"][1].update(strategy="not_executable", not_executable_reason="no image")
        steps, _ = self.steps()
        self.assertEqual(steps["a1"]["waiting"], {"state": "failed", "blockers": [{"key": "no_effect"}]})
        # The plan row gives the specific reason, so the standing repeats no generic sentence.
        self.assertEqual(steps["a2"]["waiting"], {"state": "not_runnable", "blockers": []})
        self.plan["items"][1].update(strategy="config_check")
        self.assertEqual(self.steps()[0]["a2"]["waiting"]["blockers"], [{"key": "validation_only"}])


class ReadOnlyTests(TraceFixture):
    def snapshot_db(self):
        poc_store.init()
        db = poc_store._conn()
        try:
            tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            return {t: [tuple(r) for r in db.execute(f"SELECT * FROM {t}")] for t in tables}  # noqa: S608
        finally:
            db.close()

    def test_the_trace_carries_the_chain_verdict_of_its_own_read(self):
        """Third review: a page takes the chain header and the rows from one read, never from two batches."""
        runs = [self.run_in(self.job()), self.run_in(JOB_A, "a2")]
        built = trace.build_trace("s1")
        chain = self.validate(runs)
        self.assertEqual({key: built["chain"][key] for key in ("passes", "objective_reached", "order_ok", "transfers")},
                         {key: chain[key] for key in ("passes", "objective_reached", "order_ok", "transfers")})
        self.assertEqual([step["status"] for step in built["steps"]], [p["status"] for p in chain["per_action"]])
        self.assertEqual(built["job"]["id"], JOB_A)

    def test_a_cold_read_creates_no_database(self):
        """Re-review P2: before anything is stored, a GET answers "nothing" and makes no file."""
        self.assertFalse((self.root / "poc.db").exists())
        with patch("app.validator.runner.get_latest_report", return_value=None):
            self.assertIsNone(self.step()["poc"])
            service.report("s1")
        self.assertEqual(poc_runner.execution_status("s1")["job_state"], "idle")
        self.assertIsNone(poc_store.get_plan("s1"))
        self.assertFalse((self.root / "poc.db").exists())

    def test_a_cold_read_creates_no_file_at_all(self):
        """Third review: with the real deployment-record reader too, a GET makes nothing on disk."""
        patch.stopall()
        self.addCleanup(patch.stopall)
        with tempfile.TemporaryDirectory() as tmp, patch("app.config.DATA_DIR", Path(tmp)), \
                patch("app.poc.store._DB", Path(tmp) / "poc.db"), \
                patch("app.store.get", return_value=self.ir):
            trace.build_trace("s1")
            service.report("s1")
            poc_runner.execution_status("s1")
            with self.assertRaises(KeyError):
                trace.read_evidence("s1", "a1", 0, "0" * 32, "0" * 64)
            self.assertEqual(sorted(p.name for p in Path(tmp).rglob("*")), [])

    def test_get_reads_do_not_write(self):
        """Review 11: no plan row appears, and no stored row or timestamp changes."""
        self.run_in(self.job())
        before = self.snapshot_db()
        self.assertIsNone(poc_store.get_plan("s1"))
        with patch("app.validator.runner.get_latest_report", return_value=None):
            for _ in range(2):
                poc = self.step()["poc"]
                self.read(poc)
                service.report("s1")
        self.assertIsNone(poc_store.get_plan("s1"))
        self.assertEqual(self.snapshot_db(), before)

    def test_plan_is_computed_from_the_one_ir_it_is_given(self):
        ir = copy.deepcopy(self.ir)
        self.addCleanup(patch.stopall)
        patch.stopall()  # the real build_plan, with a store that must not be read
        with patch("app.store.get", side_effect=AssertionError("build_plan must not read the store")), \
                patch("app.poc.store.save_plan", side_effect=AssertionError("build_plan must not save")):
            built = service.build_plan("s1", ir)
        self.assertEqual([item["action_id"] for item in built["items"]], ["a1", "a2"])


@pytest.mark.real_access
class AccessTests(TraceFixture):
    def setUp(self):
        super().setUp()
        from app.main import app

        self.client = TestClient(app)
        store_auth.create_user("teach", "teach-pass", "instructor")
        self.student_id = store_auth.create_user("alice", "alice-pass", "student")["id"]
        self.run_in(self.job())
        self.poc = self.step()["poc"]
        self.trace_url = "/api/poc/s1/trace"
        self.evidence_url = (f"/api/poc/s1/trace/evidence?action_id=a1&index=0&run_id={self.poc['run_id']}"
                             f"&sha256={self.poc['evidence'][0]['sha256']}")

    def login(self, username, password):
        r = self.client.post("/api/auth/login", json={"username": username, "password": password})
        self.assertEqual(r.status_code, 200, r.text)
        return {"Authorization": f"Bearer {r.json()['token']}"}

    def test_anonymous_callers_are_refused(self):
        """Review 01."""
        for url in (self.trace_url, self.evidence_url):
            self.assertEqual(self.client.get(url).status_code, 401, url)
            self.assertEqual(self.client.get(url, headers={"Authorization": "Bearer nope"}).status_code, 401, url)

    def test_students_are_refused_assigned_or_not(self):
        headers = self.login("alice", "alice-pass")
        for url in (self.trace_url, self.evidence_url):
            self.assertEqual(self.client.get(url, headers=headers).status_code, 403, url)
        with patch("app.store.get", side_effect=lambda sid: self.irs.get(sid)):
            store_auth.assign(self.student_id, "s1")
        for url in (self.trace_url, self.evidence_url):
            response = self.client.get(url, headers=headers)
            self.assertEqual(response.status_code, 403, url)
            self.assertNotIn("QA-A", response.text)
            self.assertNotIn(self.proof["expected_marker"], response.text)

    PREFIXES = ("/api/poc/", "/api/validate/", "/api/scenario/", "/api/planning/", "/api/ingest/", "/api/iac/",
                "/api/deploy/")
    # The one route a student may call, and only for an assigned scenario.
    STUDENT_READ = ("GET", "/api/scenario/{scenario_id}")

    def routes(self):
        from app.main import app

        found = sorted((method.upper(), path) for path, methods in app.openapi()["paths"].items()
                       if path.startswith(self.PREFIXES) for method in methods)
        fill = lambda path: re.sub(r"\{[^}]+\}", "x", path.replace("{scenario_id}", "s1"))
        return [(method, template, fill(template)) for method, template in found]

    def test_every_scenario_work_route_refuses_anonymous_callers_and_students(self):
        """Reviews 2 and 3 P0: quotes, output and evidence must not leave through a neighbouring route.

        The list is read from the app, so a new route under these prefixes is covered the day it is added.
        """
        routes = self.routes()
        self.assertGreater(len(routes), 40)
        for prefix in self.PREFIXES:
            self.assertTrue(any(url.startswith(prefix) for _, _, url in routes), prefix)
        student = self.login("alice", "alice-pass")
        secrets = ("QA-A", self.proof["expected_marker"], "poc-runs/", "validation-runs/", "evidence", "flag_placement")
        must_not_run = AssertionError("a refused caller must not reach the route body")
        with patch("app.deploy.manager.do_up", side_effect=must_not_run), \
                patch("app.deploy.manager.do_down", side_effect=must_not_run), \
                patch("app.deploy.manager.do_reset", side_effect=must_not_run, create=True), \
                patch("app.deploy.manager.records", side_effect=must_not_run), \
                patch("app.poc.service.plan", side_effect=must_not_run), \
                patch("app.poc.service.execute", side_effect=must_not_run), \
                patch("app.validator.runner.run", side_effect=must_not_run), \
                patch("app.store.update", side_effect=must_not_run), \
                patch("app.store.create", side_effect=must_not_run), \
                patch("app.store.delete", side_effect=must_not_run, create=True):
            for method, template, url in (*routes, ("GET", "evidence", self.evidence_url)):
                for who, headers, expected in (("anonymous", {}, 401), ("bad token", {"Authorization": "Bearer x"}, 401),
                                               ("unassigned student", student, 403)):
                    response = self.client.request(method, url, headers=headers)
                    self.assertEqual(response.status_code, expected, f"{who} {method} {template}")
                    self.assertFalse([w for w in secrets if w in response.text], f"{who} {method} {template}")
            with patch("app.store.get", side_effect=lambda sid: self.irs.get(sid)):
                store_auth.assign(self.student_id, "s1")   # an assigned student is still a student
            for method, template, url in (*routes, ("GET", "evidence", self.evidence_url)):
                response = self.client.request(method, url, headers=student)
                expected = 200 if (method, template) == self.STUDENT_READ else 403
                self.assertEqual(response.status_code, expected, f"assigned student {method} {template}")
                self.assertFalse([w for w in secrets if w in response.text], f"assigned student {method} {template}")

    def test_deploy_routes_keep_their_own_gates_for_an_instructor(self):
        """Fourth review P0: the role is checked first; test_approved and topology approval still apply after it."""
        headers = self.login("teach", "teach-pass")
        with patch("app.deploy.manager.do_down", return_value={"ok": True, "state": "stopped"}) as down, \
                patch("app.deploy.manager.do_up", side_effect=AssertionError("up must wait for the approval gates")):
            self.assertEqual(self.client.post("/api/deploy/s1/down").status_code, 401)
            self.assertEqual(self.client.post("/api/deploy/s1/down", headers=self.login("alice", "alice-pass")).status_code, 403)
            down.assert_not_called()
            self.assertEqual(self.client.post("/api/deploy/s1/down", headers=headers).status_code, 200)
            down.assert_called_once()
            # An instructor without an approved topology is still refused by the operation's own gate.
            refused = self.client.post("/api/deploy/s1/up", headers=headers, json={"test_approved": False})
            self.assertIn(refused.status_code, (400, 403, 409, 422))

    def test_deploy_events_socket_needs_an_instructor_session(self):
        """Fourth review P0: the WebSocket has the same role rule, by header or by the subprotocol offer."""
        from starlette.websockets import WebSocketDisconnect

        url = "/api/deploy/s1/events"
        teacher = self.login("teach", "teach-pass")["Authorization"].split()[1]
        student = self.login("alice", "alice-pass")["Authorization"].split()[1]
        with patch("app.store.get", side_effect=lambda sid: self.irs.get(sid)):
            store_auth.assign(self.student_id, "s1")
        for name, kwargs in (("anonymous", {}), ("bad token", {"headers": {"Authorization": "Bearer nope"}}),
                             ("student header", {"headers": {"Authorization": f"Bearer {student}"}}),
                             ("student subprotocol", {"subprotocols": ["cr-session", student]}),
                             ("wrong subprotocol", {"subprotocols": ["other", teacher]})):
            with self.assertRaises(WebSocketDisconnect, msg=name) as refused:
                with self.client.websocket_connect(url, **kwargs):
                    pass
            self.assertEqual(refused.exception.code, 1008, name)
        with self.client.websocket_connect(url, headers={"Authorization": f"Bearer {teacher}"}) as socket:
            self.assertEqual(socket.receive_json()["type"], "replay")
        # A browser offers the session as a subprotocol and must get that subprotocol back.
        with self.client.websocket_connect(url, subprotocols=["cr-session", teacher]) as socket:
            self.assertEqual(socket.accepted_subprotocol, "cr-session")
            self.assertEqual(socket.receive_json()["type"], "replay")

    def _publish(self):
        from app.deploy import events

        with events.run("s1", "up", "local-docker") as finish:
            finish({"ok": True, "state": "running"})

    def test_logout_closes_the_event_socket_and_no_later_event_is_sent(self):
        """Fifth review P1: a socket must not outlive the session it was opened with."""
        from starlette.websockets import WebSocketDisconnect
        from app.deploy import events

        headers = self.login("teach", "teach-pass")
        token = headers["Authorization"].split()[1]
        with self.client.websocket_connect("/api/deploy/s1/events", subprotocols=["cr-session", token]) as socket:
            self.assertEqual(socket.receive_json()["type"], "replay")
            self._publish()                                   # while the session stands, events arrive
            self.assertEqual(socket.receive_json()["type"], "run_started")
            while socket.receive_json()["type"] != "run_finished":
                pass
            self.assertEqual(self.client.post("/api/auth/logout", headers=headers).status_code, 200)
            self.assertEqual(self.client.get("/api/deploy/s1/records", headers=headers).status_code, 401)
            self._publish()                                   # a new run after the logout
            with self.assertRaises(WebSocketDisconnect) as closed:
                socket.receive_json()                         # the next thing the socket gets is the close
            self.assertEqual(closed.exception.code, 1008)
        self.assertEqual((events._subscribers, events._sockets), ({}, {}))

    def test_a_session_that_ends_without_a_logout_also_stops_the_event_socket(self):
        """Expiry or deletion has no hook: the socket checks its session before each event it sends."""
        from starlette.websockets import WebSocketDisconnect

        token = self.login("teach", "teach-pass")["Authorization"].split()[1]
        with self.client.websocket_connect("/api/deploy/s1/events", headers={"Authorization": f"Bearer {token}"}) as socket:
            self.assertEqual(socket.receive_json()["type"], "replay")
            store_auth.delete_session(token)                  # no logout route, no revoke call
            self._publish()
            with self.assertRaises(WebSocketDisconnect) as closed:
                socket.receive_json()                         # run_started is NOT delivered
            self.assertEqual(closed.exception.code, 1008)

    def test_a_session_that_ends_before_the_replay_gets_no_replay(self):
        """Sixth review A: the handshake passed, the session ended, and the stored events must not be replayed."""
        from starlette.websockets import WebSocketDisconnect
        from app.deploy import events

        self._publish()                                       # four events are waiting to be replayed
        token = self.login("teach", "teach-pass")["Authorization"].split()[1]
        real = events.subscribe

        def session_ends_after_the_handshake(scenario_id, session=None):
            subscribed = real(scenario_id, session)
            store_auth.delete_session(token)
            return subscribed

        with patch("app.deploy.events.subscribe", side_effect=session_ends_after_the_handshake):
            with self.client.websocket_connect("/api/deploy/s1/events", subprotocols=["cr-session", token]) as socket:
                with self.assertRaises(WebSocketDisconnect) as closed:
                    socket.receive_json()                     # not the replay: the close
                self.assertEqual(closed.exception.code, 1008)
        self.assertEqual((events._subscribers, events._sockets), ({}, {}))

    def test_a_logout_ends_a_send_that_is_in_flight_and_nothing_arrives_after_it(self):
        """Round 2 review P1: a send that is stuck must not complete after the logout has answered.

        The send of run_started is held open. The logout must not wait for it and then let it
        through: it marks the socket revoked, cancels the sender in the middle of that send, and
        answers only once the sender has ended. The client then sees the close, never the event.
        """
        import asyncio
        from starlette.websockets import WebSocket, WebSocketDisconnect
        from app.deploy import events

        headers = self.login("teach", "teach-pass")
        token = headers["Authorization"].split()[1]
        real_send, held = WebSocket.send_json, threading.Event()

        async def slow_send(socket, data, mode="text"):
            if isinstance(data, dict) and data.get("type") == "run_started":
                held.set()
                await asyncio.sleep(3)          # the send is in flight for longer than the test runs
            await real_send(socket, data, mode)

        with patch.object(WebSocket, "send_json", slow_send):
            with self.client.websocket_connect("/api/deploy/s1/events", subprotocols=["cr-session", token]) as socket:
                self.assertEqual(socket.receive_json()["type"], "replay")
                self._publish()
                self.assertTrue(held.wait(5))    # the sender is now inside the send of run_started
                began = time.monotonic()
                self.assertEqual(self.client.post("/api/auth/logout", headers=headers).status_code, 200)
                self.assertLess(time.monotonic() - began, 2.5)    # it did not sit out the stuck send
                # When the logout has answered, the socket is already ended on the server ...
                self.assertEqual((events._subscribers, events._sockets), ({}, {}))
                # ... and the client gets the close, not run_started and nothing after it.
                with self.assertRaises(WebSocketDisconnect) as closed:
                    socket.receive_json()
                self.assertEqual(closed.exception.code, 1008)

    def test_a_send_that_cannot_be_cancelled_still_delivers_nothing_after_a_logout(self):
        """Second Round 2 review P1: the held send is shielded from cancellation and outlives the revoke wait.

        The logout must still answer promptly, and when the held send finally goes on, the
        socket's gate to the transport must refuse the frame: the client never sees run_started.
        """
        import anyio
        from starlette.websockets import WebSocket, WebSocketDisconnect
        from app.deploy import events

        headers = self.login("teach", "teach-pass")
        token = headers["Authorization"].split()[1]
        real_send, held, released = WebSocket.send_json, threading.Event(), threading.Event()

        async def uncancellable_send(socket, data, mode="text"):
            if isinstance(data, dict) and data.get("type") == "run_started":
                held.set()
                with anyio.CancelScope(shield=True):          # a cancel cannot reach this wait
                    while not released.is_set():
                        await anyio.sleep(0.02)
            await real_send(socket, data, mode)               # only now is the frame handed over

        with patch.object(WebSocket, "send_json", uncancellable_send), patch.object(events, "REVOKE_CONFIRM_SECONDS", 0.3):
            with self.client.websocket_connect("/api/deploy/s1/events", subprotocols=["cr-session", token]) as socket:
                self.assertEqual(socket.receive_json()["type"], "replay")
                self._publish()
                self.assertTrue(held.wait(5))
                began = time.monotonic()
                self.assertEqual(self.client.post("/api/auth/logout", headers=headers).status_code, 200)
                self.assertLess(time.monotonic() - began, 2.0)     # no long wait that ends in 200
                self.assertEqual(events._subscribers, {})           # the subscription is gone already
                released.set()                                      # the held send goes on AFTER the logout answered
                with self.assertRaises(WebSocketDisconnect) as closed:
                    socket.receive_json()                           # the close; run_started was refused at the gate
                self.assertEqual(closed.exception.code, 1008)

    def test_a_revoke_cuts_the_socket_off_before_it_waits(self):
        """A revoked socket is off the subscriber list at once: an event published during the revoke never reaches it."""
        from starlette.websockets import WebSocketDisconnect
        from app.deploy import events

        headers = self.login("teach", "teach-pass")
        token = headers["Authorization"].split()[1]
        with self.client.websocket_connect("/api/deploy/s1/events", subprotocols=["cr-session", token]) as socket:
            socket.receive_json()
            store_auth.delete_session(token)
            self.assertEqual(events.revoke_session(token), 1)
            self.assertEqual(events._subscribers, {})
            self._publish()                                   # after the revoke: nobody is subscribed
            with self.assertRaises(WebSocketDisconnect) as closed:
                socket.receive_json()
            self.assertEqual(closed.exception.code, 1008)

    def test_an_idle_socket_is_closed_when_its_session_expires(self):
        """Sixth review B: no event is needed for an expired session to lose its socket."""
        from starlette.websockets import WebSocketDisconnect
        from app.deploy import events

        token = self.login("teach", "teach-pass")["Authorization"].split()[1]
        with patch.object(events, "SESSION_CHECK_SECONDS", 0.05):
            with self.client.websocket_connect("/api/deploy/s1/events", headers={"Authorization": f"Bearer {token}"}) as socket:
                socket.receive_json()
                with store_auth._LOCK, store_auth._conn() as c:   # the session expires; nobody logs out
                    c.execute("UPDATE sessions SET expires_at=? WHERE token=?", (time.time() - 1, token))
                with self.assertRaises(WebSocketDisconnect) as closed:
                    socket.receive_json()                     # no event was published
                self.assertEqual(closed.exception.code, 1008)
        self.assertEqual((events._subscribers, events._sockets), ({}, {}))

    def test_one_logout_leaves_another_instructors_socket_open(self):
        store_auth.create_user("teach2", "teach2-pass", "instructor")
        first, second = self.login("teach", "teach-pass"), self.login("teach2", "teach2-pass")
        with self.client.websocket_connect("/api/deploy/s1/events", headers=second) as socket:
            socket.receive_json()
            self.assertEqual(self.client.post("/api/auth/logout", headers=first).status_code, 200)
            self._publish()
            self.assertEqual(socket.receive_json()["type"], "run_started")

    def test_the_student_lab_routes_do_not_go_through_the_instructor_routes(self):
        """The student flow is /api/student (provisioning). A student session works there and nowhere above."""
        student = self.login("alice", "alice-pass")
        self.assertEqual(self.client.get("/api/student/lab", headers=student).status_code, 200)
        self.assertEqual(self.client.get("/api/student/lab").status_code, 401)
        self.assertEqual(self.client.get("/api/student/lab", headers=self.login("teach", "teach-pass")).status_code, 403)

    def test_scenario_read_is_filtered_by_role(self):
        """Third review P0: the full scenario, with its quotes, is the instructor's."""
        url = "/api/scenario/s1"
        self.ir.update(id="s1", name="QA scenario")
        self.ir["environment_plan"]["objectives"] = [{"id": "o1", "flag_placement": {"host": "db"}}]
        with patch("app.store.get_source", return_value=None):
            full = self.client.get(url, headers=self.login("teach", "teach-pass"))
        self.assertEqual((full.status_code, full.headers["cache-control"]), (200, "no-store"))
        self.assertEqual(full.json()["evidence"][0]["quote"], "QA-A")
        self.assertEqual(self.client.get(url).status_code, 401)
        student = self.login("alice", "alice-pass")
        self.assertEqual(self.client.get(url, headers=student).status_code, 403)
        with patch("app.store.get", side_effect=lambda sid: self.irs.get(sid)):
            store_auth.assign(self.student_id, "s1")
        seen = self.client.get(url, headers=student)
        self.assertEqual((seen.status_code, seen.headers["cache-control"]), (200, "no-store"))
        # Exactly the student view: which scenario it is. No quotes, steps, hosts, plan or flag placement.
        self.assertEqual(seen.json(), {"id": "s1", "name": self.ir.get("name"), "view": "student"})
        self.assertEqual(self.client.get("/api/scenario/s2", headers=student).status_code, 403)

    def test_the_export_file_itself_is_not_cached(self):
        """Third review P2: the ZIP is a FileResponse and must carry the header itself."""
        bundle = self.root / "bundle.zip"
        bundle.write_bytes(b"PK\x05\x06" + b"\0" * 18)
        with patch("app.poc.export.latest_bundle", return_value=bundle):
            response = self.client.get("/api/poc/s1/export/download", headers=self.login("teach", "teach-pass"))
        self.assertEqual((response.status_code, response.headers["cache-control"]), (200, "no-store"))
        self.assertEqual(response.content, bundle.read_bytes())

    def test_run_status_carries_no_output_quotes_or_file_locations(self):
        headers = self.login("teach", "teach-pass")
        status = self.client.get("/api/poc/s1/execute/status", headers=headers)
        self.assertEqual((status.status_code, status.headers["cache-control"]), (200, "no-store"))
        poc_store.save_run("s1", self.rows["s1"][0])  # the status route reads the store itself
        body = self.client.get("/api/poc/s1/execute/status", headers=headers).json()
        self.assertEqual(body["per_action"][0]["action_id"], "a1")
        tail = json.loads(body["logs_tail"])
        self.assertEqual(sorted(tail), ["action_id", "context", "status"])
        self.assertEqual(sorted(tail["context"]), ["job_id", "run_id"])
        for word in ("QA-A", self.proof["expected_marker"], "poc-runs/", "snapshot", "output"):
            self.assertNotIn(word, json.dumps(body))

    def test_instructor_reads_reports_uncached(self):
        headers = self.login("teach", "teach-pass")
        with patch("app.validator.runner.get_latest_report", return_value={"levels": {}, "checks": []}):
            for url in ("/api/poc/s1/report", "/api/validate/s1/report"):
                response = self.client.get(url, headers=headers)
                self.assertEqual((response.status_code, response.headers["cache-control"]), (200, "no-store"), url)

    def test_instructor_reads_and_the_response_is_not_cached(self):
        headers = self.login("teach", "teach-pass")
        traced = self.client.get(self.trace_url, headers=headers)
        self.assertEqual((traced.status_code, traced.headers["cache-control"]), (200, "no-store"))
        self.assertEqual(traced.json()["steps"][0]["poc"]["run_id"], self.poc["run_id"])
        shown = self.client.get(self.evidence_url, headers=headers)
        self.assertEqual((shown.status_code, shown.headers["cache-control"]), (200, "no-store"))
        self.assertEqual(shown.json()["text"], self.proof["expected_marker"])
        self.assertEqual(self.client.get("/api/poc/unknown/trace", headers=headers).status_code, 404)

    def test_stale_and_unavailable_evidence_are_distinct_conflicts(self):
        headers = self.login("teach", "teach-pass")
        self.run_in(self.job(JOB_B))
        stale = self.client.get(self.evidence_url, headers=headers)
        self.assertEqual((stale.status_code, stale.json()["detail"]["code"]), (409, "stale"))
        now = self.step()["poc"]
        (self.root / self.rows["s1"][-1]["evidence"][0]["path"]).unlink()
        gone = self.client.get(f"/api/poc/s1/trace/evidence?action_id=a1&index=1&run_id={now['run_id']}"
                               f"&sha256={now['evidence'][1]['sha256']}", headers=headers)
        self.assertEqual(gone.status_code, 404)  # the run is no longer verifiable, so nothing is selected


if __name__ == "__main__":
    unittest.main()
