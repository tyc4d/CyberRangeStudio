"""Where a flag may be planted: a fixed whitelist, chosen by the planner, bound into the approval.

A plan only *names* a profile. Every path, database, table, column and row key comes from the
constants here, so a plan can never turn into an arbitrary guest command. A host whose image
family has no profile is unsupported; nothing is mounted, opened or made writable for the flag.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any

from app.planner.catalogue import component_by_id
from app.planner.synthetic_data import FLAG_COLUMN, FLAG_ROW_KEY, SEED_TABLES

COMPOSED = "composed"
OBJECTIVE_KINDS = ("exfiltration", "capture_artifact")
CAPTURE_OBJECTIVE_ID = "composed-capture-artifact"

# The file profile uses the /tmp tmpfs that every generated container already has (generator.py).
# It is lost when the container restarts, so every (re)start of a lab plants again.
FILE_PROFILE = "container-tmp-file-v1"
FLAG_DIRECTORY = "/tmp/.cr-exercise"
FLAG_BASENAME = "flag.txt"
FLAG_FILE_MODE = "0444"

PROFILES: dict[str, dict[str, Any]] = {
    FILE_PROFILE: {
        # Only images whose catalogue entry pins the user the service runs as: the flag file and its
        # directory must belong to exactly that user. An image without a pinned user has no file profile.
        "kind": "file", "software": frozenset({"nginx", "httpd", "tomcat", "wordpress"}),
        "path": f"{FLAG_DIRECTORY}/{FLAG_BASENAME}", "mode": FLAG_FILE_MODE, "reset": "replant"},
    "postgres-synthetic-row-v1": {
        "kind": "db_row", "software": frozenset({"postgres"}), "engine": "postgres", "database": "postgres",
        "column": FLAG_COLUMN, "row_key": FLAG_ROW_KEY, "reset": "replant"},
    "mysql-synthetic-row-v1": {
        "kind": "db_row", "software": frozenset({"mysql"}), "engine": "mysql", "database": "app",
        "column": FLAG_COLUMN, "row_key": FLAG_ROW_KEY, "reset": "replant"},
    "mariadb-synthetic-row-v1": {
        "kind": "db_row", "software": frozenset({"mariadb"}), "engine": "mariadb", "database": "app",
        "column": FLAG_COLUMN, "row_key": FLAG_ROW_KEY, "reset": "replant"},
}
SYNTHETIC_TABLES = frozenset(SEED_TABLES.values())


class PlacementError(ValueError):
    """The placement is not one this platform can plant."""


def _software(host: dict[str, Any]) -> str | None:
    """The catalogue software a host really deploys as a container; None for anything else."""
    if (host.get("deployable") is False or host.get("component_mode") != "real" or host.get("runtime") == "vm"
            or "attacker" in str(host.get("role", "")).casefold()):
        return None
    component = component_by_id(host.get("image_hint")) or {}
    if component.get("runtime", "container") != "container":
        return None
    return component.get("software")


def unsupported_reason(host: dict[str, Any]) -> str:
    if host.get("runtime") == "vm" or (component_by_id(host.get("image_hint")) or {}).get("runtime") == "vm":
        return "virtual-machine hosts (including Windows) are not supported for flag planting in this version"
    if host.get("deployable") is False:
        return "the host is not deployed"
    if host.get("component_mode") != "real":
        return "the host runs a stand-in without a flag placement profile"
    return "the host's image family has no flag placement profile"


def file_placement(host: dict[str, Any]) -> dict[str, Any] | None:
    profile = PROFILES[FILE_PROFILE]
    if _software(host) not in profile["software"]:
        return None
    uid = service_uid(host)
    if uid is None:
        return None
    return {"kind": "file", "profile": FILE_PROFILE, "host": host["id"], "path": profile["path"],
            "mode": profile["mode"], "uid": uid}


def service_uid(host: dict[str, Any]) -> int | None:
    """The numeric user the catalogue pins for this host's image, or None when it pins none."""
    user = str(((component_by_id(host.get("image_hint")) or {}).get("container") or {}).get("user") or "")
    uid = user.split(":")[0]
    return int(uid) if uid.isdigit() and 0 < int(uid) < 2 ** 31 else None


def db_row_placement(host: dict[str, Any]) -> dict[str, Any] | None:
    """A row in the synthetic table this host is seeded with. No seed, no table, no placement."""
    software = _software(host)
    table = SEED_TABLES.get((host.get("seed_data") or {}).get("dataset"))
    for profile_id, profile in PROFILES.items():
        if profile["kind"] == "db_row" and software in profile["software"] and table:
            return {"kind": "db_row", "profile": profile_id, "host": host["id"], "database": profile["database"],
                    "table": table, "column": profile["column"], "row_key": profile["row_key"]}
    return None


def _distances(connections: list[dict[str, Any]], sources: list[str]) -> dict[str, int]:
    """Hops from the attacker over the plan's allowed connections. A planning-graph fact only."""
    seen = {source: 0 for source in sources}
    queue = list(sources)
    while queue:
        current = queue.pop(0)
        for connection in connections:
            following = connection.get("to_host")
            if connection.get("from_host") == current and following not in seen:
                seen[following] = seen[current] + 1
                queue.append(following)
    return seen


def add_flag_objective(plan: dict[str, Any], *, pii_refs: list[str] | None = None) -> None:
    """Give the plan exactly one scoring objective with a flag placement (or null and the reason).

    With a composed personal-data objective the flag is one row in that synthetic table. Without
    it the plan gets a separate ``capture_artifact`` objective: a file the platform placed for the
    exercise, never described as the source's sensitive data. Deterministic; no model call.
    """
    hosts = [host for host in plan.get("hosts", []) if isinstance(host, dict) and host.get("id")]
    by_id = {host["id"]: host for host in hosts}
    objectives = plan.setdefault("objectives", [])
    notes: list[str] = []
    exfil = next((item for item in objectives if item.get("kind") == "exfiltration"), None)
    if exfil is not None:
        store = by_id.get(exfil.get("target_host"), {})
        placement = db_row_placement(store)
        exfil["student_brief"] = "exfiltration"
        if placement:
            exfil["flag_placement"] = {
                **placement, "basis": "source_sensitive_data", "epistemic_status": COMPOSED,
                "evidence_refs": list(pii_refs or []),
                "rationale": "The exercise flag is one added row in the synthetic personal-data table, so reading "
                             "that table is what the objective asks for. The row is not source data."}
        else:
            exfil["flag_placement"] = None
            exfil["flag_placement_note"] = (f"No flag can be planted on {exfil.get('target_host')}: "
                                            + unsupported_reason(store) + ".")
            notes.append(exfil["flag_placement_note"])
        plan["scoring_objective_id"] = exfil["id"]
    else:
        attackers = [host["id"] for host in hosts if "attacker" in str(host.get("role", "")).casefold()]
        distance = _distances(plan.get("connections", []), attackers)
        candidates = [host for host in hosts if file_placement(host) and (host["id"] in distance or not attackers)]
        objective: dict[str, Any] = {
            "id": CAPTURE_OBJECTIVE_ID, "kind": "capture_artifact", "student_brief": "capture_artifact",
            "epistemic_status": COMPOSED, "related_actions": [],
            "rationale": "The source names no sensitive data to reach, so the exercise uses a file that the "
                         "platform places. It is lab scaffolding, not a fact from the source."}
        if candidates:
            # The deepest host the plan lets the attacker reach; plan order breaks a tie.
            target = max(candidates, key=lambda host: (distance.get(host["id"], 0), -hosts.index(host)))
            objective.update(
                target_host=target["id"], path=[], reachable=target["id"] in distance,
                description=f"Get the file the platform placed for the exercise on {target['id']}.",
                flag_placement={**file_placement(target), "basis": "exercise_artifact", "epistemic_status": COMPOSED,
                                "evidence_refs": [],
                                "rationale": f"{target['id']} is the deepest supported host that the plan's allowed "
                                             "connections let the attacker reach."})
        else:
            reasons = sorted({unsupported_reason(host) for host in hosts
                              if "attacker" not in str(host.get("role", "")).casefold()})
            note = ("No automatic flag: no host that the attacker can reach has a flag placement profile"
                    + (" (" + "; ".join(reasons) + ")" if reasons else "") + ".")
            objective.update(description="Get the file the platform placed for the exercise.", reachable=False,
                             flag_placement=None, flag_placement_note=note)
            notes.append(note)
        objectives.append(objective)
        plan["scoring_objective_id"] = objective["id"]
    if notes:
        plan["notes"] = list(dict.fromkeys([*plan.get("notes", []), *notes]))


def scoring_objective(plan: Any) -> dict[str, Any] | None:
    if not isinstance(plan, dict) or not isinstance(plan.get("scoring_objective_id"), str):
        return None
    matches = [item for item in plan.get("objectives") or []
               if isinstance(item, dict) and item.get("id") == plan["scoring_objective_id"]]
    return matches[0] if len(matches) == 1 else None


def has_placement_contract(plan: Any) -> bool:
    """True once a plan carries the flag contract at all (legacy plans do not)."""
    return isinstance(plan, dict) and ("scoring_objective_id" in plan or any(
        isinstance(item, dict) and "flag_placement" in item for item in plan.get("objectives") or []))


def placement_digest(plan: Any) -> str | None:
    """sha256 over the scoring objective and every placement, or None for a plan without the contract.

    Approval records it; any later change of host, profile, path, table, column or row key makes
    the approval stale. Runtime state is not part of it and is never written into the plan.
    """
    if not has_placement_contract(plan):
        return None
    canonical = {"scoring_objective_id": plan.get("scoring_objective_id"),
                 "objectives": sorted(
                     ({"id": item.get("id"), "kind": item.get("kind"), "target_host": item.get("target_host"),
                       "flag_placement": item.get("flag_placement")}
                      for item in plan.get("objectives") or [] if isinstance(item, dict)),
                     key=lambda item: str(item["id"]))}
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_placement(plan: dict[str, Any], placement: Any) -> dict[str, Any]:
    """The placement, proven to be exactly what its whitelisted profile says for a host of this plan.

    Raises PlacementError otherwise. The planter runs this again before it writes anything.
    """
    if not isinstance(placement, dict):
        raise PlacementError("the plan has no flag placement")
    profile = PROFILES.get(str(placement.get("profile")))
    if profile is None or placement.get("kind") != profile["kind"]:
        raise PlacementError("the flag placement names no whitelisted profile")
    host = next((item for item in plan.get("hosts") or []
                 if isinstance(item, dict) and item.get("id") == placement.get("host")), None)
    if host is None:
        raise PlacementError("the flag placement names a host that is not in the plan")
    expected = file_placement(host) if profile["kind"] == "file" else db_row_placement(host)
    if expected is None or expected["profile"] != placement["profile"]:
        raise PlacementError("the flag placement profile does not fit the host's deployed image")
    if any(placement.get(key) != value for key, value in expected.items()):
        raise PlacementError("the flag placement differs from its whitelisted profile")
    return expected


def validate_profile(placement: Any) -> dict[str, Any]:
    """A placement a lab's round recorded at its first plant, checked against the whitelist constants only.

    Used when the lab is planted again: the editable plan may have changed since, the lab has not.
    """
    if not isinstance(placement, dict):
        raise PlacementError("the round has no flag placement")
    profile = PROFILES.get(str(placement.get("profile")))
    host = placement.get("host")
    if (profile is None or placement.get("kind") != profile["kind"] or not isinstance(host, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}", host)):
        raise PlacementError("the round's flag placement names no whitelisted profile")
    if profile["kind"] == "file":
        uid = placement.get("uid")
        if isinstance(uid, bool) or not isinstance(uid, int) or not 0 < uid < 2 ** 31:
            raise PlacementError("the round's file placement names no service user")
        expected = {"kind": "file", "profile": placement["profile"], "host": host, "path": profile["path"],
                    "mode": profile["mode"], "uid": uid}
    else:
        if placement.get("table") not in SYNTHETIC_TABLES:
            raise PlacementError("the round's flag placement names a table that is not synthetic")
        expected = {"kind": "db_row", "profile": placement["profile"], "host": host,
                    "database": profile["database"], "table": placement["table"], "column": profile["column"],
                    "row_key": profile["row_key"]}
    if any(placement.get(key) != value for key, value in expected.items()):
        raise PlacementError("the round's flag placement differs from its whitelisted profile")
    return expected


_OBJECTIVE_LOCATION_KEYS = ("flag_placement", "flag_placement_note", "target_host", "target_port", "target_data",
                            "path", "description", "rationale")


def hide_placement(value: Any) -> Any:
    """A JSON value as anyone but an instructor may see it: no flag placement and no host of the objective.

    Works on any response shape (a plan, a whole Scenario IR, a list of versions): every object that
    carries ``flag_placement`` loses its location fields, and plan notes that talk about the flag go.
    What is left of an objective is its id, kind and the key of the student-facing text.
    """
    if isinstance(value, list):
        return [hide_placement(item) for item in value]
    if not isinstance(value, dict):
        return value
    visible = {key: hide_placement(item) for key, item in value.items()}
    if "flag_placement" in visible:
        for key in _OBJECTIVE_LOCATION_KEYS:
            visible.pop(key, None)
    if "scoring_objective_id" in visible and isinstance(visible.get("notes"), list):
        visible["notes"] = [note for note in visible["notes"] if "flag" not in str(note).casefold()]
    return visible


def instructor_view(plan: Any) -> dict[str, Any] | None:
    """The scoring objective and its placement for the instructor pages; None without the flag contract."""
    objective = scoring_objective(plan)
    if objective is None:
        return None
    return {"objective_id": objective["id"], "kind": objective.get("kind"),
            "description": objective.get("description"), "target_host": objective.get("target_host"),
            "reachable": objective.get("reachable"), "flag_placement": copy.deepcopy(objective.get("flag_placement")),
            "flag_placement_note": objective.get("flag_placement_note")}
