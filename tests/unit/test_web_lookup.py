"""Web lookups for gaps: only cited values, marked "web" everywhere, and nothing when switched off. No network."""
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api"))

from cr_contracts import iter_errors  # noqa: E402
from test_supplement_writeback import make_ir  # noqa: E402

from app import config, store  # noqa: E402
from app.cti import web_lookup  # noqa: E402
from app.cti.missing import refresh_missing_items  # noqa: E402
from app.llm import budget, client  # noqa: E402
from app.main import app  # noqa: E402
from app.planner.dependencies import plan_dependencies  # noqa: E402
from app.scenario.graph import mark_entity_field_edits  # noqa: E402

NVD = "https://nvd.nist.gov/vuln/detail/CVE-2023-34362"
VERSION, OS, OS_VERSION, NETWORK = ("missing-service-s1-version", "missing-hosts-h1-os", "missing-hosts-h1-os-version",
                                    "missing-hosts-h1-network")


def response(value="2023.0.0", basis="NVD 指出 {value} 受此漏洞影響。", url=NVD, searches=1, status="completed", cite="basis"):
    basis = basis.format(value=value)
    link = f"([nvd.nist.gov]({url}))"
    text = f"VALUE: {value}{link if cite == 'value' else ''}\nBASIS: {basis}{link if cite == 'basis' else ''}"
    start = text.find(link)
    notes = [NS(type="url_citation", url=url, title="NVD", start_index=start, end_index=start + len(link))] if cite else []
    return NS(status=status, usage=NS(input_tokens=1000, output_tokens=100),
              output=[*[NS(type="web_search_call") for _ in range(searches)],
                      NS(type="message", content=[NS(type="output_text", text=text, annotations=notes)])])


class FakeOpenAI:
    def __init__(self):
        self.calls, self.reply = [], lambda kwargs: response()
        self.responses = NS(create=self._create)

    def with_options(self, **_):
        return self

    def _create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        result = self.reply(kwargs)
        if isinstance(result, Exception):
            raise result
        return result


def by_question(kwargs):
    """A plausible answer for each kind of question the scenario raises."""
    question = kwargs["input"][1]["content"]
    if "Which operating system" in question:
        return response("Windows Server")
    if "operating system release" in question:
        return response("Windows Server 2019")
    if "network port" in question:
        return response("TCP 443")
    if "Which product" in question:
        return response("Progress MOVEit Transfer")
    return response()


@pytest.fixture
def ai(monkeypatch, tmp_path):
    fake = FakeOpenAI()
    monkeypatch.setattr(client, "_client", lambda: fake)
    monkeypatch.setattr(client, "_CACHE_DB", tmp_path / "cache.db")
    monkeypatch.setattr(budget, "_DB", tmp_path / "ledger.db")
    monkeypatch.setattr(config, "WEB_SEARCH", True)
    monkeypatch.setattr(config, "REASONING_EFFORT", "")
    return fake


@pytest.fixture
def api(monkeypatch):
    state = {"scn_t": {**make_ir(), "ir_version": 4}}

    def update(sid, ir, note=None, bump_version=False):
        state[sid] = {**copy.deepcopy(ir), "ir_version": state[sid]["ir_version"] + bool(bump_version)}
        return copy.deepcopy(state[sid])

    monkeypatch.setattr(store, "get", lambda sid: copy.deepcopy(state.get(sid)))
    monkeypatch.setattr(store, "update", update)
    http = TestClient(app)
    return NS(state=state, look=lambda: http.post("/api/ingest/scn_t/web-suggestions"),
              answer=lambda item, text, origin, **more: http.post("/api/ingest/scn_t/supplement", json={
                  "text": text, "targets_missing_item": item, "status": "user_supplied", "origin": origin, **more}),
              reopen=lambda item: http.post(f"/api/ingest/scn_t/supplement/{item}/reopen"))


def item(ir, item_id):
    return next(entry for entry in ir["missing_items"] if entry["id"] == item_id)


# --- switched off -----------------------------------------------------------------------

def test_switched_off_changes_nothing_and_calls_nothing(ai, api, monkeypatch):
    monkeypatch.setattr(config, "WEB_SEARCH", False)
    before = copy.deepcopy(api.state["scn_t"])
    assert api.look().json() == {"enabled": False, "checked": 0, "found": 0, "failed": 0, "remaining": 0}
    assert api.state["scn_t"] == before and ai.calls == []
    assert item(before, OS)["suggestions"]  # the ordinary suggestions are still there
    with pytest.raises(client.LLMError):
        client.complete([{"role": "user", "content": "x"}], purpose="t", web_search=True)


def test_it_is_off_by_default():
    import os
    import subprocess
    env = {key: value for key, value in os.environ.items() if key != "CR_WEB_SEARCH"}
    out = subprocess.run([sys.executable, "-c", "from app import config; print(config.WEB_SEARCH)"], capture_output=True, text=True,
                         env=env, cwd=Path(__file__).resolve().parents[2] / "apps" / "api", check=True)
    assert out.stdout.strip() == "False"


# --- findings ---------------------------------------------------------------------------

def test_findings_are_suggestions_with_citations_and_answer_nothing(ai, api):
    ai.reply = by_question
    body = api.look().json()
    ir = body["scenario"]
    found = item(ir, VERSION)
    assert found["web_suggestions"][0]["value"] == "2023.0.0"
    assert found["web_suggestions"][0]["citations"] == [{"url": NVD, "title": "NVD"}]
    assert "nvd.nist.gov" not in found["web_suggestions"][0]["statement"]
    assert found["status"] == "open" and "version" not in ir["services"][0]
    assert item(ir, OS)["suggestions"] == item(make_ir(), OS)["suggestions"]
    assert ir["ir_version"] == 4  # an approved plan stays approved
    assert iter_errors("scenario-ir", ir) == []
    calls = len(ai.calls)
    assert api.look().json()["checked"] == 0 and len(ai.calls) == calls  # not paid for twice


def test_only_public_questions_are_asked_and_only_public_names_are_sent(ai, api):
    ir = api.state["scn_t"]
    ir["hosts"][0].update(id="h1", role="ACME payroll server", name="fs01.acme.local")
    ir["name"] = "ACME breach"
    ir["missing_items"] = refresh_missing_items(ir)
    ir = api.look().json()["scenario"]
    assert "web_checked_at" not in item(ir, NETWORK) and "web_lookup" not in item(ir, NETWORK)
    sent = json.dumps(ai.calls, ensure_ascii=False)
    assert "MOVEit" in sent and "CVE-2023-34362" in sent
    assert "ACME" not in sent and "acme" not in sent and "fs01" not in sent


def test_the_seeded_report_ties_its_cve_to_the_product_in_a_step(ai, api):
    seed = json.loads((Path(__file__).resolve().parents[2] / "apps/web/e2e/fixtures/seed-scenario.json").read_text())
    assert not any(service.get("cve") for service in seed["services"])
    api.state["scn_t"] = {**seed, "ir_version": 1}
    ai.reply = by_question
    found = {entry["id"]: entry["web_suggestions"][0]["value"] for entry in api.look().json()["scenario"]["missing_items"]
             if entry.get("web_suggestions")}
    assert found == {"missing-hosts-host-target-os": "Windows Server", "missing-hosts-host-target-os-version": "Windows Server 2019"}


def test_a_host_without_known_software_is_not_looked_up(ai, api):
    ir = api.state["scn_t"]
    ir["services"] = []
    ir["missing_items"] = refresh_missing_items(ir)
    assert api.look().json()["checked"] == 0 and ai.calls == []


def test_lookup_spec_drops_names_that_point_at_an_organisation():
    spec = web_lookup.lookup_spec
    for private in ("portal.acme.com", "10.1.2.3 file server", "bob@acme", "\\\\fs01\\share", "https://x.test"):
        assert spec("os", [private], []) is None
    assert spec("version", ["MOVEit"], []) is None
    assert spec("port", ["RDP to the ACME server"], [])["products"] == ["Remote Desktop Protocol (RDP)"]


@pytest.mark.parametrize("reply", [
    response(cite=None),                                   # answered without a source
    response(cite="value"),                                # the cited sentence is not the one that states it
    response(searches=0),                                  # answered from memory
    response(value="NONE", basis="沒有頁面說明 {value}。"),
    response(value="unknown 1"), response(value="1.0 or probably 2.0"),
    response(basis="NVD 列出受影響的版本。"),              # the sentence does not state the value
    response(value="latest"),                              # not a version
    response(url="javascript:alert(1)"),
    response(status="incomplete"),
])
def test_anything_short_of_a_cited_value_counts_as_not_found(ai, api, reply):
    ai.reply = lambda kwargs: reply
    ir = api.look().json()["scenario"]
    found = item(ir, VERSION)
    assert found["web_checked_at"] and "web_suggestions" not in found
    assert found["status"] == "open" and found["suggestions"]


def test_a_failed_search_keeps_the_ordinary_suggestions_and_can_be_tried_again(ai, api):
    before = copy.deepcopy(api.state["scn_t"])
    ai.reply = lambda kwargs: RuntimeError("web_search is not available")
    result = api.look()
    assert result.status_code == 200 and result.json()["failed"] > 0
    assert api.state["scn_t"] == before
    ai.reply = by_question
    assert api.look().json()["found"] > 0


def test_a_spent_budget_stops_the_search_not_the_request(ai, api, monkeypatch):
    monkeypatch.setattr(config, "BUDGET_STOP_NEW_USD", 0.0)
    assert api.look().json()["failed"] > 0 and ai.calls == []


def test_at_most_the_configured_number_of_lookups_runs(ai, api, monkeypatch):
    monkeypatch.setattr(config, "WEB_SEARCH_MAX_LOOKUPS", 1)
    first = api.look().json()
    assert len(ai.calls) == 1 and first["remaining"] > 0


def test_an_answer_given_during_the_search_is_kept(ai, api):
    def reply(kwargs):
        ir = api.state["scn_t"]
        item(ir, OS).update(status="user_supplied", resolution="Ubuntu", resolution_source="user", resolution_origin="user")
        return by_question(kwargs)
    ai.reply = reply
    ir = api.look().json()["scenario"]
    assert item(ir, OS)["resolution"] == "Ubuntu" and "web_suggestions" not in item(ir, OS)


# --- answering with a finding -------------------------------------------------------------

@pytest.fixture
def looked(ai, api):
    ai.reply = by_question
    api.look()
    return api


def test_an_applied_web_value_carries_its_origin_and_citation_everywhere(looked):
    ir = looked.answer(VERSION, "2023.0.0", "web", only_if_open=True).json()
    cited = [{"url": NVD, "title": "NVD"}]
    done, service, supplement = item(ir, VERSION), ir["services"][0], ir["supplements"][-1]
    assert (done["resolution_origin"], done["resolution_citations"]) == ("web", cited)
    assert (supplement["origin"], supplement["citations"]) == ("web", cited)
    assert service["version"] == "2023.0.0"
    assert (service["field_origins"], service["field_citations"]) == ({"version": "web"}, {"version": cited})
    assert service["source"] == "llm"  # the record itself is still what the report gave
    assert iter_errors("scenario-ir", ir) == []
    planned = plan_dependencies(ir)
    kept = next(entry for entry in planned["services"] if entry["id"] == "s1")
    assert kept["field_origins"]["version"] == "web" and kept["field_citations"]["version"] == cited
    assert iter_errors("scenario-ir", planned) == []


def test_a_web_answer_never_changes_the_epistemic_status(looked):
    before = looked.state["scn_t"]["hosts"][0]["epistemic_status"]
    ir = looked.answer(OS, "Windows Server", "web").json()
    assert ir["hosts"][0]["epistemic_status"] == before != "supported"


def test_a_client_cannot_label_its_own_value_or_link_as_web(looked):
    assert looked.answer(VERSION, "9.9.9", "web").status_code == 422
    assert looked.answer(NETWORK, "DMZ", "web").status_code == 422
    assert looked.answer(VERSION, "2023.0.0", "web", field="version", value="9.9.9", service_id="s1").status_code == 422
    ir = looked.answer(VERSION, "2023.0.0", "web", citations=[{"url": "https://evil.test", "title": "x"}]).json()
    assert "evil.test" not in json.dumps(ir)


def test_a_person_replaces_a_web_answer_and_its_citation(looked):
    looked.answer(VERSION, "2023.0.0", "web")
    ir = looked.answer(VERSION, "2022.1.4", "user").json()
    done, service = item(ir, VERSION), ir["services"][0]
    assert done["resolution_origin"] == "user" and "resolution_citations" not in done
    assert service["version"] == "2022.1.4" and "field_origins" not in service and "field_citations" not in service
    assert ir["supplements"][0]["superseded"] is True


def test_the_batch_cannot_replace_an_answer_given_meanwhile(looked):
    looked.answer(VERSION, "2022.1.4", "user")
    assert looked.answer(VERSION, "2023.0.0", "web", only_if_open=True).status_code == 409


def test_a_web_answer_can_be_taken_back_and_the_finding_stays(looked):
    looked.answer(VERSION, "2023.0.0", "web")
    ir = looked.reopen(VERSION).json()
    done = item(ir, VERSION)
    assert done["status"] == "open" and done["web_suggestions"] and "resolution_citations" not in done
    assert "version" not in ir["services"][0] and "field_citations" not in ir["services"][0]


def test_the_batch_can_apply_the_os_and_then_its_release(looked):
    assert looked.answer(OS, "Windows Server", "web", only_if_open=True).status_code == 200
    done = looked.answer(OS_VERSION, "Windows Server 2019", "web", only_if_open=True)
    assert done.status_code == 200 and done.json()["hosts"][0]["os_version"] == "Windows Server 2019"


def test_an_os_set_by_a_person_retires_a_release_found_for_another_os(looked):
    ir = looked.answer(OS, "Ubuntu Server", "user").json()
    assert "web_suggestions" not in item(ir, OS_VERSION)


def test_a_finding_is_dropped_when_the_question_behind_it_changes(looked):
    ir = copy.deepcopy(looked.state["scn_t"])
    assert item({"missing_items": refresh_missing_items(ir)}, VERSION)["web_suggestions"]
    ir["services"][0]["cve"] = ["CVE-2024-5806"]
    assert "web_suggestions" not in item({"missing_items": refresh_missing_items(ir)}, VERSION)


def test_an_edit_cannot_forge_or_keep_a_citation(looked):
    current = looked.answer(VERSION, "2023.0.0", "web").json()
    edited = copy.deepcopy(current)
    edited["services"][0]["field_citations"] = {"version": [{"url": "https://evil.test", "title": "x"}]}
    mark_entity_field_edits(edited, current)
    assert edited["services"][0]["field_citations"]["version"][0]["url"] == NVD
    edited["services"][0]["version"] = "1.0"
    mark_entity_field_edits(edited, current)
    assert "field_citations" not in edited["services"][0]


# --- the client ---------------------------------------------------------------------------

def ask(**kwargs):
    return client.complete([{"role": "user", "content": "q"}], purpose="t", model="gpt-4.1-mini", web_search=True, **kwargs)


def test_the_hosted_tool_is_requested_and_each_search_is_charged(ai):
    ai.reply = lambda kwargs: response(searches=2)
    result = ask()
    assert ai.calls[0]["tools"] == [{"type": "web_search"}] and "text" not in ai.calls[0]
    assert result["est_cost_usd"] > 0.02 and budget.current_spend().total == pytest.approx(result["est_cost_usd"])
    again = ask()
    assert again["cached"] and again["citations"] == result["citations"] and again["retrieved_at"] == result["retrieved_at"]
    assert len(ai.calls) == 1


def test_a_failed_search_is_not_answered_from_memory(ai):
    ai.reply = lambda kwargs: TypeError("unexpected keyword 'tools'")  # the plain path falls back to chat here
    ai.chat = NS(completions=NS(create=lambda **_: pytest.fail("answered without search")))
    with pytest.raises(client.LLMError):
        ask()
    assert len(ai.calls) == 1


def test_an_unsupported_optional_parameter_is_dropped(ai, monkeypatch):
    monkeypatch.setattr(config, "REASONING_EFFORT", "low")
    ai.reply = lambda kwargs: next((RuntimeError(f"Unsupported parameter: '{name}'") for name in ("reasoning", "temperature")
                                    if name in kwargs), None) or response()
    assert ask(temperature=0.0)["citations"]
    assert "tools" in ai.calls[-1] and len(ai.calls) == 3


def test_the_chat_path_also_drops_an_unsupported_temperature(ai):
    seen = []

    def chat(**kwargs):
        seen.append(kwargs)
        if "temperature" in kwargs:
            raise RuntimeError("temperature is not supported")
        return NS(choices=[NS(message=NS(content="ok"))], usage=NS(prompt_tokens=1, completion_tokens=1))
    ai.reply = lambda kwargs: TypeError("old client")
    ai.chat = NS(completions=NS(create=chat))
    assert client.complete([{"role": "user", "content": "q"}], purpose="t", temperature=0.0)["text"] == "ok"
    assert len(seen) == 2


def test_the_tracking_parameter_is_removed_from_citations():
    assert web_lookup._clean_url(NVD + "?a=1&utm_source=openai") == NVD + "?a=1"
