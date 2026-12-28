"""Seed a stored real analysis result into the QA store, without an LLM call. Prints the new scenario id.
usage: CR_DATA_DIR=<qa data dir> qa_seed.py <ir.json> [name]   Everything after analysis is removed, so later stages run for real."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not os.environ.get("CR_DATA_DIR"):
    sys.exit("CR_DATA_DIR is required")
sys.path[:0] = [str(ROOT / "apps/api"), str(ROOT / "packages/contracts")]
from app import store  # noqa: E402

ir = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for key in ("environment_plan", "deployments", "validation", "fidelity"):
    ir.pop(key, None)
# Files from before quotes were graded: the API shows such quotes as "未分級" and then refuses to save that value
# (app/routers/scenario.py). Grade them "none" here (no verified match) so later stages can be tested.
for quote in ir.get("evidence", []):
    if quote.get("quote_match") not in ("exact", "strong", "partial", "none"):
        quote["quote_match"] = "none"
ir["id"] = store.new_id()
ir["name"] = sys.argv[2] if len(sys.argv) > 2 else f"qa-eval SEEDED (no LLM) {Path(sys.argv[1]).parent.name}"
print(store.create(ir)["id"])
