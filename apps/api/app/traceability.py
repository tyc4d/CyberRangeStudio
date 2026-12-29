"""What a plan host deploys, and what a step was aimed at when it ran.

One place for these facts. Module 8 records them on each check when the check runs; the
PoC runner writes them into its hashed run log; module 9's trace reads them back. Nothing
here judges a result. Where the plan does not give one clear answer the answer is
"unknown" or None, never the first candidate.
"""
from __future__ import annotations

import re
from typing import Any

TARGET_KINDS = ("original", "substitute", "helper", "not_deployed", "unknown")


def target_descriptor(component: dict[str, Any] | None,
                      plan_host: dict[str, Any] | None = None) -> dict[str, Any]:
    """Describe one ``inspect_plan`` component entry (``plan_host`` is its raw plan host).

    kind:
      original      the plan deploys the product itself and the generator can deploy it
      substitute    another component stands in; ``original`` names the source software if known
      helper        a lab tool host (for example the attacker client); it stands in for nothing
      not_deployed  the plan leaves this host out
      unknown       the plan does not say, or this report cannot confirm the host is deployable
    """
    if not isinstance(component, dict):
        return {"kind": "unknown"}
    mode = component.get("component_mode")
    deployed = component.get("component")
    if mode == "not_deployed":
        target: dict[str, Any] = {"kind": "not_deployed"}
        if component.get("reason"):
            target["reason"] = str(component["reason"])
        return target
    if component.get("deployable") is False or deployed == "unsupported":
        # Named in the plan, but nothing here shows it can be stood up (VM guests, unsupported
        # components). Saying "original product" would claim more than the plan proves.
        return {"kind": "unknown"}
    substitute_for = component.get("substitute_for") or (plan_host or {}).get("substitute_for")
    if component.get("substitute") or substitute_for:
        target = {"kind": "substitute"}
        if substitute_for:
            target["original"] = str(substitute_for)
        origin = component.get("substitute_origin") or (plan_host or {}).get("substitute_origin")
        chosen_by = ("machine" if origin == "machine"
                     else component.get("substitute_basis") or (plan_host or {}).get("substitute_basis"))
        if chosen_by:
            target["chosen_by"] = str(chosen_by)
    elif mode in {"real", "vm"}:
        target = {"kind": "original"}
    elif mode == "substitute":
        # A demo component that replaces no software from the source: the lab's own tool host.
        target = {"kind": "helper"}
    else:
        return {"kind": "unknown"}
    if isinstance(deployed, str) and deployed:
        target["deployed"] = deployed
    if component.get("version"):
        target["version"] = str(component["version"])
    target["runtime"] = "vm" if mode == "vm" else str(component.get("runtime") or "container")
    return target


def targets_by_host(component_report: dict[str, Any] | None,
                    plan: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Map each plan host id to its descriptor."""
    hosts = {str(h.get("id")): h for h in ((plan or {}).get("hosts") or []) if isinstance(h, dict)}
    components = (component_report or {}).get("components") or []
    return {str(item["host_id"]): target_descriptor(item, hosts.get(str(item["host_id"])))
            for item in components if isinstance(item, dict) and item.get("host_id")}


def plan_targets(ir: dict[str, Any], scenario_id: str) -> dict[str, dict[str, Any]]:
    """Descriptors for the plan in ``ir``. Empty when there is no usable plan."""
    plan = ir.get("environment_plan")
    if not isinstance(plan, dict):
        return {}
    try:
        from app.iac.generator import inspect_plan

        _, report = inspect_plan(plan, scenario_id)
    except Exception:
        return {}
    return targets_by_host(report, plan)


def _normal(value: Any) -> str:
    # Same folding the planner uses when it turns an IR host into a plan host id.
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").casefold()).strip("_")


def plan_host_id(ir: dict[str, Any], host_ref: Any) -> str | None:
    """The one plan host an IR host reference means, or None when that is not unique."""
    if not isinstance(host_ref, str) or not host_ref.strip():
        return None
    ids = [str(h.get("id")) for h in ((ir.get("environment_plan") or {}).get("hosts") or [])
           if isinstance(h, dict) and h.get("id")]
    if host_ref in ids:
        return host_ref
    folded = [host_id for host_id in ids if _normal(host_id) == _normal(host_ref)]
    return folded[0] if len(folded) == 1 else None


def fitting_services(ir: dict[str, Any], action: dict[str, Any]) -> list[dict[str, Any]]:
    """Scenario services a step can concern: on the step's own host, enabled in the lab and placed.

    A step with no host has none. A service the lab does not run, or one that could not be
    placed, is never offered. A service is on a host only when the scenario says so without
    contradiction: if the service names its own host, that host must be the step's host. A
    service that a host lists but that says it lives on ANOTHER host fits neither.
    """
    host_ref = action.get("target_host_ref")
    if not isinstance(host_ref, str) or not host_ref:
        return []
    host = next((h for h in ir.get("hosts") or [] if isinstance(h, dict) and h.get("id") == host_ref), None)
    listed = {str(ref) for ref in ((host or {}).get("service_refs") or [])}
    return [s for s in ir.get("services") or []
            if isinstance(s, dict) and s.get("id")
            and (s.get("host_ref") == host_ref or (s.get("host_ref") in (None, "") and str(s.get("id")) in listed))
            and s.get("lab_enabled") is not False and s.get("placement") != "conflict"]


def run_host(ir: dict[str, Any], action: dict[str, Any], service_ref: str | None = None) -> str | None:
    """The one plan host a run of this step may be sent to, or None.

    The plan, the runner and the trace all ask here. The host is the step's own host, mapped
    with the planner's id folding. If a service was chosen for the step it must be one that
    fits that same host; a service that points elsewhere is a conflict and the answer is None.
    Nothing is picked from one side of a disagreement.
    """
    host_id = plan_host_id(ir, action.get("target_host_ref"))
    if host_id is None:
        return None
    if service_ref and not any(s.get("id") == service_ref for s in fitting_services(ir, action)):
        return None
    return host_id


def choose_service(ir: dict[str, Any], action: dict[str, Any]) -> dict[str, Any] | None:
    """The one service a step concerns. The plan, the runner and the trace all use this.

    One fitting service: that one. Several: the single one that carries a CVE. Otherwise
    none; the first in the list is never taken as the answer.
    """
    fitting = fitting_services(ir, action)
    if len(fitting) == 1:
        return fitting[0]
    with_cve = [s for s in fitting if s.get("cve")]
    return with_cve[0] if len(with_cve) == 1 else None


def resolve_service(ir: dict[str, Any], action: dict[str, Any],
                    service_ref: str | None = None) -> dict[str, Any] | None:
    """The service to show for a step. ``service_ref`` is a choice already made (by the plan).

    A given choice that no longer fits the step is a conflict: the answer is None, and the
    step is not quietly pointed at another service.
    """
    if service_ref:
        service = next((s for s in fitting_services(ir, action) if s.get("id") == service_ref), None)
    else:
        service = choose_service(ir, action)
    if service is None:
        return None
    out: dict[str, Any] = {"id": str(service["id"]), "name": str(service.get("name") or service["id"])}
    if service.get("version"):
        out["version"] = str(service["version"])
    cves = [str(c) for c in (service.get("cve") or []) if c]
    if cves:
        out["cve"] = cves
    return out


def quote_snapshot(ir: dict[str, Any], action: dict[str, Any]) -> list[dict[str, Any]]:
    """The source quotes an action cites, as written. A ref with no record is kept as missing."""
    by_id = {str(e.get("id")): e for e in (ir.get("evidence") or []) if isinstance(e, dict) and e.get("id")}
    quotes: list[dict[str, Any]] = []
    for ref in action.get("evidence_refs") or []:
        record = by_id.get(str(ref))
        if record is None:
            quotes.append({"id": str(ref), "found": False})
            continue
        quote: dict[str, Any] = {"id": str(ref), "found": True, "quote": str(record.get("quote") or "")}
        for key in ("locator", "quote_match", "match_level", "quote_verified"):
            if record.get(key) is not None:
                quote[key] = record[key]
        quotes.append(quote)
    return quotes


def step_snapshot(ir: dict[str, Any], scenario_id: str, action_id: str,
                  host_id: str | None = None, service_ref: str | None = None) -> dict[str, Any]:
    """What one action is aimed at in this IR: plan host, what that host deploys, service, quotes.

    ``host_id`` is the plan host a run is sent to; without it the action's own host is resolved.
    """
    action = next((a for a in ir.get("actions") or []
                   if isinstance(a, dict) and str(a.get("id")) == str(action_id)), {})
    if host_id is None:
        host_id = plan_host_id(ir, action.get("target_host_ref"))
    snapshot: dict[str, Any] = {
        "host_ref": host_id,
        "target": plan_targets(ir, scenario_id).get(host_id or "", {"kind": "unknown"}),
        "service": resolve_service(ir, action, service_ref),
        "quotes": quote_snapshot(ir, action),
    }
    if ir.get("ir_version") is not None:
        snapshot["scenario_version"] = ir["ir_version"]
    return snapshot
