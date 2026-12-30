"""Traceability: join each PoC step to its host, service, source quote and evidence.

Strictly read-only: it loads one IR, computes the plan from it and stores nothing. It
decides no verdict. The status is the one ``validate_chain`` gives for the current job.
What a run was aimed at comes from the snapshot in that run's own hash-verified log, never
from today's plan; a run without a snapshot says so. Evidence is served only from the
selected run, only when the run's log binds it, and only for the run and file hash the
caller names. "Not run", "cannot be verified" and "more than one attempt" stay apart.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app import store
from app.poc import provenance
from app.poc.chain.evidence import (
    _PROOF_KINDS, artifact_bytes, current_deployment_id, evidence_is_bound, execution_log, registered_verifier,
    scenario_digest,
)
from app.poc.chain.validation import _select_runs, latest_execute_job, validate_chain
from app.traceability import step_snapshot

MAX_EVIDENCE_CHARS = 64 * 1024
_STAGES = ("started", "delivered", "responded", "vuln_behavior", "state_change", "action_complete")


class EvidenceUnavailable(Exception):
    """The evidence is in a result but cannot be shown (changed, missing or not bound)."""


class EvidenceStale(Exception):
    """The caller asked for a run or file that is no longer the selected one."""


def _load(scenario_id: str) -> dict[str, Any]:
    ir = store.get(scenario_id)
    if not isinstance(ir, dict):
        raise KeyError(scenario_id)
    return ir


class _Selection:
    """The current job's run per action, read once from one IR."""

    def __init__(self, scenario_id: str, ir: dict[str, Any]):
        from app.poc import service
        from app.poc import store as poc_store

        self.scenario_id, self.ir = scenario_id, ir
        self.plan = service.build_plan(scenario_id, ir)
        executions = [r for r in poc_store.get_runs(scenario_id) if isinstance(r, dict) and r.get("action_id")]
        self.job = latest_execute_job(scenario_id)
        # The rule outcomes of this same decision, for "why the chain did not pass".
        self.explain: dict[str, Any] = {}
        self.chain = validate_chain(scenario_id, ir, self.plan, executions, execution_job=self.job, explain=self.explain)
        selected, ambiguous = _select_runs(executions, job=self.job)
        self.ambiguous = {str(a) for a in ambiguous}
        self.runs: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        refused: set[str] = set()
        for action_id, run in selected.items():
            if str(action_id) in self.ambiguous:
                continue  # more than one attempt: no row is the selected one, for the summary or for a file
            log = execution_log(run)
            # A stored row is used only when its own hashed log names this scenario and this action.
            # (execution_log already refuses a log that contradicts itself or its row.)
            if (log and log["context"].get("scenario_id") == scenario_id and log.get("action_id") == action_id
                    and (self.job is None or log["context"].get("job_id") == self.job["id"])):
                self.runs[str(action_id)] = (run, log)
            else:
                refused.add(str(action_id))
        # A row whose log cannot be read is not "no run": something was stored, and it cannot be
        # verified. Rows are kept in the order they were stored, so an unreadable row counts for
        # the current job unless a later row verifiably belongs to another job (then it is history).
        pending: list[str] = []
        for run in executions:
            log = execution_log(run)
            if log is None:
                pending.append(str(run["action_id"]))
            elif self.job is not None and log["context"].get("job_id") != self.job["id"]:
                pending.clear()
        refused.update(pending)
        self.unverifiable = refused - set(self.runs) - self.ambiguous
        self.statuses = {str(p.get("action_id")): str(p.get("status")) for p in self.chain.get("per_action", [])}
        self.handovers = {t.get("evidence_ref") for t in self.chain.get("transfers", [])
                          if t.get("verified") is True and t.get("evidence_ref")}

    def readable(self, run: dict[str, Any], log: dict[str, Any], item: Any) -> bytes | None:
        """Bytes of one evidence item, or None unless the run's own log binds it."""
        if not isinstance(item, dict) or item.get("redacted") is not True:
            return None
        if item.get("kind") == "log":
            # Only the run's own log. Another log file attached to the result is not this run's.
            if item.get("path") != run.get("logs_path"):
                return None
        else:
            logged = [e for e in log.get("evidence", []) if isinstance(e, dict)
                      and all(e.get(k) == item.get(k) for k in ("kind", "path", "sha256"))]
            # Both the result and the sealed log must say the file is redacted.
            if len(logged) != 1 or logged[0].get("redacted") is not True or not evidence_is_bound(item, log):
                return None
        return artifact_bytes(item)

    def verified(self, action_id: str, run: dict[str, Any], log: dict[str, Any], item: dict[str, Any],
                 content: bytes | None) -> str | None:
        """What the existing rules verified with this file: 'effect', 'handover' or nothing.

        A readable file of an effect kind proves nothing by itself.
        """
        if content is None:
            return None
        if item.get("path") in self.handovers:
            return "handover"
        proof = registered_verifier(run, log)
        marker = proof.get("expected_marker") if proof else None
        if (self.statuses.get(action_id) == "PASS" and item.get("kind") in _PROOF_KINDS
                and isinstance(marker, str) and marker and marker.encode("utf-8") in content):
            return "effect"
        return None


def _ownership(run: dict[str, Any], log: dict[str, Any]) -> str:
    if run.get("target_ownership_verified") is True:
        return "verified"
    return {"ownership": "failed", "predecessor": "not_checked"}.get(log.get("blocked_by"), "unknown")


def _poc(sel: _Selection, action_id: str) -> dict[str, Any] | None:
    """The selected run of one action. None only when nothing was stored for it in this job."""
    status = sel.statuses.get(action_id, "NOT_TESTED")
    if action_id in sel.ambiguous:
        return {"state": "ambiguous", "status": status}
    if action_id in sel.unverifiable:
        return {"state": "unverifiable", "status": status}
    if action_id not in sel.runs:
        return None
    run, log = sel.runs[action_id]
    stages = run.get("stages") if isinstance(run.get("stages"), dict) else {}
    context = log["context"]
    out: dict[str, Any] = {
        "state": "run",
        "status": status,
        "reported_status": run.get("status"),
        "run_id": context["run_id"],
        "job_id": context["job_id"],
        # Hash of this run's own log file. A result row that carries the same hash IS this run.
        "log_sha256": next((e.get("sha256") for e in run.get("evidence") or []
                            if isinstance(e, dict) and e.get("kind") == "log"
                            and e.get("path") == run.get("logs_path")), None),
        # Three separate facts: ownership was checked, the payload reached the target, the step passed.
        "ownership": _ownership(run, log),
        "tested": stages.get("delivered") is True,
        "stages": {key: stages.get(key) is True for key in _STAGES},
        # The scenario this run was made on is not the scenario as it is now.
        "scenario_changed": context.get("scenario_sha256") != scenario_digest(sel.ir),
        # As written into the run's hashed log. None: the run predates this record.
        "recorded": log.get("snapshot") if isinstance(log.get("snapshot"), dict) else None,
        "evidence": [],
    }
    for key in ("started_at", "ended_at", "failure_reason", "exit_code"):
        if run.get(key) is not None:
            out[key] = run[key]
    if log.get("blocked_by"):
        out["blocked_by"] = log["blocked_by"]
    if log.get("unmet_predecessors"):
        out["unmet_predecessors"] = [str(a) for a in log["unmet_predecessors"]]
    poc = run.get("poc") if isinstance(run.get("poc"), dict) else {}
    if poc.get("source_url"):
        out["poc_source"] = str(poc["source_url"])
    for index, item in enumerate(run.get("evidence") or []):
        if not isinstance(item, dict):
            continue
        content = sel.readable(run, log, item)
        entry: dict[str, Any] = {"index": index, "kind": item.get("kind"), "readable": content is not None,
                                 "verified": sel.verified(action_id, run, log, item, content)}
        if isinstance(item.get("sha256"), str):
            entry["sha256"] = item["sha256"]
        out["evidence"].append(entry)
    return out


def build_trace(scenario_id: str) -> dict[str, Any]:
    """One entry per scenario action. Raises KeyError for an unknown scenario. Writes nothing."""
    from app.poc import service

    ir = _load(scenario_id)
    sel = _Selection(scenario_id, ir)
    items = {str(i.get("action_id")): i for i in sel.plan.get("items", []) if isinstance(i, dict)}
    roles = {str(h.get("id")): h.get("role") for h in ir.get("hosts") or [] if isinstance(h, dict)}
    # Whether a deployment of this scenario is recorded as running (audit records; nothing is inspected).
    deployment_recorded = current_deployment_id(scenario_id) is not None
    steps = []
    for action in ir.get("actions") or []:
        if not isinstance(action, dict) or not action.get("id"):
            continue
        action_id = str(action["id"])
        item = items.get(action_id, {})
        step: dict[str, Any] = {
            "action_id": action_id,
            "name": str(action.get("name") or action_id),
            # The current plan: what a run of this step WOULD be aimed at. Not a test record.
            "planned": step_snapshot(ir, scenario_id, action_id, None, item.get("service_ref")),
            "strategy": item.get("strategy"),
            "required_predecessors": list(item.get("required_predecessors") or []),
            # The chain's verdict for this step in the same job the run below belongs to.
            "status": sel.statuses.get(action_id, "NOT_TESTED"),
            "poc": _poc(sel, action_id),
        }
        host_ref = action.get("target_host_ref")
        if isinstance(host_ref, str) and host_ref:
            step["host"] = {"id": host_ref, **({"role": str(roles[host_ref])} if roles.get(host_ref) else {})}
        technique = action.get("attack_technique") or action.get("technique_id")
        if technique:
            step["technique"] = str(technique)
        if item.get("not_executable_reason"):
            step["not_executable_reason"] = str(item["not_executable_reason"])
        # Provenance and waiting (Round 3): why the step exists, what it needs, what it was handed,
        # and what stops it. Restated from the scenario, the plan and this job's verdicts.
        handed = provenance.received(ir, action_id, sel.chain)
        fact = provenance.facts(action, step["planned"], step["poc"], deployment_recorded)
        exploit = service._is_exploitation(action)
        conditions = provenance.preconditions(
            step, sel.statuses, handed, fact,
            (service._proof_for_service(service._service_by_id(ir, item.get("service_ref"))) is not None) if exploit else None)
        step.update(why=provenance.why(ir, action, step["planned"]["quotes"]), received=handed, facts=fact,
                    preconditions=conditions,
                    waiting=provenance.waiting(step, sel.statuses, conditions, fact, (sel.job or {}).get("state")))
        steps.append(step)
    out: dict[str, Any] = {"scenario_id": scenario_id,
                           "generated_at": datetime.now(timezone.utc).isoformat(), "steps": steps}
    if ir.get("ir_version") is not None:
        out["scenario_version"] = ir["ir_version"]
    if sel.job is not None:
        out["job"] = {"id": sel.job["id"], "state": sel.job["state"]}
    # The chain verdict of this same read. A page shows a chain header and rows from here, so
    # they can never come from another batch than the steps above.
    out["chain"] = {key: sel.chain.get(key) for key in ("passes", "objective_reached", "order_ok", "transfers")}
    out["chain"]["why"] = provenance.chain_why(sel.explain, sel.chain)
    out["deployment_recorded"] = deployment_recorded
    return out


def read_evidence(scenario_id: str, action_id: str, index: int, run_id: str, sha256: str) -> dict[str, Any]:
    """Content of one evidence file, for exactly the run and file hash the caller saw in the trace.

    The file is found by action and position, never by a path. Raises KeyError when the
    action has no selected run or no such item, EvidenceStale when the selected run or the
    file is no longer the one named, EvidenceUnavailable when it cannot be shown.
    """
    sel = _Selection(scenario_id, _load(scenario_id))
    if action_id not in sel.runs:
        raise KeyError(action_id)
    run, log = sel.runs[action_id]
    evidence = run.get("evidence") or []
    if type(index) is not int or not 0 <= index < len(evidence) or not isinstance(evidence[index], dict):
        raise KeyError(index)
    item = evidence[index]
    if log["context"]["run_id"] != run_id or item.get("sha256") != sha256:
        raise EvidenceStale("a newer run replaced the one this evidence was listed for; read the trace again")
    content = sel.readable(run, log, item)
    if content is None:
        raise EvidenceUnavailable(
            "the evidence file is missing, changed, not redacted or not bound to this run")
    out: dict[str, Any] = {"scenario_id": scenario_id, "action_id": action_id, "run_id": run_id,
                           "job_id": log["context"]["job_id"], "index": index, "kind": item.get("kind"),
                           "sha256": item.get("sha256"), "size": len(content)}
    if item.get("kind") == "log":
        # The hash and size are the whole log file's. The text is only the target's output from it.
        text, out["content"] = str(log.get("output") or ""), "output_excerpt"
        for key in ("reason", "cleanup"):
            if log.get(key):
                out[key] = str(log[key])
    else:
        text, out["content"] = content.decode("utf-8", errors="replace"), "file"
    out.update(truncated=len(text) > MAX_EVIDENCE_CHARS, text=text[:MAX_EVIDENCE_CHARS])
    return out
