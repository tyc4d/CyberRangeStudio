"""Who supplied an answer to a missing item, and how a machine-filled answer is taken back.

``source: "user"`` on a supplement means "added beyond the report". ``origin`` says who picked
the answer: a person ("user", also when absent) or the one-click fill ("machine"). A machine
answer is a guess, so it must stay visible as one and must never outlive a person's decision.
"""
from __future__ import annotations

import copy
from typing import Any

MACHINE = "machine"


def set_field_origin(entity: dict[str, Any], field: str, origin: str) -> None:
    """Mark one host/service field as machine-filled, or drop the mark when a person set it."""
    origins = dict(entity.get("field_origins") or {})
    if origin == MACHINE:
        origins[field] = MACHINE
    else:
        origins.pop(field, None)
    if origins:
        entity["field_origins"] = origins
    else:
        entity.pop("field_origins", None)


def machine_filled(entity: dict[str, Any] | None, field: str) -> bool:
    return ((entity or {}).get("field_origins") or {}).get(field) == MACHINE


def machine_supplement_ids(ir: dict[str, Any]) -> set[str]:
    return {str(item.get("id")) for item in ir.get("supplements", []) or []
            if isinstance(item, dict) and item.get("origin") == MACHINE}


def snapshot(entity: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    """What the given fields held before a machine answer was written, so it can be undone."""
    sources = entity.get("field_sources") or {}
    return {"values": {key: copy.deepcopy(entity[key]) for key in fields if key in entity},
            "sources": {key: sources[key] for key in fields if key in sources}}


def _drop_field(entity: dict[str, Any], field: str, before: dict[str, Any] | None = None) -> None:
    before = before or {}
    sources = entity.get("field_sources") or {}
    entity.pop(field, None)
    sources.pop(field, None)
    if field in before.get("values", {}):
        entity[field] = copy.deepcopy(before["values"][field])
    if field in before.get("sources", {}):
        sources[field] = before["sources"][field]
    if sources:
        entity["field_sources"] = sources
    else:
        entity.pop("field_sources", None)
    set_field_origin(entity, field, "user")


def retract_machine_answer(ir: dict[str, Any], item: dict[str, Any]) -> None:
    """Remove what a machine answer to ``item`` put into the scenario. No-op for a person's answer.

    The supplement stays in the list as history, marked ``superseded`` so planning ignores it.
    A field a person has changed since then is left alone.
    """
    if item.get("resolution_origin") != MACHINE:
        return
    retired: set[str] = set()
    for entry in ir.get("supplements", []) or []:
        if (isinstance(entry, dict) and entry.get("targets_missing_item") == item.get("id")
                and entry.get("origin") == MACHINE):
            entry["superseded"] = True
            retired.add(str(entry.get("id")))
    where = item.get("applied_to")
    if isinstance(where, dict):
        entity = next((entry for entry in ir.get(str(where.get("collection")), []) or []
                       if entry.get("id") == where.get("id")), None)
        if entity is not None:
            fields = [str(where.get("field"))]
            if fields[0] == "configuration":
                fields.append("lab_enabled")
            for field in fields:
                if machine_filled(entity, field):
                    _drop_field(entity, field, item.get("machine_replaced"))
    # Values planning derived from the retired answer. Planning rebuilds the rest on its next run.
    for service in ir.get("services", []) or []:
        if not isinstance(service, dict):
            continue
        if service.get("substitute_supplement_ref") in retired:
            service.pop("substitute_supplement_ref", None)
            if machine_filled(service, "catalogue_component"):
                _drop_field(service, "catalogue_component")
                for key in ("substitute_basis", "substitute_of"):
                    service.pop(key, None)
                service["is_substitute"] = False
                service["no_component"] = True
        if service.get("from_supplement") in retired:
            service.pop("from_supplement", None)
            for field in ("lab_version", "version", "port"):
                if machine_filled(service, field):
                    _drop_field(service, field)
    for key in ("resolution", "resolution_source", "resolution_origin", "applied_to", "write_back", "machine_replaced"):
        item.pop(key, None)
    item["status"] = "open"
