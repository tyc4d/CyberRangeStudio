"""Step provenance and waiting: why a step exists, what it needs, what it was handed, what stops it.

Read-only, and it decides nothing. Every answer here restates a fact the existing rules
already produced: the scenario's own relations (dependency only; time order is listed apart
and is never a precondition), the plan, the deployment record, and the chain's verdicts and
hand-overs for the current job. Three kinds of fact are kept apart for every step:

  inferred   what the scenario claims from the report, and how well its quotes hold
  deployed   what the plan deploys and whether a deployment is recorded as running
  tested     whether a run of this step reached its target, and what it was judged

``waiting`` says in one word where a step stands (done, waiting, blocked, failed,
not_runnable, not_planned) and lists the blockers as keys with parameters, so a reader can
find the missing precondition or evidence without reading free text.
"""
from __future__ import annotations

from typing import Any

from app.poc.chain.validation import _CAUSAL_KINDS, _carried_of as _carried, _relation_has_causal_support


def _relations(ir: dict[str, Any], action_id: str, kinds: set[str]) -> list[dict[str, Any]]:
    return [r for r in ir.get("relations") or []
            if isinstance(r, dict) and r.get("kind") in kinds and str(r.get("to_action")) == action_id]


def why(ir: dict[str, Any], action: dict[str, Any], quotes: list[dict[str, Any]]) -> dict[str, Any]:
    """Why the step is in the scenario: its basis in the report, and the relations that lead to it."""
    action_id = str(action.get("id"))
    out: dict[str, Any] = {
        "epistemic_status": action.get("epistemic_status"),
        "source": action.get("source"),
        "quotes_found": sum(1 for q in quotes if q.get("found")),
        "quotes_missing": sum(1 for q in quotes if not q.get("found")),
        # Later steps need the result of these (declared dependency relations).
        "depends_on": [{
            "action_id": str(rel.get("from_action")), "relation_id": rel.get("id"),
            "cited": _relation_has_causal_support(rel, ir.get("evidence") or []),
            "epistemic_status": rel.get("epistemic_status"),
            **({"rationale": str(rel["rationale"])} if rel.get("rationale") else {}),
            **({"carried": _carried(rel)} if _carried(rel) else {}),
        } for rel in _relations(ir, action_id, _CAUSAL_KINDS)],
        # These only came earlier in the report. Order is not a precondition and is never treated as one.
        "after": [str(rel.get("from_action")) for rel in _relations(ir, action_id, {"temporal"})],
    }
    if action.get("description"):
        out["description"] = str(action["description"])
    return out


def received(ir: dict[str, Any], action_id: str, chain: dict[str, Any]) -> list[dict[str, Any]]:
    """What each dependency of this step handed over, as the chain judged it for the current job.

    One entry per dependency relation. A hand-over is matched by the step it comes from, the
    step it goes to AND the state it carries, so two states between the same two steps (a
    credential and a token) keep their own verdicts; one never stands in for the other. A
    dependency with no hand-over record (it cites no quote, or it names no state) is listed
    as ``recorded: false``.
    """
    left = [t for t in chain.get("transfers") or [] if str(t.get("to_action")) == action_id]
    out = []
    for rel in _relations(ir, action_id, _CAUSAL_KINDS):
        source, carried = str(rel.get("from_action")), _carried(rel)
        match = next((t for t in left if str(t.get("from_action")) == source and t.get("carried") == carried), None)
        if match is not None:
            left.remove(match)          # one record answers one relation
        out.append({"from_action": source, "carried": carried, "recorded": match is not None,
                    "verified": bool(match and match.get("verified")),
                    "has_evidence": bool(match and match.get("evidence_ref"))})
    return out


def facts(action: dict[str, Any], planned: dict[str, Any], poc: dict[str, Any] | None,
          deployment_recorded: bool) -> dict[str, Any]:
    """The three kinds of fact about one step, never merged.

    ``deployed`` has one source per value. Only a run's ownership check saw this step's
    target. A deployment record is for the scenario: it does not say that this host of
    today's plan is in it, so it reads ``scenario_record_only`` and confirms nothing.
    """
    target = (planned.get("target") or {}).get("kind")
    if target == "not_deployed":
        deployed = "plan_excludes"            # the plan leaves this host out
    elif planned.get("host_ref") is None:
        deployed = "no_plan_host"             # the step maps to no single plan host
    elif (poc or {}).get("state") == "run" and (poc or {}).get("ownership") == "verified":
        deployed = "verified_at_run"          # the run's ownership guard saw the running target
    elif deployment_recorded:
        deployed = "scenario_record_only"     # a record for the scenario; this host is not confirmed
    else:
        deployed = "no_deployment"
    if poc is None:
        tested = "not_run"
    elif poc.get("state") != "run":
        tested = str(poc.get("state"))        # ambiguous | unverifiable
    else:
        tested = "tested" if poc.get("tested") else "not_delivered"
    return {"inferred": action.get("epistemic_status") or "unknown", "deployed": deployed, "tested": tested}


def preconditions(step: dict[str, Any], statuses: dict[str, str], handed: list[dict[str, Any]],
                  fact: dict[str, Any], has_verifier: bool | None) -> list[dict[str, Any]]:
    """What must hold before the step can pass, each with whether it holds now."""
    poc = step.get("poc") or {}
    out: list[dict[str, Any]] = []
    for predecessor in step.get("required_predecessors") or []:
        status = statuses.get(str(predecessor), "NOT_TESTED")
        out.append({"kind": "predecessor", "action_id": str(predecessor), "status": status,
                    "state": "met" if status == "PASS" else "unmet"})
    for item in handed:
        out.append({"kind": "handover", "action_id": item["from_action"], "carried": item.get("carried"),
                    "state": "met" if item.get("verified") else "unmet", "recorded": item.get("recorded", False)})
    # "unknown": a record exists for the scenario, but nothing confirms this host. Not met, not unmet.
    out.append({"kind": "target", "detail": fact["deployed"],
                "state": {"verified_at_run": "met", "scenario_record_only": "unknown"}.get(fact["deployed"], "unmet")})
    if has_verifier is not None:
        out.append({"kind": "verifier", "state": "met" if has_verifier else "unmet"})
    if step.get("strategy") == "poc_exec":
        ownership = poc.get("ownership")
        out.append({"kind": "ownership", "state": "met" if ownership == "verified" else "unmet",
                    "detail": ownership or "not_checked"})
    return out


_ACTIVE_JOB = {"pending", "running"}


def waiting(step: dict[str, Any], statuses: dict[str, str], conditions: list[dict[str, Any]],
            fact: dict[str, Any], job_state: str | None = None) -> dict[str, Any]:
    """Where the step stands and what stops it. Blockers are keys with parameters, most direct first.

    ``waiting`` is used only while the current batch is recorded as pending or running. With no
    batch, or a batch that has ended, a step with no run is ``not_run``: nothing is in progress.
    """
    strategy, poc, status = step.get("strategy"), step.get("poc"), step.get("status")
    unmet_pre = [c for c in conditions if c["kind"] == "predecessor" and c["state"] == "unmet"]
    unmet_hand = [c for c in conditions if c["kind"] == "handover" and c["state"] == "unmet"]
    pre = [{"key": "predecessor", "action_id": c["action_id"], "status": c["status"]} for c in unmet_pre]
    hand = [{"key": "handover" if c.get("recorded") else "handover_not_recorded", "action_id": c["action_id"],
             "carried": c.get("carried")} for c in unmet_hand]
    if strategy is None:
        return {"state": "not_planned", "blockers": [{"key": "no_plan"}]}
    if strategy == "not_executable":
        # The plan row already gives the specific reason; a generic sentence would only repeat it.
        return {"state": "not_runnable", "blockers": [] if step.get("not_executable_reason") else [{"key": "not_executable"}]}
    if strategy != "poc_exec":
        # Checked by the validation run only (a benign check); no PoC run exists for it by design.
        return {"state": "not_runnable", "blockers": [{"key": "validation_only"}]}
    if poc is None:
        blockers = list(pre)
        if fact["deployed"] in {"no_deployment", "plan_excludes", "no_plan_host"}:
            blockers.append({"key": fact["deployed"]})
        if job_state in _ACTIVE_JOB:
            return {"state": "waiting", "blockers": blockers or [{"key": "batch_running"}]}
        if job_state is not None:
            # The batch ended and this step was never attempted in it.
            return {"state": "not_run", "blockers": [{"key": "batch_ended", "job_state": job_state}, *blockers]}
        return {"state": "not_run", "blockers": blockers or [{"key": "not_run_yet"}]}
    if poc.get("state") != "run":
        return {"state": "blocked", "blockers": [{"key": str(poc.get("state"))}]}
    if status == "PASS":
        # The step passed. An unverified hand-over stops the CHAIN, not the step; it is listed so it can be found.
        return {"state": "done", "blockers": hand}
    gate = poc.get("blocked_by")
    if gate == "predecessor":
        unmet = [{"key": "predecessor", "action_id": a, "status": statuses.get(a, "NOT_TESTED")}
                 for a in poc.get("unmet_predecessors") or []]
        return {"state": "blocked", "blockers": unmet or pre or [{"key": "predecessor"}]}
    if gate in {"ownership", "target_mismatch"}:
        return {"state": "blocked", "blockers": [{"key": gate}]}
    if status == "BLOCKED":
        # The runner let it run, but the chain rules do not accept it for this job.
        return {"state": "blocked", "blockers": pre or [{"key": "run_blocked" if poc.get("reported_status") == "BLOCKED" else "chain_rule"}]}
    if status == "FAIL":
        return {"state": "failed", "blockers": [{"key": "no_effect" if poc.get("tested") else "not_delivered"}]}
    if poc.get("scenario_changed"):
        return {"state": "failed", "blockers": [{"key": "scenario_changed"}]}
    if poc.get("reported_status") == "PASS":
        return {"state": "failed", "blockers": [{"key": "evidence_unverified"}]}
    return {"state": "failed" if poc.get("tested") else "blocked",
            "blockers": [{"key": "no_effect" if poc.get("tested") else "not_delivered"}]}


def chain_why(explain: dict[str, Any], chain: dict[str, Any]) -> dict[str, Any]:
    """Why the chain does not pass: the rule outcomes of the chain decision itself.

    ``explain`` is filled by ``validate_chain`` in the same call that produced ``chain``. Nothing
    is worked out again here, so the reasons cannot disagree with the verdict. ``complete`` says
    the reasons account for the verdict; a page must not show "no reason" for a chain that failed.
    """
    lists = ("steps_not_passed", "unknown_step_dependencies", "uncited_dependencies", "cyclic_steps",
             "disconnected_steps", "undeclared_predecessors", "out_of_order", "no_state_declared", "handovers_unverified")
    out = {key: list(explain.get(key) or []) for key in lists}
    out.update(no_steps=bool(explain.get("no_steps")), duplicate_step_ids=bool(explain.get("duplicate_step_ids")),
               dependencies=int(explain.get("dependencies") or 0))
    any_reason = (out["no_steps"] or out["duplicate_step_ids"] or out["dependencies"] == 0
                  or any(out[key] for key in lists))
    out["complete"] = bool(chain.get("passes")) != any_reason
    return out
