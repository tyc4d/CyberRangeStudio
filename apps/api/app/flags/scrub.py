"""Last line of defence: a platform flag, and where it is planted, never stay in text that is stored,
journalled, sent as progress or returned in an error.

The planter itself never puts a flag into a result, an error or a log line. This catches the paths it
does not own: an HTTP error body from PVE, a container log tail in failure diagnostics, a guest error
message. Guest stdout that the planter compares for the read-back is NOT passed through here.
"""
from __future__ import annotations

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


def scrub_text(value: str) -> str:
    return PLACEMENT.sub(PLACE_MASK, PLATFORM_FLAG.sub(MASK, value))


def scrub(value: Any) -> Any:
    """The same JSON-like value with every platform flag masked, in keys and in values."""
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, dict):
        return {(scrub_text(key) if isinstance(key, str) else key): scrub(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(scrub(item) for item in value) if isinstance(value, tuple) else [scrub(item) for item in value]
    return value
