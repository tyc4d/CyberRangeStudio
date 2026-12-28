#!/usr/bin/env python3
"""Baseline report completeness over real CTI sources, driven through a RUNNING CyberRange API.

Uses the same calls as the web UI, in the same order:
  POST /api/ingest/extract -> POST /api/ingest/analyze -> POST /api/planning/{id}/dependencies
  -> POST /api/planning/{id}/topology -> GET /api/planning/{id}/inventory -> POST /api/iac/{id}/generate
  -> GET /api/validate/{id}/report -> GET /api/poc/{id}/report
It never approves a topology and never calls a deploy route, so nothing is started on any backend.
Every row comes from a real run. Raw responses are kept beside the results; failed calls are recorded, not hidden.

  run:    qa_completeness_eval.py run --sources FILE --out DIR [--api URL] [--only id,id] [--workers N]
  replay: same, but the analysis step loads an earlier eval's stored output instead of calling the LLM. Needs CR_DATA_DIR
          of that API and its venv python. Every stage after analysis is a real API call. Rows say "cached-replay".
  score:  qa_completeness_eval.py score --out DIR      (recompute rows from the saved raw responses, no API calls)
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import mimetypes
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = ["/api/ingest/extract", "/api/ingest/analyze", "/api/planning/{scenario_id}/dependencies",
            "/api/planning/{scenario_id}/topology", "/api/planning/{scenario_id}/inventory",
            "/api/iac/{scenario_id}/generate", "/api/validate/{scenario_id}/report", "/api/poc/{scenario_id}/report"]


def call(api: str, method: str, path: str, body=None, file: Path | None = None, timeout: int = 600):
    headers, data = {}, None
    if file is not None:
        boundary = uuid.uuid4().hex
        ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        data = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file.name}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n").encode() + file.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif method == "POST":
        data = json.dumps(body or {}).encode()
        headers["Content-Type"] = "application/json"
    t0 = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(api + path, data, headers, method=method), timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except Exception as e:  # connection refused, timeout
        return {"status": 0, "ms": int((time.time() - t0) * 1000), "body": f"{type(e).__name__}: {e}"}
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = raw.decode("utf-8", "replace")[:2000]
    return {"status": status, "ms": int((time.time() - t0) * 1000), "body": parsed}


def replay_ir(src: dict) -> Path:
    """Stored analysis output of an earlier eval. Fixed precedence for every source, never chosen by result."""
    trees = ROOT.parent
    for f in (trees / f"eval-100/reports/eval-100/runs/{src['id']}/01-ir.json",
              trees / f"eval-200/reports/eval/runs-200/{src['id']}/01-ir.json",
              trees / f"eval-200/reports/eval/runs/{src['id']}/run-1/01-ir.json"):
        if f.is_file():
            return f
    raise FileNotFoundError(f"no stored analysis for {src['id']}")


def run_one(api: str, src: dict, out: Path, replay: bool = False) -> str:
    raw = {"source": src, "analysis_mode": "cached-replay" if replay else "fresh", "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "calls": {}}
    c = raw["calls"]

    def finish(msg):
        (out / "raw").mkdir(parents=True, exist_ok=True)
        (out / "raw" / f"{src['id']}.json").write_text(json.dumps(raw, ensure_ascii=False, indent=1))
        return f"{src['id']}: {msg}"

    ex = call(api, "POST", "/api/ingest/extract", file=(ROOT / src["path"]).resolve())
    if ex["status"] != 200:
        c["extract"] = ex
        return finish("extract failed")
    b = ex["body"]
    c["extract"] = {**ex, "body": {k: v for k, v in b.items() if k not in ("content", "upload_token")}}
    raw["mentions_pii"] = bool(PII.search(b["content"]))
    if replay:
        f = replay_ir(src)
        raw["analysis_origin"] = {"file": str(f.relative_to(ROOT.parent)), "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
                                  "date": json.loads(f.read_text()).get("created_at")}
        p = subprocess.run([sys.executable, str(ROOT / "scripts/qa_seed.py"), str(f), f"qa-eval REPLAY {src['id']}"], capture_output=True, text=True)
        if p.returncode:
            c["seed"] = {"status": 0, "ms": 0, "body": p.stderr[-800:]}
            return finish("seed failed")
        return stages(api, raw, p.stdout.strip(), finish)
    req = {"input_kind": b["input_kind"], "content": b["content"], "method": "single_pass", "name": f"qa-eval {src['id']}"}
    if b.get("upload_token"):
        req["upload_token"] = b["upload_token"]
    c["analyze"] = call(api, "POST", "/api/ingest/analyze", req)
    sid = c["analyze"]["body"].get("id") if c["analyze"]["status"] == 200 else None
    if not sid:
        return finish(f"analyze failed HTTP {c['analyze']['status']}")
    return stages(api, raw, sid, finish)


def stages(api: str, raw: dict, sid: str, finish) -> str:
    c = raw["calls"]
    raw["scenario_id"] = sid
    for key, method, path in [("dependencies", "POST", f"/api/planning/{sid}/dependencies"),
                              ("topology", "POST", f"/api/planning/{sid}/topology"),
                              ("inventory", "GET", f"/api/planning/{sid}/inventory"),
                              ("iac", "POST", f"/api/iac/{sid}/generate"),
                              ("validation_report", "GET", f"/api/validate/{sid}/report"),
                              ("poc_report", "GET", f"/api/poc/{sid}/report"),
                              ("scenario", "GET", f"/api/scenario/{sid}")]:
        c[key] = call(api, method, path)
    return finish(f"{sid} " + " ".join(f"{k}={v['status']}" for k, v in c.items()))


# ---- scoring -------------------------------------------------------------------------------------------------------
PII = re.compile(r"\bPII\b|\bPHI\b|personally identif|personal(?:ly)? (?:data|information|record)|social security|\bSSN|"
                 r"(?:customer|consumer|patient|employee|user|citizen|donor|student|cardholder)s?['’]?s? (?:\w+ )?(?:data|record|information|detail)|"
                 r"credit card|payment card|health record|medical record|date of birth", re.I)
DB = re.compile(r"database|\bdb\b|\bsql\b|mysql|mssql|postgres|mariadb|oracle db|mongodb|redis|data ?store|data warehouse", re.I)
# Attacker-owned machines only. "databases accessed by attackers" is a victim host.
ATTACKER = re.compile(r"^(?:attacker|adversary|threat actor)\b|used by (?:the )?(?:threat actor|attacker)|\bc2\b|command.and.control", re.I)
NOT_DATASTORE = re.compile(r"ntds|active directory", re.I)  # a credential store file, not an application database


def text_of(ir, entity):
    """The entity's own fields plus the quotes it cites."""
    quotes = {e["id"]: e.get("quote") or "" for e in ir.get("evidence", [])}
    own = [str(entity.get(k) or "") for k in ("name", "role", "description", "type", "image_hint", "configuration")]
    return " ".join(own + [quotes.get(r, "") for r in entity.get("evidence_refs", []) or []])


def score(raw: dict) -> dict:
    c, errors = raw["calls"], []
    for k, v in c.items():
        # 404 on the validation report only means "never deployed", which this eval does on purpose.
        if v["status"] != 200 and not (k == "validation_report" and v["status"] == 404):
            detail = v["body"].get("detail") if isinstance(v["body"], dict) else v["body"]
            if isinstance(detail, dict):
                detail = detail.get("errors") or detail
            errors.append({"stage": k, "http": v["status"], "detail": detail})
    ir = c.get("scenario", {}).get("body") if c.get("scenario", {}).get("status") == 200 else None
    row = {"source": raw["source"]["id"], "title": raw["source"]["title"], "url": raw["source"].get("url"),
           "control": bool(raw["source"].get("control")), "scenario_id": raw.get("scenario_id"),
           "analysis_mode": raw["analysis_mode"], "analysis_origin": raw.get("analysis_origin")}
    if ir is None:
        return {**row, "completed": False, "host_count": None, "has_pii_database": None, "attack_point_count": None,
                "deployable": False, "report_sections_present": [], "epistemic_mix": None, "errors": errors}
    plan = ir.get("environment_plan") or {}
    victims = [h for h in plan.get("hosts", []) if h.get("id") != "attacker" and not ATTACKER.search(str(h.get("role") or ""))]
    actions = ir.get("actions", [])
    victim_ids = {h["id"] for h in victims}
    iac = c.get("iac", {})
    report = (iac.get("body") or {}).get("report") if iac.get("status") == 200 else None

    dbs, pii, pii_hosts = [], [], set()
    for kind in ("hosts", "services"):
        for e in ir.get(kind, []):
            # Whether it IS a datastore is judged on its own name/role, never on a quote that merely mentions one.
            label = f"{e.get('name') or ''} {e.get('role') or ''}"
            if not DB.search(label) or NOT_DATASTORE.search(label):
                continue
            dbs.append(f"{kind}:{e['id']}:{e.get('name') or e.get('role')}")
            hid = e["id"] if kind == "hosts" else e.get("host_ref")
            blob = text_of(ir, e) + " " + " ".join(text_of(ir, a) for a in actions if a.get("target_host_ref") == hid)
            if hid in victim_ids and PII.search(blob):
                pii.append(dbs[-1])
                pii_hosts.add(hid)
    mix = {"supported": 0, "inferred": 0, "composed": 0, "insufficient": 0, "absent": 0}
    for kind in ("actions", "relations", "hosts", "services", "artifacts"):
        for e in ir.get(kind, []):
            s = e.get("epistemic_status")
            if s:
                mix[s] = mix.get(s, 0) + 1
    for e in plan.get("hosts", []) + plan.get("connections", []):
        if e.get("epistemic_status") == "composed":
            mix["composed"] += 1
    poc = c.get("poc_report", {})
    poc = poc["body"] if poc.get("status") == 200 and isinstance(poc.get("body"), dict) else {}
    sections = {"actions": actions, "relations": ir.get("relations"), "hosts": ir.get("hosts"), "services": ir.get("services"),
                "artifacts": ir.get("artifacts"), "indicators": ir.get("indicators"), "commands": ir.get("commands"),
                "evidence": ir.get("evidence"), "missing_items": ir.get("missing_items"),
                "topology.victim_hosts": victims, "topology.connections": plan.get("connections"),
                "topology.access_rules": plan.get("access_rules"), "iac.compose": report,
                "validation_report": c.get("validation_report", {}).get("status") == 200}
    sections.update({f"fidelity.{k}": v for k, v in poc.items() if k not in ("scenario_id", "run_at", "deployment_id")})
    targeted = {a["target_host_ref"] for a in actions if a.get("target_host_ref") in victim_ids}
    return {**row, "completed": True,
            "host_count": len(victims), "extracted_host_count": len(ir.get("hosts", [])),
            "deployed_host_count": sum(1 for h in victims if h.get("deployable") is not False) if report else 0,
            "deployed_components": [f"{h['id']}={h.get('image_hint')}{' (substitute)' if h.get('substitute_for') else ''}" for h in victims if h.get("deployable") is not False] if report else [],
            "vulnerable_component_deployed": bool(report) and any(str(h.get("image_hint") or "").startswith("vuln-") and h.get("deployable") is not False for h in victims),
            "service_count": len(ir.get("services", [])), "action_count": len(actions),
            "source_mentions_pii": raw["mentions_pii"], "has_database": bool(dbs), "databases": dbs,
            "has_pii_database": bool(pii),
            "pii_database_deployed": bool(report) and any(h["id"] in pii_hosts and h.get("deployable") is not False for h in victims),
            "attack_point_count": len(targeted),
            "actions_without_target": sum(1 for a in actions if a.get("target_host_ref") not in victim_ids),
            "deployable": bool(report and report.get("deployable")),
            "report_sections_present": sorted(k for k, v in sections.items() if v),
            "report_sections_empty": sorted(k for k, v in sections.items() if not v),
            "epistemic_mix": mix, "errors": errors}


def points(r: dict) -> int:
    """0-8. One point for each item a complete lab should have."""
    return sum(map(bool, (r["host_count"] > 1, r["attack_point_count"] > 1, "topology.connections" in r["report_sections_present"],
                          not r["actions_without_target"], r["has_pii_database"], r["pii_database_deployed"], r["deployable"],
                          r["vulnerable_component_deployed"])))


def scorecard(rows: list[dict]) -> str:
    done = [r for r in rows if r["completed"] and not r["control"]]
    n = len(done)
    if not n:
        return "# Report completeness scorecard\n\nNo completed rows.\n"
    pct = lambda k: (lambda c: f"{c}/{n} ({100 * c / n:.0f}%)")(sum(1 for r in done if (k(r) if callable(k) else r[k])))
    avg = lambda k: f"{sum(r[k] for r in done) / n:.2f}"
    ranked = sorted(done, key=lambda r: (points(r), r["host_count"], r["attack_point_count"], r["source"]))
    mix = {k: sum(r["epistemic_mix"].get(k, 0) for r in done) for k in ("supported", "inferred", "composed", "insufficient", "absent")}
    pii = [r for r in done if r["source_mentions_pii"]]
    yn = lambda v: "yes" if v else "no"
    table = lambda rs: "\n".join(["| Source | Points /8 | Hosts | Deployed | Attack points | PII DB | Deployable | Components deployed |", "|---|---|---|---|---|---|---|---|"] + [
        f"| {r['source']} | {points(r)} | {r['host_count']} | {r['deployed_host_count']} | {r['attack_point_count']} | {yn(r['has_pii_database'])} | {yn(r['deployable'])} | {', '.join(r['deployed_components']) or '-'} |" for r in rs])
    return f"""# Report completeness scorecard (baseline, before enrichment)

Rows: {n} real sources ({sum(r['analysis_mode'] == 'cached-replay' for r in done)} cached-replay, {sum(r['analysis_mode'] == 'fresh' for r in done)} fresh), plus {sum(r['control'] for r in rows)} control not counted. Failed or incomplete: {sum(not r['completed'] for r in rows)}.
Generated by `scripts/qa_completeness_eval.py score`. Read `README.md` in this folder for limits and definitions.

| Measure | Result |
|---|---|
| Average victim hosts in the topology | {avg('host_count')} |
| Average victim hosts that would deploy | {avg('deployed_host_count')} |
| More than one victim host would deploy | {pct(lambda r: r['deployed_host_count'] > 1)} |
| PII database in the scenario | {pct('has_pii_database')} |
| PII database would deploy | {pct('pii_database_deployed')} |
| PII database, among the {len(pii)} sources that mention personal data | {sum(r['has_pii_database'] for r in pii)}/{len(pii)} |
| Deployable (IaC generated) | {pct('deployable')} |
| A vulnerable image would deploy | {pct('vulnerable_component_deployed')} |
| More than one attack point | {pct(lambda r: r['attack_point_count'] > 1)} |
| Topology has at least one connection | {pct(lambda r: 'topology.connections' in r['report_sections_present'])} |
| Actions with no target host in the topology | {sum(r['actions_without_target'] for r in done)}/{sum(r['action_count'] for r in done)} |
| Epistemic mix, all entities | {', '.join(f'{k} {v}' for k, v in mix.items())} |

## 5 weakest
{table(ranked[:5])}

## 5 strongest
{table(ranked[::-1][:5])}

## All rows
{table(ranked[::-1])}
"""


def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["run", "replay", "score"])
    p.add_argument("--sources", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--api", default="http://127.0.0.1:8111")
    p.add_argument("--only", default="")
    p.add_argument("--workers", type=int, default=3)
    a = p.parse_args()
    if a.mode in ("run", "replay"):
        spec = call(a.api, "GET", "/openapi.json")["body"]["paths"]
        missing = [x for x in REQUIRED if x not in spec]
        if missing:
            raise SystemExit(f"API lacks routes: {missing}")
        only = set(filter(None, a.only.split(",")))
        srcs = [s for s in json.loads(a.sources.read_text()) if not only or s["id"] in only]
        before = call(a.api, "GET", "/api/budget")["body"]
        with cf.ThreadPoolExecutor(a.workers) as pool:
            for f in cf.as_completed([pool.submit(run_one, a.api, s, a.out, a.mode == "replay") for s in srcs]):
                print(f.result(), flush=True)
        after = call(a.api, "GET", "/api/budget")["body"]
        print(f"spend estimate: ${after['est_total_usd'] - before['est_total_usd']:.4f}, {after['calls'] - before['calls']} calls")
    rows = [score(json.loads(f.read_text())) for f in sorted((a.out / "raw").glob("*.json"))]
    (a.out / "report-completeness.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
    (a.out / "SCORECARD.md").write_text(scorecard(rows))
    print(f"{len(rows)} rows")


if __name__ == "__main__":
    main()
