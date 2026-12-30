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

from app.poc.chain.validation import _CARRIED, _CAUSAL_KINDS, _relation_has_causal_support


def _relations(ir: dict[str, Any], action_id: str, kinds: set[str]) -> list[dict[str, Any]]:
    return [r for r in ir.get("relations") or []
            if isinstance(r, dict) and r.get("kind") in kinds and str(r.get("to_action")) == action_id]


def _carried(rel: dict[str, Any]) -> str | None:
    carried = rel.get("carried") or rel.get("transfer")
    if isinstance(carried, dict):
        carried = carried.get("type") or carried.get("kind")
    return carried if isinstance(carried, str) and carried in _CARRIED else None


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
    """What each step this one depends on handed over, as the chain judged it for the current job.

    A dependency that declares a carried state appears here even when the chain has no
    hand-over record for it (for example because the relation cites no quote): it is then
    ``recorded: false``, so a missing hand-over is visible and not merely absent.
    """
    by_pair = {(str(t.get("from_action")), str(t.get("to_action"))): t for t in chain.get("transfers") or []}
    out = []
    for rel in _relations(ir, action_id, _CAUSAL_KINDS):
        source = str(rel.get("from_action"))
        transfer = by_pair.get((source, action_id))
        carried = _carried(rel)
        if transfer is None and carried is None:
            # A dependency with no declared state: the chain rules need a hand-over for every
            # dependency, so this one cannot be verified. Say so.
            out.append({"from_action": source, "carried": None, "recorded": False, "verified": False})
        else:
            out.append({"from_action": source, "carried": (transfer or {}).get("carried") or carried,
                        "recorded": transfer is not None, "verified": bool((transfer or {}).get("verified")),
                        "has_evidence": bool((transfer or {}).get("evidence_ref"))})
    return out


def facts(action: dict[str, Any], planned: dict[str, Any], poc: dict[str, Any] | None,
          deployment_recorded: bool) -> dict[str, Any]:
    """The three kinds of fact about one step, never merged."""
    target = (planned.get("target") or {}).get("kind")
    if target == "not_deployed":
        deployed = "plan_excludes"            # the plan leaves this host out
    elif planned.get("host_ref") is None:
        deployed = "no_plan_host"             # the step maps to no single plan host
    elif (poc or {}).get("ownership") == "verified":
        deployed = "verified_at_run"          # the run's ownership guard saw the running target
    elif deployment_recorded:
        deployed = "recorded_running"         # a deployment record says running; not inspected here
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
    out.append({"kind": "target", "state": "met" if fact["deployed"] in {"verified_at_run", "recorded_running"} else "unmet",
                "detail": fact["deployed"]})
    if has_verifier is not None:
        out.append({"kind": "verifier", "state": "met" if has_verifier else "unmet"})
    if step.get("strategy") == "poc_exec":
        ownership = poc.get("ownership")
        out.append({"kind": "ownership", "state": "met" if ownership == "verified" else "unmet",
                    "detail": ownership or "not_checked"})
    return out


def waiting(step: dict[str, Any], statuses: dict[str, str], conditions: list[dict[str, Any]],
            fact: dict[str, Any]) -> dict[str, Any]:
    """Where the step stands and what stops it. Blockers are keys with parameters, most direct first."""
    strategy, poc, status = step.get("strategy"), step.get("poc"), step.get("status")
    unmet_pre = [c for c in conditions if c["kind"] == "predecessor" and c["state"] == "unmet"]
    unmet_hand = [c for c in conditions if c["kind"] == "handover" and c["state"] == "unmet"]
    pre = [{"key": "predecessor", "action_id": c["action_id"], "status": c["status"]} for c in unmet_pre]
    hand = [{"key": "handover" if c.get("recorded") else "handover_not_recorded", "action_id": c["action_id"],
             "carried": c.get("carried")} for c in unmet_hand]
    if strategy is None:
        return {"state": "not_planned", "blockers": [{"key": "no_plan"}]}
    if strategy == "not_executable":
        return {"state": "not_runnable", "blockers": [{"key": "not_executable"}]}
    if strategy != "poc_exec":
        # Checked by the validation run only (a benign check); no PoC run exists for it by design.
        return {"state": "not_runnable", "blockers": [{"key": "validation_only"}]}
    if poc is None:
        blockers = list(pre)
        if fact["deployed"] in {"no_deployment", "plan_excludes", "no_plan_host"}:
            blockers.append({"key": fact["deployed"]})
        return {"state": "waiting", "blockers": blockers or [{"key": "not_run_yet"}]}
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


def chain_why(ir: dict[str, Any], chain: dict[str, Any]) -> dict[str, Any]:
    """Why the chain does or does not pass, in the terms of the rules that decide it.

    The chain passes only when every step is PASS, the dependencies connect all steps, each
    dependency cites a quote, the runs are in order, and each dependency has a verified
    hand-over. This lists which of those does not hold. It adds no rule.
    """
    relations = [r for r in ir.get("relations") or [] if isinstance(r, dict) and r.get("kind") in _CAUSAL_KINDS]
    recorded = {(str(t.get("from_action")), str(t.get("to_action"))): t for t in chain.get("transfers") or []}
    pair = lambda r: {"from_action": str(r.get("from_action")), "to_action": str(r.get("to_action"))}
    return {
        "steps_not_passed": [str(p.get("action_id")) for p in chain.get("per_action") or [] if p.get("status") != "PASS"],
        "dependencies": len(relations),
        "uncited_dependencies": [pair(r) for r in relations if not _relation_has_causal_support(r, ir.get("evidence") or [])],
        "handovers_not_recorded": [pair(r) for r in relations
                                   if (str(r.get("from_action")), str(r.get("to_action"))) not in recorded],
        "handovers_unverified": [{"from_action": k[0], "to_action": k[1], "carried": t.get("carried")}
                                 for k, t in recorded.items() if not t.get("verified")],
        "order_ok": bool(chain.get("order_ok")),
    }
