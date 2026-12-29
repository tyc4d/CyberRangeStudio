"""Last line of defence: a platform flag, and where it is planted, never stay in text that is stored,
journalled, sent as progress or returned in an error.

The planter itself never puts a flag into a result, an error or a log line. This catches the paths it
does not own: an HTTP error body from PVE, a container log tail in failure diagnostics, a guest error
message. Guest stdout that the planter compares for the read-back is NOT passed through here.
"""
from __future__ import annotations

import contextlib
import contextvars
import re
from typing import Any

# Wider than the exact flag shape on purpose: a cut-off or mangled flag is scrubbed too.
PLATFORM_FLAG = re.compile(r"CR\{[0-9a-fA-F]{8,64}\}?")
EXACT_FLAG = re.compile(r"^CR\{[0-9a-f]{32}\}$")
MASK = "[FLAG REDACTED]"
# Free-form diagnostics (a guest error, a PVE error body, a container log tail) can also name the place:
# the fixed flag directory and file, the flag column and its row key in a statement.
# Also by shape: any key/value pair that a placement is made of (in JSON or Python text), the names of the
# synthetic tables, the profile ids and the fixed row key wherever they stand.
PLACEMENT = re.compile(
    r"/tmp/\.cr-exercise[^\s\"'`,;)]*|\.cr-exercise|exercise_note|\b9001\b|customer_records|app_accounts"
    r"|[a-z-]+-synthetic-row-v\d+|container-tmp-file-v\d+|flag_placement"
    r"|[\"'](?:host|table|column|row_key|path|profile|database|uid|target_host|target_data)[\"']\s*:\s*"
    r"(?:\"[^\"]*\"|'[^']*'|-?\d+|null|None)")
PLACE_MASK = "[FLAG LOCATION REDACTED]"


# Words that name where the flag of the scenario at hand is (its placement host, above all). Patterns cannot
# know them; the operation that handles the scenario sets them for its own thread, and every text that is
# scrubbed in that operation (records, journals, progress, errors) loses them.
_TERMS: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar("flag_place_terms", default=())


def place_terms(scenario_id: str) -> tuple[str, ...]:
    """The host ids (and tables) the scenario's flag placement names: in its plan now, and in every lab round."""
    terms: set[str] = set()
    try:
        from app import store, store_auth
        plan = (store.get(scenario_id) or {}).get("environment_plan") or {}
        for objective in plan.get("objectives") or []:
            placement = objective.get("flag_placement") if isinstance(objective, dict) else None
            if isinstance(placement, dict):
                terms.update(str(placement[key]) for key in ("host", "table") if placement.get(key))
                if objective.get("target_host"):
                    terms.add(str(objective["target_host"]))
        with store_auth._LOCK, store_auth._conn() as c:
            for (raw,) in c.execute("SELECT placement_json FROM flag_rounds WHERE scenario_id=? "
                                    "AND placement_json IS NOT NULL", (scenario_id,)).fetchall():
                import json
                placement = json.loads(raw)
                terms.update(str(placement[key]) for key in ("host", "table") if placement.get(key))
    except Exception:
        pass                    # the fixed patterns still apply
    return tuple(sorted(term for term in terms if term))


@contextlib.contextmanager
def placement_context(scenario_id: str | None):
    """Everything scrubbed inside this block also loses the names of this scenario's flag place."""
    token = _TERMS.set(place_terms(scenario_id) if scenario_id else ())
    try:
        yield
    finally:
        _TERMS.reset(token)


def scrub_text(value: str) -> str:
    cleaned = PLACEMENT.sub(PLACE_MASK, PLATFORM_FLAG.sub(MASK, value))
    terms = _TERMS.get()
    # Only free text: a value that is one bare identifier (a service name in a structured field) is data
    # the pages need, not a sentence about the flag.
    if terms and re.search(r"\s", cleaned):
        for term in terms:
            cleaned = re.sub(rf"(?<![A-Za-z0-9_.-]){re.escape(term)}(?![A-Za-z0-9_-])", PLACE_MASK, cleaned)
    return cleaned


def scrub(value: Any) -> Any:
    """The same JSON-like value with every platform flag masked, in keys and in values."""
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, dict):
        return {(scrub_text(key) if isinstance(key, str) else key): scrub(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(scrub(item) for item in value) if isinstance(value, tuple) else [scrub(item) for item in value]
    return value
