"""Traceability: join each validation / PoC step to its host, service, source quote and evidence.

Read-only. It decides no verdict: the status is the one ``validate_chain`` gives for the
current job, the target of a run is the one in that run's hash-verified log, and evidence
is served only from the selected run after its bytes match the recorded hash. A step with
no run says so; nothing is filled in from the plan to look like a test.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app import store
from app.poc.chain.evidence import _PROOF_KINDS, artifact_bytes, execution_log
from app.poc.chain.validation import _select_runs, latest_execute_job, validate_chain
from app.traceability import plan_targets

MAX_EVIDENCE_CHARS = 64 * 1024
_STAGES = ("started", "delivered", "responded", "vuln_behavior", "state_change", "action_complete")


class EvidenceUnavailable(Exception):
    """The evidence exists in a result but cannot be shown (changed, missing or not bound)."""


def _load(scenario_id: str) -> dict[str, Any]:
    ir = store.get(scenario_id)
    if not isinstance(ir, dict):
        raise KeyError(scenario_id)
    return ir


def _host(ir: dict[str, Any], host_ref: str | None) -> dict[str, Any] | None:
    if not host_ref:
        return None
    for source in (ir.get("hosts") or [], (ir.get("environment_plan") or {}).get("hosts") or []):
        for host in source:
            if isinstance(host, dict) and host.get("id") == host_ref:
                out = {"id": str(host_ref)}
                if host.get("role"):
                    out["role"] = str(host["role"])
                return out
    return {"id": str(host_ref)}


def _service(ir: dict[str, Any], service_ref: str | None) -> dict[str, Any] | None:
    if not service_ref:
        return None
    for service in ir.get("services") or []:
        if isinstance(service, dict) and service.get("id") == service_ref:
            out: dict[str, Any] = {"id": str(service_ref), "name": str(service.get("name") or service_ref)}
            if service.get("version"):
                out["version"] = str(service["version"])
            cves = [str(c) for c in (service.get("cve") or []) if c]
            if cves:
                out["cve"] = cves
            return out
    return {"id": str(service_ref), "name": str(service_ref)}


def _quotes(ir: dict[str, Any], action: dict[str, Any]) -> list[dict[str, Any]]:
    """The source quotes the action cites, as written. A ref with no record is reported as missing."""
    by_id = {str(e.get("id")): e for e in (ir.get("evidence") or []) if isinstance(e, dict) and e.get("id")}
    quotes: list[dict[str, Any]] = []
    for ref in action.get("evidence_refs") or []:
        record = by_id.get(str(ref))
        if record is None:
            quotes.append({"id": str(ref), "found": False})
            continue
        quote: dict[str, Any] = {"id": str(ref), "found": True, "quote": str(record.get("quote") or "")}
        for key in ("locator", "quote_match", "quote_verified"):
            if record.get(key) is not None:
                quote[key] = record[key]
        quotes.append(quote)
    return quotes


def _evidence_items(run: dict[str, Any], bound: bool) -> list[dict[str, Any]]:
    items = []
    for index, evidence in enumerate(run.get("evidence") or []):
        if not isinstance(evidence, dict):
            continue
        kind = evidence.get("kind")
        readable = bound and evidence.get("redacted") is True and artifact_bytes(evidence) is not None
        item: dict[str, Any] = {"index": index, "kind": kind, "readable": readable,
                                "proves_effect": readable and kind in _PROOF_KINDS}
        if isinstance(evidence.get("sha256"), str):
            item["sha256"] = evidence["sha256"]
        if evidence.get("note"):
            item["note"] = str(evidence["note"])
        items.append(item)
    return items


def _poc(run: dict[str, Any] | None, ambiguous: bool, status: str,
         targets: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """What one selected run did. None when this job holds no run for the action."""
    if ambiguous:
        # More than one attempt, or an attempt whose log cannot be read: none is chosen.
        return {"tested": False, "ambiguous": True, "status": status, "evidence": []}
    if run is None:
        return None
    log = execution_log(run)
    stages = run.get("stages") if isinstance(run.get("stages"), dict) else {}
    out: dict[str, Any] = {
        "tested": stages.get("delivered") is True,
        "ambiguous": False,
        "status": status,
        "reported_status": run.get("status"),
        "log_verified": log is not None,
        "ownership_verified": run.get("target_ownership_verified") is True,
        "stages": {key: stages.get(key) is True for key in _STAGES},
        "evidence": _evidence_items(run, log is not None),
    }
    for key in ("started_at", "ended_at", "failure_reason", "exit_code"):
        if run.get(key) is not None:
            out[key] = run[key]
    poc = run.get("poc") if isinstance(run.get("poc"), dict) else {}
    if poc.get("source_url"):
        out["poc_source"] = str(poc["source_url"])
    ownership = (log or {}).get("ownership")
    if isinstance(ownership, dict) and ownership.get("service_ref"):
        # The host the runner's ownership guard verified for THIS run, from the hashed log.
        host_ref = str(ownership["service_ref"])
        out["ran_against"] = {"host_ref": host_ref, "target": targets.get(host_ref, {"kind": "unknown"})}
    return out


def build_trace(scenario_id: str) -> dict[str, Any]:
    """One entry per scenario action. Raises KeyError for an unknown scenario."""
    from app.poc import service
    from app.poc import store as poc_store

    ir = _load(scenario_id)
    plan = service.plan(scenario_id)
    executions = poc_store.get_runs(scenario_id)
    job = latest_execute_job(scenario_id)
    chain = validate_chain(scenario_id, ir, plan, executions, execution_job=job)
    runs, ambiguous = _select_runs(executions, job=job)
    statuses = {str(p.get("action_id")): str(p.get("status")) for p in chain.get("per_action", [])}
    targets = plan_targets(ir, scenario_id)
    report = None
    try:
        from app.validator import runner as validator

        report = validator.get_latest_report(scenario_id)
    except Exception:
        report = None
    checks_by_action: dict[str, list[dict[str, Any]]] = {}
    for check in (report or {}).get("checks") or []:
        if isinstance(check, dict) and check.get("action_ref"):
            checks_by_action.setdefault(str(check["action_ref"]), []).append(check)

    items = {str(i.get("action_id")): i for i in plan.get("items", []) if isinstance(i, dict)}
    steps = []
    for action in ir.get("actions") or []:
        if not isinstance(action, dict) or not action.get("id"):
            continue
        action_id = str(action["id"])
        item = items.get(action_id, {})
        deploy_host = service._compose_service_ref(ir, item) if item else ""
        step: dict[str, Any] = {
            "action_id": action_id,
            "name": str(action.get("name") or action_id),
            "host": _host(ir, item.get("target_host_ref") or action.get("target_host_ref")),
            "service": _service(ir, item.get("service_ref")),
            # What the current plan deploys for this step's host. A run records its own target.
            "target": targets.get(deploy_host, {"kind": "unknown"}),
            "quotes": _quotes(ir, action),
            "strategy": item.get("strategy"),
            "expected_evidence": item.get("expected_evidence") or "",
            "required_predecessors": list(item.get("required_predecessors") or []),
            "poc": _poc(runs.get(action_id), action_id in ambiguous,
                        statuses.get(action_id, "NOT_TESTED"), targets),
            "checks": checks_by_action.get(action_id, []),
        }
        technique = action.get("attack_technique") or action.get("technique_id")
        if technique:
            step["technique"] = str(technique)
        if item.get("not_executable_reason"):
            step["not_executable_reason"] = str(item["not_executable_reason"])
        steps.append(step)
    out: dict[str, Any] = {"scenario_id": scenario_id,
                           "generated_at": datetime.now(timezone.utc).isoformat(), "steps": steps}
    if job is not None:
        out["job"] = {"id": job["id"], "state": job["state"]}
    if report and report.get("run_at"):
        out["validation_run_at"] = report["run_at"]
    return out


def read_evidence(scenario_id: str, action_id: str, index: int) -> dict[str, Any]:
    """Content of one evidence file of the action's selected run.

    The file is found by action and position, never by a path from the caller. It is
    returned only when the run's log binds it and its bytes match the recorded hash.
    Raises KeyError when there is no such run or item, EvidenceUnavailable otherwise.
    """
    from app.poc import store as poc_store

    _load(scenario_id)
    runs, ambiguous = _select_runs(poc_store.get_runs(scenario_id), job=latest_execute_job(scenario_id))
    run = runs.get(action_id)
    if run is None or action_id in ambiguous:
        raise KeyError(action_id)
    evidence = run.get("evidence") or []
    if type(index) is not int or not 0 <= index < len(evidence) or not isinstance(evidence[index], dict):
        raise KeyError(index)
    item = evidence[index]
    log = execution_log(run)
    if log is None:
        raise EvidenceUnavailable("the run log is missing or changed, so its evidence is not bound to this run")
    if item.get("redacted") is not True:
        raise EvidenceUnavailable("this evidence is not marked as redacted")
    content = artifact_bytes(item)
    if content is None:
        raise EvidenceUnavailable("the evidence file is missing or does not match its recorded hash")
    if item.get("kind") == "log":
        # The log file is the runner's record. Show the target's output and the runner's reason.
        text = str(log.get("output") or "")
        for label in ("reason", "cleanup"):
            if log.get(label):
                text += f"\n[{label}] {log[label]}"
    else:
        text = content.decode("utf-8", errors="replace")
    return {"action_id": action_id, "index": index, "kind": item.get("kind"), "sha256": item.get("sha256"),
            "size": len(content), "truncated": len(text) > MAX_EVIDENCE_CHARS,
            "text": text[:MAX_EVIDENCE_CHARS]}
