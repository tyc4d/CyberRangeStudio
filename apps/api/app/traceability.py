"""What a plan host really deploys: the original product, a substitute, or nothing.

One place for this fact. Module 8 records it on each check when the check runs; module 9
uses it to say what a PoC step ran against. It reads the component report that
``iac.generator.inspect_plan`` builds and adds no judgement of its own.
"""
from __future__ import annotations

from typing import Any

TARGET_KINDS = ("original", "substitute", "not_deployed", "unknown")


def target_descriptor(component: dict[str, Any] | None) -> dict[str, Any]:
    """Describe one ``inspect_plan`` component entry.

    kind:
      original      the plan deploys the product itself (a real catalogue image or a VM guest)
      substitute    another component stands in; ``original`` names the source software if known
      not_deployed  the plan leaves this host out
      unknown       the plan does not say, or the component cannot be resolved
    """
    if not isinstance(component, dict):
        return {"kind": "unknown"}
    mode = component.get("component_mode")
    deployed = component.get("component")
    target: dict[str, Any] = {"kind": "unknown"}
    if mode == "not_deployed":
        target["kind"] = "not_deployed"
        if component.get("reason"):
            target["reason"] = str(component["reason"])
        return target
    if component.get("substitute") or component.get("substitute_for"):
        target["kind"] = "substitute"
        if component.get("substitute_for"):
            target["original"] = str(component["substitute_for"])
        chosen_by = ("machine" if component.get("substitute_origin") == "machine"
                     else component.get("substitute_basis"))
        if chosen_by:
            target["chosen_by"] = str(chosen_by)
    elif mode == "vm" or (mode == "real" and deployed != "unsupported"
                          and component.get("deployable") is not False):
        target["kind"] = "original"
    if target["kind"] != "unknown":
        if isinstance(deployed, str) and deployed:
            target["deployed"] = deployed
        if component.get("version"):
            target["version"] = str(component["version"])
        target["runtime"] = "vm" if mode == "vm" else str(component.get("runtime") or "container")
    return target


def targets_by_host(component_report: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Map each plan host id to its descriptor."""
    components = (component_report or {}).get("components") or []
    return {str(item["host_id"]): target_descriptor(item)
            for item in components if isinstance(item, dict) and item.get("host_id")}


def plan_targets(ir: dict[str, Any], scenario_id: str) -> dict[str, dict[str, Any]]:
    """Descriptors for the scenario's current plan. Empty when there is no usable plan."""
    plan = ir.get("environment_plan")
    if not isinstance(plan, dict):
        return {}
    try:
        from app.iac.generator import inspect_plan

        _, report = inspect_plan(plan, scenario_id)
    except Exception:
        return {}
    return targets_by_host(report)
