"""A machine-filled answer must stay marked as one, and must not outlive a person's decision."""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api"))

from cr_contracts import iter_errors  # noqa: E402
from test_supplement_writeback import Harness as Base  # noqa: E402

from app.planner.dependencies import plan_dependencies  # noqa: E402
from app.planner.reproducibility import _chooser  # noqa: E402
from app.planner.topology import build_environment_plan  # noqa: E402
from app.scenario.graph import mark_entity_field_edits  # noqa: E402

OS = "missing-hosts-h1-os"


class Harness(Base):
    def post(self, item_id, text, origin=None, status="substitute_chosen"):
        body = {"text": text, "targets_missing_item": item_id, "status": status}
        return self.client.post("/api/ingest/scn_t/supplement", json={**body, **({"origin": origin} if origin else {})})

    def fill(self, item_id, text, status="substitute_chosen"):
        response = self.post(item_id, text, "machine", status)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def reopen(self, item_id):
        return self.client.post(f"/api/ingest/scn_t/supplement/{item_id}/reopen")


class Persistence(Harness):
    def test_machine_origin_is_stored_on_the_supplement_the_item_and_the_field(self):
        ir = self.fill(OS, "Windows Server")
        self.assertEqual(ir["supplements"][-1]["origin"], "machine")
        item = self.item(ir, OS)
        self.assertEqual((item["status"], item["resolution_origin"]), ("substitute_chosen", "machine"))
        self.assertEqual(ir["hosts"][0]["field_origins"], {"os": "machine"})
        self.assertEqual(iter_errors("scenario-ir", ir), [])

    def test_origin_defaults_to_user(self):
        ir = self.answer(OS, "Windows Server 2019")
        self.assertEqual(ir["supplements"][-1]["origin"], "user")
        self.assertEqual(self.item(ir, OS)["resolution_origin"], "user")
        self.assertNotIn("field_origins", ir["hosts"][0])

    def test_a_machine_filled_unknown_is_marked_too(self):
        ir = self.fill(OS, "note", status="accepted_unknown")
        self.assertEqual((self.item(ir, OS)["status"], self.item(ir, OS)["resolution_origin"]), ("accepted_unknown", "machine"))

    def test_invalid_origin_is_rejected_by_the_request_and_the_contract(self):
        self.assertEqual(self.post(OS, "x", "robot").status_code, 422)
        good = self.fill(OS, "Windows Server")
        for change in (lambda ir: ir["supplements"][-1].update(origin="robot"),
                       lambda ir: self.item(ir, OS).update(resolution_origin="robot"),
                       lambda ir: ir["hosts"][0].update(field_origins={"os": "robot"})):
            bad = copy.deepcopy(good)
            change(bad)
            self.assertTrue(iter_errors("scenario-ir", bad))

    def test_machine_answer_needs_a_target(self):
        response = self.client.post("/api/ingest/scn_t/supplement", json={"text": "x", "origin": "machine"})
        self.assertEqual(response.status_code, 422)


class Override(Harness):
    def test_a_person_can_replace_a_machine_answer_and_it_becomes_theirs(self):
        self.fill(OS, "Windows Server")
        ir = self.answer(OS, "Ubuntu 22.04")
        self.assertEqual(ir["hosts"][0]["os"], "Ubuntu 22.04")
        self.assertNotIn("field_origins", ir["hosts"][0])
        item = self.item(ir, OS)
        self.assertEqual((item["resolution"], item["resolution_origin"]), ("Ubuntu 22.04", "user"))
        self.assertNotIn("machine_replaced", item)
        self.assertEqual([s.get("superseded") for s in ir["supplements"]], [True, None])

    def test_confirming_the_same_value_makes_it_the_persons(self):
        self.fill(OS, "Windows Server")
        ir = self.answer(OS, "Windows Server")
        self.assertEqual(self.item(ir, OS)["resolution_origin"], "user")
        self.assertNotIn("field_origins", ir["hosts"][0])

    def test_choosing_unknown_removes_the_machine_value_from_the_scenario(self):
        self.fill(OS, "Windows Server")
        ir = self.answer(OS, "nobody knows", status="accepted_unknown")
        self.assertNotIn("os", ir["hosts"][0])
        self.assertNotIn("field_sources", ir["hosts"][0])

    def test_a_machine_answer_never_replaces_a_persons(self):
        self.answer(OS, "Ubuntu 22.04")
        self.assertEqual(self.post(OS, "Windows Server", "machine").status_code, 409)
        self.assertEqual(self.state["scn_t"]["hosts"][0]["os"], "Ubuntu 22.04")

    def test_reopen_restores_what_the_field_held_before(self):
        self.state["scn_t"]["hosts"][0]["os"] = "Windows"  # a guess of the analysis, so the question is open
        self.fill(OS, "Linux Server")
        response = self.reopen(OS)
        self.assertEqual(response.status_code, 200, response.text)
        ir = response.json()
        self.assertEqual(ir["hosts"][0]["os"], "Windows")
        self.assertNotIn("field_origins", ir["hosts"][0])
        item = self.item(ir, OS)
        self.assertEqual(item["status"], "open")
        self.assertNotIn("resolution", item)

    def test_filling_twice_still_restores_the_original_value(self):
        self.state["scn_t"]["hosts"][0]["os"] = "Windows"
        self.fill(OS, "Linux Server")
        self.fill(OS, "Windows Server")
        self.assertEqual(self.reopen(OS).json()["hosts"][0]["os"], "Windows")

    def test_a_persons_answer_cannot_be_reopened_here(self):
        self.answer(OS, "Ubuntu 22.04")
        self.assertEqual(self.reopen(OS).status_code, 409)
        self.assertEqual(self.reopen("nope").status_code, 404)

    def test_configuration_answer_is_undone_with_its_side_effect(self):
        ir = self.state["scn_t"]
        ir["missing_items"].append({"id": "cfg", "field": "f", "category": "dependency", "reason": "r", "status": "open",
                                    "target": {"collection": "services", "id": "s1", "field": "configuration"}})
        filled = self.fill("cfg", "不啟用此服務")
        self.assertIs(filled["services"][0]["lab_enabled"], False)
        self.assertEqual(filled["services"][0]["field_origins"], {"configuration": "machine", "lab_enabled": "machine"})
        self.assertEqual(_chooser(filled["services"][0], "lab_enabled"), "an automatic fill")
        service = self.reopen("cfg").json()["services"][0]
        self.assertFalse({"lab_enabled", "configuration", "field_origins"} & set(service))


class ScenarioEdit(Harness):
    def test_editing_the_field_makes_it_the_persons_and_reopen_keeps_it(self):
        current = self.fill(OS, "Windows Server")
        edited = copy.deepcopy(current)
        edited["hosts"][0]["os"] = "Debian 12"
        mark_entity_field_edits(edited, current)
        self.assertNotIn("field_origins", edited["hosts"][0])
        self.state["scn_t"] = edited
        self.assertEqual(self.reopen(OS).json()["hosts"][0]["os"], "Debian 12")

    def test_an_edit_cannot_drop_or_add_the_mark(self):
        current = self.fill(OS, "Windows Server")
        edited = copy.deepcopy(current)
        edited["hosts"][0].pop("field_origins")
        edited["services"][0]["field_origins"] = {"name": "machine"}
        mark_entity_field_edits(edited, current)
        self.assertEqual(edited["hosts"][0]["field_origins"], {"os": "machine"})
        self.assertNotIn("field_origins", edited["services"][0])


class Planning(Harness):
    """Origin is carried through planning, and planning forgets an answer that was replaced."""

    def substitute_question(self):
        ir = self.state["scn_t"]
        ir["services"] = [{"id": "s1", "name": "Acme Portal", "host_ref": "h1", "epistemic_status": "supported",
                           "source": "llm", "evidence_refs": []}]
        ir["missing_items"] = []
        self.state["scn_t"] = plan_dependencies(ir)
        return next(e["id"] for e in self.state["scn_t"]["missing_items"] if e.get("service_ref") == "s1")

    def plan(self):
        self.state["scn_t"] = plan_dependencies(self.state["scn_t"])
        return self.state["scn_t"]

    def test_machine_substitute_is_marked_through_to_the_environment_plan(self):
        question = self.substitute_question()
        self.fill(question, "nginx")
        for _ in range(2):  # stable over a second run
            ir = self.plan()
            service = next(s for s in ir["services"] if s["id"] == "s1")
            self.assertEqual(service["catalogue_component"], "oss-nginx")
            self.assertEqual(service["field_origins"], {"catalogue_component": "machine"})
            self.assertEqual(self.item(ir, question)["resolution_origin"], "machine")
        self.assertTrue(any("automatic fill" in str(e.get("resolution")) for e in ir["missing_items"]))
        host = next(h for h in build_environment_plan(ir)["hosts"] if h["id"] == "h1")
        self.assertEqual((host["substitute_basis"], host["substitute_origin"]), ("user_chosen", "machine"))
        self.assertEqual(iter_errors("scenario-ir", ir), [])

    def test_a_person_replacing_a_machine_substitute_clears_the_mark(self):
        question = self.substitute_question()
        self.fill(question, "nginx")
        self.plan()
        self.answer(question, "redis", status="substitute_chosen")
        ir = self.plan()
        service = next(s for s in ir["services"] if s["id"] == "s1")
        self.assertEqual(service["catalogue_component"], "oss-redis")
        self.assertNotIn("field_origins", service)
        host = next(h for h in build_environment_plan(ir)["hosts"] if h["id"] == "h1")
        self.assertNotIn("substitute_origin", host)

    def test_reopened_machine_substitute_is_no_longer_planned(self):
        question = self.substitute_question()
        self.fill(question, "nginx")
        self.plan()
        self.assertEqual(self.reopen(question).status_code, 200)
        ir = self.plan()
        service = next(s for s in ir["services"] if s["id"] == "s1")
        self.assertNotIn("catalogue_component", service)
        self.assertEqual(self.item(ir, question)["status"], "open")

    def test_inventory_override_is_a_persons_decision(self):
        question = self.substitute_question()
        self.fill(question, "nginx")
        ir = self.plan()
        next(s for s in ir["services"] if s["id"] == "s1")["inventory_override"] = {
            "action": "replace", "component_id": "oss-redis", "at": "2026-01-01T00:00:00+00:00"}
        service = next(s for s in self.plan()["services"] if s["id"] == "s1")
        self.assertEqual(service["catalogue_component"], "oss-redis")
        self.assertNotIn("field_origins", service)

    def test_services_named_in_a_machine_answer_are_marked_and_go_away_when_it_is_replaced(self):
        item = "missing-hosts-h1-network"
        self.fill(item, "host h1 runs redis on TCP/6379")
        ir = self.plan()
        redis = [s for s in ir["services"] if s.get("catalogue_component") == "oss-redis"]
        self.assertEqual([s.get("origin") for s in redis], ["machine"])
        self.answer(item, "internal segment")
        self.assertFalse([s for s in self.plan()["services"] if s.get("catalogue_component") == "oss-redis"])


if __name__ == "__main__":
    unittest.main()
