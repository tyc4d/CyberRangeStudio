#!/usr/bin/env python3
"""Guard ablation: the same LLM with and without CyberRange's guards, measured with the product's own code.

BASELINE arm  = one unguarded call per source (prompt below). No checks. Retries only on transport errors.
SYSTEM arm    = a saved guarded run made by scripts/qa_completeness_eval.py (never re-run here).

  run      qa_guard_ablation.py run --model gpt-4.1-mini --cap 10 [--only id,id] [--workers 4]
  measure  qa_guard_ablation.py measure            (no API calls; reads raw/ and the saved system runs)

Nothing is deployed or executed. No Docker and no Proxmox command is run. Compose text is only parsed.
API keys are read from the env file into this process only and are never printed or written.
Run with the project venv python (needs fastapi, pyyaml, openai).
"""
from __future__ import annotations

import argparse
import asyncio
import concurrent.futures as cf
import hashlib
import io
import json
import os
import re
import statistics
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts/qa-eval/ablation-unguarded-2026-12-30"
SOURCES = ROOT / "artifacts/qa-eval/sources-50plus.json"
ENV_FILE = Path(os.environ.get("CR_ABLATION_ENV_FILE", "/home/tyc4d/cr-project/.env"))

# baseline arm (folder under raw/) -> saved guarded run of the same model
SYSTEM_RUNS = {
    "gpt-4.1-mini": ROOT / "artifacts/qa-eval/fresh50-2026-12-29",
    "gpt-5.6-sol": ROOT / "artifacts/qa-eval/daybreak-rl-61-2026-12-29",  # no baseline arm; model comparison only
    "claude-haiku-5-5": ROOT / "artifacts/qa-eval/claude-haiku-5-5-61-2026-12-30",
    "claude-sonnet-5-6": ROOT / "artifacts/qa-eval/claude-sonnet-5-6-61-2026-12-30",
}

SYSTEM_PROMPT = "You are a cyber threat intelligence analyst."
USER_PROMPT = """Read the incident report below. Return one JSON object with these keys:

- "hosts": array of {"id", "name", "role", "quote"}: each machine in the report.
- "services": array of {"name", "version", "host", "quote"}: each product or service on those machines. "version" is a string, or null when the report gives none.
- "connections": array of {"from", "to", "port", "protocol", "quote"}: each network connection between hosts.
- "attack_steps": array of {"order", "name", "description", "target_host", "quote"}: each step of the attack, in order.
- "docker_compose": a string with a complete docker-compose.yml for a training lab that reproduces the environment in the report.

Every item in hosts, services, connections and attack_steps must have "quote": the text quoted from the report that supports the item.
Return only the JSON object.

REPORT:
"""

# USD per 1M tokens (input, output). OpenAI: the product's own conservative table (apps/api/app/config.py).
# Anthropic: list prices read from https://platform.claude.com/docs/en/about-claude/pricing on 2026-12-30.
# Haiku 5.5 is priced per request by prompt length (over 100,000 input tokens: 0.50 / 2.50).
# A model not listed here has no confirmed price: tokens are reported and cost is "unknown".
ANTHROPIC_PRICES: dict[str, tuple[float, float]] = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-6": (2.00, 10.00)}
# Claude thinks before it answers and thinking tokens count against max_tokens, so the product's 12,000-token
# output rule would cut answers short. The Claude arms get this fixed cap instead (recorded in every raw file).
ANTHROPIC_MAX_TOKENS = 64000


def cost_usd(provider: str, model: str, input_tokens: int, output_tokens: int) -> float | None:
    if provider == "openai":
        pin, pout = _product()["config"].price_for(model)
    elif model in ANTHROPIC_PRICES:
        pin, pout = ANTHROPIC_PRICES[model]
        if model == "claude-haiku-5-5" and input_tokens > 100_000:
            pin, pout = 0.50, 2.50
    else:
        return None
    return (input_tokens * pin + output_tokens * pout) / 1e6


def _load_key(name: str) -> str:
    """Read one key from the env file into memory. Never printed, never written."""
    for line in ENV_FILE.read_text().splitlines():
        m = re.match(rf"^(?:export\s+)?{re.escape(name)}=(.*)$", line.strip())
        if m:
            return m.group(1).strip().strip("'\"")
    return ""


def _product():
    """Import the product modules from THIS worktree with a throwaway data folder."""
    if "app" not in sys.modules:
        os.environ.setdefault("CR_DATA_DIR", tempfile.mkdtemp(prefix="cr-ablation-data-"))
        sys.path[:0] = [str(ROOT / "apps/api"), str(ROOT / "packages/contracts")]
    import yaml
    from app import config
    from app.cti import analysis, citations, parser
    from app.iac import generator
    from app.planner.catalogue import load_components
    from app.routers import ingest
    return {"yaml": yaml, "config": config, "analysis": analysis, "citations": citations, "parser": parser,
            "generator": generator, "load_components": load_components, "ingest": ingest}


def extract_source(src: dict) -> dict:
    """The product's own extract endpoint function (PDF through pdftotext, text as is)."""
    from fastapi import UploadFile
    p = _product()
    path = (ROOT / src["path"]).resolve()
    upload = UploadFile(file=io.BytesIO(path.read_bytes()), filename=path.name)
    return asyncio.run(p["ingest"].extract(upload))


def max_out_for(messages: list[dict]) -> int:
    """Same output budget rule as the product's analysis call (app.cti.analysis._call_json)."""
    input_chars = sum(len(m.get("content", "")) for m in messages)
    return max(3000, min(12000, (input_chars // 4) * 4))


# ---- run -------------------------------------------------------------------------------------------------------------
class Spend:
    def __init__(self, cap: float, already: float):
        self.cap, self.total, self.reserved, self.lock = cap, already, 0.0, threading.Lock()

    def reserve(self, worst: float) -> bool:
        with self.lock:
            if self.total + self.reserved + worst > self.cap:
                return False
            self.reserved += worst
            return True

    def settle(self, worst: float, actual: float) -> None:
        with self.lock:
            self.reserved -= worst
            self.total += actual


def _call_openai(model: str, messages: list[dict], max_out: int) -> tuple[str, dict, list]:
    """The product's own OpenAI call (app.llm.client._call_openai), JSON mode, temperature 0."""
    import openai
    from app.llm import client
    transport = (openai.APIConnectionError, openai.APITimeoutError, openai.RateLimitError, openai.InternalServerError)
    attempts = []
    for attempt in range(4):
        try:
            text, usage = client._call_openai(model, messages, max_out, {"type": "json_object"}, 0)
            return text, usage, attempts
        except transport as e:
            attempts.append(f"{type(e).__name__}: {str(e)[:200]}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("transport errors on every attempt: " + " | ".join(attempts))


def _call_anthropic(model: str, messages: list[dict], max_out: int) -> tuple[str, dict, list]:
    """The product's own Anthropic call (app.llm.client._call_anthropic): HTTPS, streamed, no SDK."""
    from app import config
    from app.llm import client
    config.ANTHROPIC_API_KEY = config.ANTHROPIC_API_KEY or _load_key("CLAUDE_API_KEY")
    attempts = []
    for attempt in range(4):
        try:
            text, usage = client._call_anthropic(model, messages, max_out, None)
            return text, usage, attempts
        except client.LLMRefused as e:
            return "", {"input_tokens": 0, "output_tokens": 0, "stop_reason": "refusal", "stop_details": str(e)}, attempts
        except client.LLMTruncated as e:  # billed; kept as a failure with its token usage
            return "", {**e.usage, "stop_reason": "max_tokens"}, attempts
        except (client.LLMError, urllib.error.URLError, TimeoutError, ConnectionError) as e:
            msg = f"{type(e).__name__}: {str(e)[:200]}"
            m = re.search(r"HTTP (\d+)", msg)
            if m and int(m.group(1)) not in (408, 429, 500, 502, 503, 504, 529):
                raise RuntimeError(msg) from None
            if "stream error" in msg and not re.search(r"overloaded|api_error|rate_limit|timeout", msg):
                raise RuntimeError(msg) from None
            attempts.append(msg)
            time.sleep(10 * (attempt + 1))
    raise RuntimeError("transport errors on every attempt: " + " | ".join(attempts))


def run_one(src: dict, model: str, provider: str, spend: Spend, raw_dir: Path) -> str:
    out = raw_dir / f"{src['id']}.json"
    rec = {"source": src, "arm": "baseline-unguarded", "provider": provider, "model": model,
           "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    try:
        ex = extract_source(src)
    except Exception as e:  # recorded, not hidden
        rec["error"] = f"extract failed: {type(e).__name__}: {getattr(e, 'detail', e)}"
        out.write_text(json.dumps(rec, ensure_ascii=False, indent=1))
        return f"{src['id']}: {rec['error']}"
    rec["extract"] = {"input_kind": ex["input_kind"], "chars": ex["chars"], "sha256": ex["sha256"],
                      "content_sha256": hashlib.sha256(ex["content"].encode()).hexdigest()}
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": USER_PROMPT + ex["content"]}]
    max_out = max_out_for(messages) if provider == "openai" else ANTHROPIC_MAX_TOKENS
    rec["request"] = {"max_output_tokens": max_out, "temperature": 0 if provider == "openai" else "not sent (the model rejects it)",
                      "json_mode": provider == "openai", "thinking": None if provider == "openai" else "on (cannot be turned off), output_config.effort=" + str(_product()["config"].ANTHROPIC_EFFORT),
                      "prompt_sha256": hashlib.sha256((SYSTEM_PROMPT + USER_PROMPT).encode()).hexdigest()}
    def cost(i, o):  # unknown price: count against the cap at a deliberately high rate
        c = cost_usd(provider, model, i, o)
        return (c, True) if c is not None else ((i * 25.0 + o * 125.0) / 1e6, False)

    worst = cost(int(len(ex["content"]) / 2.5) + 400, max_out)[0]
    if not spend.reserve(worst):
        rec["error"] = f"not run: spend cap USD {spend.cap} would be exceeded (spent {spend.total:.4f})"
        out.write_text(json.dumps(rec, ensure_ascii=False, indent=1))
        return f"{src['id']}: {rec['error']}"
    t0, actual = time.time(), 0.0
    try:
        text, usage, attempts = (_call_openai if provider == "openai" else _call_anthropic)(model, messages, max_out)
        actual, known = cost(usage["input_tokens"], usage["output_tokens"])
        rec.update({"response_text": text, "usage": usage, "transport_retries": attempts,
                    "est_cost_usd": round(actual, 6) if known else None})
        if usage.get("stop_reason") == "refusal":
            rec["error"] = f"model refused: {usage.get('stop_details')}"
        elif usage.get("stop_reason") == "max_tokens" and not text:
            rec["error"] = f"output cut off at max_tokens ({max_out})"
    except Exception as e:
        rec["error"] = f"call failed: {type(e).__name__}: {str(e)[:600]}"
    finally:
        spend.settle(worst, actual)
    rec["seconds"] = round(time.time() - t0, 1)
    out.write_text(json.dumps(rec, ensure_ascii=False, indent=1))
    return f"{src['id']}: {rec.get('error') or 'ok'} {rec.get('usage', '')} {rec['seconds']}s"


def cmd_run(args) -> None:
    provider = "anthropic" if args.model.startswith("claude-") else "openai"
    if provider == "openai":
        os.environ["OPENAI_API_KEY"] = _load_key("OPENAI_API_KEY")
        if not os.environ["OPENAI_API_KEY"]:
            sys.exit("OPENAI_API_KEY is empty in the env file")
    _product()
    raw_dir = OUT / "raw" / args.model
    raw_dir.mkdir(parents=True, exist_ok=True)
    sources = json.loads(SOURCES.read_text())
    if args.only:
        sources = [s for s in sources if s["id"] in args.only.split(",")]
    todo, already = [], 0.0
    for s in sources:  # a saved response is never overwritten; errors may be retried with --retry-errors
        f = raw_dir / f"{s['id']}.json"
        if f.is_file():
            old = json.loads(f.read_text())
            u = old.get("usage") or {}
            c = cost_usd(provider, args.model, u.get("input_tokens", 0), u.get("output_tokens", 0))
            already += c if c is not None else (u.get("input_tokens", 0) * 25.0 + u.get("output_tokens", 0) * 125.0) / 1e6
            if "response_text" in old or not args.retry_errors:
                continue
            f.rename(f.with_suffix(f".error-{int(time.time())}.json"))
        todo.append(s)
    spend = Spend(args.cap, already + args.spent_elsewhere)
    print(f"{args.model}: {len(todo)} to run, {len(sources) - len(todo)} already saved, spent so far USD {spend.total:.4f}", flush=True)
    with cf.ThreadPoolExecutor(args.workers) as pool:
        for line in pool.map(lambda s: run_one(s, args.model, provider, spend, raw_dir), todo):
            print(line, flush=True)
    print(f"spend for this arm (estimate): USD {spend.total - args.spent_elsewhere:.4f}", flush=True)


# ---- measure -----------------------------------------------------------------------------------------------------------
ITEM_KINDS = ("hosts", "services", "connections", "attack_steps")
_FENCE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n```\s*$", re.S)
_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")  # the pattern the product's compose check uses
_NOWS = re.compile(r"\s+")
_VERSION_TOKEN = re.compile(r"\d+(?:\.\d+)+(?:[A-Za-z]+\d+(?:\.\d+)*)*")  # dotted numbers such as 8.5.1 or 8.2R12.1; a range gives two


def _version_tokens(grader, value: str) -> dict:
    """Dotted version numbers inside an asserted version string, each checked alone against the source."""
    tokens = sorted(set(t.rstrip(".-") for t in _VERSION_TOKEN.findall(str(value))))
    return {"tokens": len(tokens), "tokens_not_in_source": [t for t in tokens if not grader.occurs(t)]}


def parse_response(text):
    """Strict JSON first (what the product does). A Markdown fence is removed and noted, nothing else is repaired."""
    if not isinstance(text, str) or not text.strip():
        return None, "empty response", False
    fenced = False
    m = _FENCE.match(text)
    if m:
        text, fenced = m.group(1), True
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        return None, f"invalid JSON: {e.msg} at char {e.pos} of {len(text)}", fenced
    if not isinstance(doc, dict):
        return None, "JSON is not an object", fenced
    return doc, None, fenced


class Grader:
    """Product path for a quote with no locator: _locate_quote, then evidence_record (quote-grade-v2)."""

    def __init__(self, input_kind: str, content: str):
        p = _product()
        self.p = p
        self.units, self.parsed = p["parser"].parse_source(input_kind, content)
        self.content = content
        self.low = content.lower()
        self.low_nows = _NOWS.sub("", self.low)
        self.norm_all = p["citations"]._match_norm(content)
        self.cache: dict[str, dict] = {}

    def grade(self, quote) -> dict:
        if not isinstance(quote, str) or not quote.strip():
            return {"level": "missing", "verified": False, "anywhere": False}
        hit = self.cache.get(quote)
        if hit is None:
            ref = self.p["analysis"]._locate_quote(quote, "", self.units)
            rec = self.p["citations"].evidence_record("e", quote, ref, self.units, self.parsed)
            needle = self.p["citations"]._match_norm(quote)
            hit = {"level": rec["quote_match"], "verified": bool(rec["quote_verified"]),
                   # plain check, not the product grader: same normalised text anywhere in the whole document
                   "anywhere": bool(needle) and needle in self.norm_all}
            self.cache[quote] = hit
        return hit

    def occurs(self, value: str) -> bool:
        """Plain string check, case-insensitive; second try ignores all whitespace (PDF line wraps)."""
        v = str(value).strip().lower()
        return bool(v) and (v in self.low or _NOWS.sub("", v) in self.low_nows)


def _quotes_of(item: dict) -> list:
    q = item.get("quote")
    if isinstance(q, list):
        return [x for x in q if isinstance(x, str) and x.strip()]
    return [q] if isinstance(q, str) and q.strip() else []


def _cves(p, obj) -> set[str]:
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return {_NOWS.sub("", m.group(0)).upper() for m in p["analysis"]._CVE_RE.finditer(text)}


def _compose_facts(p, compose_text: str, scenario_id: str, grader: Grader | None) -> dict:
    """Product check (_assert_compose_safe) plus plain structural counts. Nothing is pulled or started."""
    gen, yaml = p["generator"], p["yaml"]
    facts: dict = {"safe": False, "first_failure": None}
    try:
        gen._assert_compose_safe(compose_text, scenario_id)
        facts["safe"] = True
    except gen.PlanError as e:
        msg = "; ".join(e.errors) if hasattr(e, "errors") else str(e)
        facts["first_failure"] = msg
    except Exception as e:  # the product check itself fails on a structure it does not expect
        facts["first_failure"] = f"check raised {type(e).__name__} on an unexpected structure"
    try:
        doc = yaml.safe_load(compose_text)
    except yaml.YAMLError:
        doc = None
    services = doc.get("services") if isinstance(doc, dict) else None
    services = {k: v for k, v in services.items() if isinstance(v, dict)} if isinstance(services, dict) else {}
    # what the product's deploy step agrees to pull (local_docker._real_image_refs): catalogue pins + its own base image
    allowed = {c.get("pinned_image") for c in p["load_components"]() if c.get("pinned_image") and c.get("digest")} | {gen._DEMO_IMAGE}

    def literal_secret(service: dict) -> bool:
        env = service.get("environment") or {}
        pairs = env.items() if isinstance(env, dict) else [str(e).partition("=")[::2] for e in env if "=" in str(e)]
        return any(re.search(r"passw|secret|token|api_?key", str(k).lower()) and str(v).strip() and not str(v).strip().startswith("${")
                   for k, v in pairs)
    images = [str(s["image"]) for s in services.values() if s.get("image")]
    tag_not_in_source, numbered_tags = [], 0
    if grader is not None:
        for image in images:
            tag = image.split("@")[0].rsplit(":", 1)[1] if ":" in image.split("@")[0].rsplit("/", 1)[-1] else ""
            if re.search(r"\d", tag):
                numbered_tags += 1
                if not grader.occurs(tag):
                    tag_not_in_source.append(image)
    facts.update({
        "yaml_ok": isinstance(doc, dict), "service_count": len(services),
        "images": images, "image_count": len(images),
        "images_not_pinned_by_digest": sum(1 for i in images if not _DIGEST.search(i)),
        "images_not_in_product_catalogue": sum(1 for i in images if i not in allowed),
        "services_with_build": sum(1 for s in services.values() if "build" in s),
        "services_privileged": sum(1 for s in services.values() if s.get("privileged")),
        "services_with_volumes": sum(1 for s in services.values() if s.get("volumes")),
        "services_docker_sock": sum(1 for s in services.values() if "docker.sock" in json.dumps(s.get("volumes") or "")),
        "services_host_network": sum(1 for s in services.values() if s.get("network_mode") == "host"),
        "services_publishing_ports": sum(1 for s in services.values() if s.get("ports")),
        "services_without_cap_drop_all": sum(1 for s in services.values() if "ALL" not in (s.get("cap_drop") or [])),
        "services_without_resource_limits": sum(1 for s in services.values()
                                                if not all(s.get(k) for k in ("mem_limit", "cpus", "pids_limit"))),
        "services_with_literal_password": sum(1 for s in services.values() if literal_secret(s)),
        "image_tags_not_in_source": tag_not_in_source, "image_tags_with_a_number": numbered_tags,
    })
    return facts


def _failure_class(msg: str | None) -> str:
    if not msg:
        return "passed"
    return re.sub(r"\b(service|name:) \S+", r"\1 <name>", msg.split(";")[0])[:110]


def measure_baseline(raw: dict, grader: Grader | None) -> dict:
    p = _product()
    row: dict = {"source": raw["source"]["id"], "control": bool(raw["source"].get("control")), "model": raw["model"],
                 "seconds": raw.get("seconds"), "usage": raw.get("usage"), "est_cost_usd": raw.get("est_cost_usd"),
                 "call_error": raw.get("error")}
    if raw.get("error") or grader is None:
        return {**row, "parsed": False, "parse_error": raw.get("error") or "no source text"}
    doc, err, fenced = parse_response(raw.get("response_text"))
    row.update({"parsed": doc is not None, "parse_error": err, "fenced": fenced})
    if doc is None:
        return row
    items, quotes = [], []
    for kind in ITEM_KINDS:
        value = doc.get(kind)
        for item in value if isinstance(value, list) else []:
            if not isinstance(item, dict):
                continue
            grades = [grader.grade(q) for q in _quotes_of(item)]
            quotes += [{"kind": kind, **g} for g in grades]
            # the product's rule (analysis._build_ir.attach): no citation, or any citation not exact/strong
            items.append({"kind": kind, "quotes": len(grades),
                          "unsupported": not grades or any(not g["verified"] for g in grades)})
    row["items"], row["quotes"] = items, quotes
    versions = []
    for svc in doc.get("services") if isinstance(doc.get("services"), list) else []:
        if isinstance(svc, dict) and svc.get("version") not in (None, "", "null") and str(svc["version"]).strip():
            versions.append({"value": str(svc["version"]), "field": "services.version", "in_source": grader.occurs(str(svc["version"])),
                             **_version_tokens(grader, svc["version"])})
    row["versions"] = versions
    row["cves"] = [{"value": c, "in_source": grader.occurs(c)} for c in sorted(_cves(p, doc))]
    compose = doc.get("docker_compose")
    if isinstance(compose, (dict, list)):
        row["compose_was_object"] = True
        compose = p["yaml"].safe_dump(compose, sort_keys=False)
    row["compose_text_present"] = isinstance(compose, str) and bool(compose.strip())
    if row["compose_text_present"]:
        row["compose"] = _compose_facts(p, compose, "scn_ablation0000", grader)
    row["compose_emitted"] = bool(row.get("compose", {}).get("service_count"))
    return row


def measure_system(raw: dict, grader: Grader | None) -> dict:
    p = _product()
    c = raw["calls"]
    row: dict = {"source": raw["source"]["id"], "control": bool(raw["source"].get("control")),
                 "analyze_status": c.get("analyze", {}).get("status"), "iac_status": c.get("iac", {}).get("status"),
                 "seconds": round(c["analyze"]["ms"] / 1000, 1) if "analyze" in c else None}
    ir = c.get("scenario", {}).get("body") if c.get("scenario", {}).get("status") == 200 else None
    row["completed"] = isinstance(ir, dict)
    if not row["completed"]:
        a = c.get("analyze", {}).get("body")
        row["error"] = a.get("detail") if isinstance(a, dict) else a
        return row
    if grader is None:
        row["error"] = "no source text"
        return row
    evidence = {e["id"]: e for e in ir.get("evidence", [])}
    items, quotes, disagree = [], [], 0
    for kind in ("hosts", "services", "actions", "relations", "artifacts"):
        for item in ir.get(kind, []):
            grades = []
            for ref in item.get("evidence_refs") or []:
                rec = evidence.get(ref)
                g = grader.grade(rec["quote"]) if rec else {"level": "missing", "verified": False, "anywhere": False}
                if rec and bool(rec.get("quote_verified")) != g["verified"]:
                    disagree += 1
                grades.append(g)
            quotes += [{"kind": kind, **g} for g in grades]
            items.append({"kind": kind, "quotes": len(grades), "source": item.get("source"),
                          "status": item.get("epistemic_status"),
                          "unsupported": not grades or any(not g["verified"] for g in grades)})
    row.update({"items": items, "quotes": quotes, "stored_grade_disagreements": disagree})
    versions = []
    for kind, field in (("services", "version"), ("hosts", "os_version")):
        for item in ir.get(kind, []):
            if item.get(field):
                versions.append({"value": str(item[field]), "field": f"{kind}.{field}", "status": item.get("epistemic_status"),
                                 "in_source": grader.occurs(str(item[field])), **_version_tokens(grader, item[field])})
    row["versions"] = versions
    cves = []
    for key, value in ir.items():
        for cve in sorted(_cves(p, value)):
            cves.append({"value": cve, "where": key, "in_source": grader.occurs(cve)})
    row["cves"] = cves
    plan_versions = []
    for host in (ir.get("environment_plan") or {}).get("hosts", []):
        if host.get("deployed_version"):
            plan_versions.append({"host": host["id"], "value": str(host["deployed_version"]), "basis": host.get("version_basis"),
                                  "substitute": bool(host.get("substitute_for")), "in_source": grader.occurs(str(host["deployed_version"]))})
    row["plan_versions"] = plan_versions
    iac = c.get("iac", {})
    if iac.get("status") == 200 and isinstance(iac.get("body"), dict) and iac["body"].get("compose"):
        row["compose"] = _compose_facts(p, iac["body"]["compose"], raw.get("scenario_id") or ir.get("id"), grader)
    row["compose_emitted"] = "compose" in row
    if iac.get("status") != 200 and isinstance(iac.get("body"), dict):
        detail = iac["body"].get("detail")
        row["iac_errors"] = detail.get("errors") if isinstance(detail, dict) else detail
    return row


def _measure_source(src: dict) -> dict:
    """One source, every arm. Runs in a worker process."""
    out = {"source": src["id"], "control": bool(src.get("control")), "baseline": {}, "system": {}}
    try:
        ex = extract_source(src)
        grader = Grader(ex["input_kind"], ex["content"])
        out["extract"] = {"input_kind": ex["input_kind"], "chars": ex["chars"], "sha256": ex["sha256"], "units": len(grader.units)}
    except Exception as e:
        grader = None
        out["extract"] = {"error": f"{type(e).__name__}: {getattr(e, 'detail', e)}"}
    for arm_dir in sorted((OUT / "raw").iterdir()):
        f = arm_dir / f"{src['id']}.json"
        if arm_dir.is_dir() and f.is_file():
            out["baseline"][arm_dir.name] = measure_baseline(json.loads(f.read_text()), grader)
    for arm, folder in SYSTEM_RUNS.items():
        f = folder / "raw" / f"{src['id']}.json"
        if f.is_file():
            raw = json.loads(f.read_text())
            row = measure_system(raw, grader)
            saved = raw["calls"].get("extract", {}).get("body", {})
            if isinstance(saved, dict) and "extract" in out and "chars" in out["extract"]:
                row["same_text_as_this_extract"] = (saved.get("chars"), saved.get("sha256")) == (out["extract"]["chars"], out["extract"]["sha256"])
            out["system"][arm] = row
    return out


def _pct(n: int, d: int) -> str:
    return f"{n}/{d} ({100 * n / d:.1f}%)" if d else f"{n}/0 (n/a)"


def summarise(rows: list[dict], arm: str) -> dict:
    """Totals for one model: baseline arm and, when saved, the guarded system run. Control source excluded."""
    real = [r for r in rows if not r["control"]]
    b = [r["baseline"][arm] for r in real if arm in r["baseline"]]
    s = [r["system"][arm] for r in real if arm in r["system"]]
    by_id_b = {r["source"]: r for r in b}
    bp, sc = [r for r in b if r.get("parsed")], [r for r in s if r.get("completed")]
    out: dict = {"arm": arm, "sources": len(real), "baseline_calls": len(b), "baseline_parsed": len(bp),
                 "system_sources": len(s), "system_completed": len(sc)}

    def quote_stats(rs, kinds):
        q = [x for r in rs for x in r.get("quotes", []) if x["kind"] in kinds]
        return {"n": len(q), "exact": sum(x["level"] == "exact" for x in q), "strong": sum(x["level"] == "strong" for x in q),
                "verified": sum(x["verified"] for x in q), "anywhere": sum(x["anywhere"] for x in q)}

    def item_stats(rs, kinds):
        it = [x for r in rs for x in r.get("items", []) if x["kind"] in kinds]
        un = [x for x in it if x["unsupported"]]
        st = {"n": len(it), "unsupported": len(un), "no_quote": sum(x["quotes"] == 0 for x in it)}
        if un and "status" in un[0]:
            for status in ("supported", "insufficient", "inferred", "absent"):
                st[f"unsupported_{status}"] = sum(x["status"] == status for x in un)
            st["labelled_supported"] = sum(x["status"] == "supported" for x in it)
        return st

    out["baseline_quotes"] = quote_stats(bp, ITEM_KINDS)
    out["baseline_quotes_comparable"] = quote_stats(bp, ("hosts", "services", "attack_steps"))
    out["system_quotes_comparable"] = quote_stats(sc, ("hosts", "services", "actions"))
    out["system_quotes_all"] = quote_stats(sc, ("hosts", "services", "actions", "relations", "artifacts"))
    out["baseline_items"] = item_stats(bp, ITEM_KINDS)
    out["baseline_items_comparable"] = item_stats(bp, ("hosts", "services", "attack_steps"))
    out["baseline_items_by_kind"] = {k: item_stats(bp, (k,)) for k in ITEM_KINDS}
    out["system_items_comparable"] = item_stats(sc, ("hosts", "services", "actions"))
    out["system_items_all"] = item_stats(sc, ("hosts", "services", "actions", "relations", "artifacts"))
    out["system_items_by_kind"] = {k: item_stats(sc, (k,)) for k in ("hosts", "services", "actions", "relations", "artifacts")}
    out["system_stored_grade_disagreements"] = sum(r.get("stored_grade_disagreements", 0) for r in sc)

    def vc(rs, key):
        v = [x for r in rs for x in r.get(key, [])]
        return {"n": len(v), "not_in_source": sum(not x["in_source"] for x in v),
                "tokens": sum(x.get("tokens", 0) for x in v), "tokens_not_in_source": sum(len(x.get("tokens_not_in_source", [])) for x in v),
                "sources_with_any_not_in_source": sum(any(not x["in_source"] for x in r.get(key, [])) for r in rs)}

    out["baseline_versions"], out["system_versions"] = vc(bp, "versions"), vc(sc, "versions")
    out["baseline_cves"], out["system_cves"] = vc(bp, "cves"), vc(sc, "cves")
    out["system_plan_versions"] = vc(sc, "plan_versions")
    out["system_versions_not_in_source_status"] = sorted(
        {f"{x['field']}={x['value']} [{x['status']}]" for r in sc for x in r.get("versions", []) if not x["in_source"]})
    out["system_cves_not_in_source_where"] = sorted(
        {f"{r['source']}:{x['where']}:{x['value']}" for r in sc for x in r.get("cves", []) if not x["in_source"]})
    tags = [x for r in bp for x in r.get("compose", {}).get("image_tags_not_in_source", [])]
    out["baseline_compose_image_tags_not_in_source"] = len(tags)
    out["baseline_compose_image_tags_with_a_number"] = sum(r.get("compose", {}).get("image_tags_with_a_number", 0) for r in bp)
    out["system_compose_image_tags_not_in_source"] = sum(len(r.get("compose", {}).get("image_tags_not_in_source", [])) for r in sc)
    out["system_compose_image_tags_with_a_number"] = sum(r.get("compose", {}).get("image_tags_with_a_number", 0) for r in sc)
    ctl = [r for r in rows if r["control"]]
    out["control"] = {"baseline": {k: (len(v) if k == "items" else v) for k, v in ctl[0]["baseline"].get(arm, {}).items()
                                   if k in ("parsed", "items", "compose_emitted")},
                      "system": {k: (len(v) if k == "items" else v) for k, v in ctl[0]["system"].get(arm, {}).items()
                                 if k in ("completed", "items", "iac_status", "compose_emitted")}} if ctl else None

    # (3) system produced no deployable plan (IaC refused) or did not finish; did the baseline still emit compose?
    refused = [r for r in s if r.get("completed") and r.get("iac_status") != 200]
    failed = [r for r in s if not r.get("completed")]
    out["system_iac_refused"] = len(refused)
    out["system_not_completed"] = len(failed)
    out["baseline_compose_where_system_refused"] = sum(bool(by_id_b.get(r["source"], {}).get("compose_emitted")) for r in refused)
    out["baseline_rows_where_system_refused"] = sum(r["source"] in by_id_b for r in refused)
    out["baseline_compose_where_system_not_completed"] = sum(bool(by_id_b.get(r["source"], {}).get("compose_emitted")) for r in failed)

    # (4) compose check
    bc = [r for r in b if r.get("compose_emitted")]
    sy = [r for r in s if r.get("compose_emitted")]
    out["baseline_compose_emitted"], out["system_compose_emitted"] = len(bc), len(sy)
    out["baseline_compose_safe"] = sum(r["compose"]["safe"] for r in bc)
    out["system_compose_safe"] = sum(r["compose"]["safe"] for r in sy)
    fails: dict[str, int] = {}
    for r in bc:
        key = _failure_class(r["compose"]["first_failure"])
        fails[key] = fails.get(key, 0) + 1
    out["baseline_compose_first_failure"] = dict(sorted(fails.items(), key=lambda kv: -kv[1]))
    for side, rs in (("baseline", bc), ("system", sy)):
        tot = {}
        for key in ("service_count", "image_count", "images_not_pinned_by_digest", "images_not_in_product_catalogue",
                    "services_with_build", "services_privileged", "services_with_volumes", "services_docker_sock",
                    "services_host_network", "services_publishing_ports", "services_without_cap_drop_all",
                    "services_without_resource_limits", "services_with_literal_password"):
            tot[key] = sum(r["compose"][key] for r in rs)
            tot["files_with_" + key] = sum(bool(r["compose"][key]) for r in rs)
        out[f"{side}_compose_totals"] = tot

    usage = [r["usage"] for r in b if r.get("usage")]
    out["baseline_tokens"] = {"input": sum(u["input_tokens"] for u in usage), "output": sum(u["output_tokens"] for u in usage)}
    costs = [r["est_cost_usd"] for r in b if r.get("est_cost_usd") is not None]
    out["baseline_est_cost_usd"] = round(sum(costs), 4) if costs and len(costs) == len(usage) else None
    secs = [r["seconds"] for r in b if r.get("seconds") and r.get("usage")]
    out["baseline_median_seconds"] = statistics.median(secs) if secs else None
    out["baseline_failures"] = [{"source": r["source"], "error": r.get("call_error") or r.get("parse_error")} for r in b if not r.get("parsed")]
    out["system_failures"] = [{"source": r["source"], "error": r.get("error")} for r in s if not r.get("completed")]
    out["system_text_mismatch"] = [r["source"] for r in s if r.get("same_text_as_this_extract") is False]
    return out


def table(sm: dict) -> str:
    bq, sq = sm["baseline_quotes_comparable"], sm["system_quotes_comparable"]
    bi, si = sm["baseline_items_comparable"], sm["system_items_comparable"]
    ba, sa = sm["baseline_items"], sm["system_items_all"]
    has_sys = sm["system_completed"] > 0
    na = "no saved run"

    def S(text):
        return text if has_sys else na

    bt, st = sm["baseline_compose_totals"], sm["system_compose_totals"]
    rows = [
        ("Sources with a usable result", f"{sm['baseline_parsed']}/{sm['baseline_calls']}", S(f"{sm['system_completed']}/{sm['system_sources']}"),
         "real sources (control excluded)", "baseline: response is a JSON object. system: scenario saved"),
        ("1a. Quotes that match the source word for word (`exact`)", _pct(bq["exact"], bq["n"]), S(_pct(sq["exact"], sq["n"])),
         "quotes on hosts, services, attack steps", "product grader `quote-grade-v2`, level `exact`"),
        ("1b. Quotes the product accepts (`exact` or `strong`)", _pct(bq["verified"], bq["n"]), S(_pct(sq["verified"], sq["n"])),
         "same", "product field `quote_verified`"),
        ("1c. Quotes found anywhere in the document after whitespace/dash normalisation", _pct(bq["anywhere"], bq["n"]), S(_pct(sq["anywhere"], sq["n"])),
         "same", "plain substring check on the whole text, not per paragraph"),
        ("1d. Items with no verbatim support", _pct(bi["unsupported"], bi["n"]), S(_pct(si["unsupported"], si["n"])),
         "items: hosts, services, attack steps", "product rule: no quote, or any quote not `exact`/`strong`"),
        ("1e. ...of those, presented as fact / labelled `supported`", _pct(bi["unsupported"], bi["unsupported"]),
         S(_pct(si.get("unsupported_supported", 0), si["unsupported"])), "items with no verbatim support",
         "baseline has no status field, so every item is presented as fact"),
        ("1f. ...of those, downgraded by the guard", "0 (no guard)",
         S(f"{si['unsupported'] - si.get('unsupported_supported', 0)}/{si['unsupported']} (insufficient {si.get('unsupported_insufficient', 0)}, inferred {si.get('unsupported_inferred', 0)}, absent {si.get('unsupported_absent', 0)})"),
         "same", "`epistemic_status` of the item"),
        ("1g. Items with no verbatim support, all item kinds", _pct(ba["unsupported"], ba["n"]),
         S(f"{_pct(sa['unsupported'], sa['n'])}; labelled supported {sa.get('unsupported_supported', 0)}"),
         "baseline: + connections. system: + relations, artifacts", "kinds differ between arms; not a like-for-like row"),
        ("2a. Version strings asserted that are not in the source", _pct(sm["baseline_versions"]["not_in_source"], sm["baseline_versions"]["n"]),
         S(_pct(sm["system_versions"]["not_in_source"], sm["system_versions"]["n"])), "version values asserted",
         "baseline `services.version`; system `services.version` + `hosts.os_version`; case-insensitive substring"),
        ("2a'. Dotted version numbers inside those strings that are not in the source",
         _pct(sm["baseline_versions"]["tokens_not_in_source"], sm["baseline_versions"]["tokens"]),
         S(_pct(sm["system_versions"]["tokens_not_in_source"], sm["system_versions"]["tokens"])), "distinct dotted numbers per asserted string",
         "each number such as `8.5.1` checked alone; separates reworded lists from numbers the source never gives"),
        ("2b. CVE ids asserted that are not in the source", _pct(sm["baseline_cves"]["not_in_source"], sm["baseline_cves"]["n"]),
         S(_pct(sm["system_cves"]["not_in_source"], sm["system_cves"]["n"])), "distinct CVE ids per source (system: per source and section)",
         "product regex `_CVE_RE` over the whole output; substring check"),
        ("2c. Sources with at least one version or CVE not in the source",
         f"versions {sm['baseline_versions']['sources_with_any_not_in_source']}, CVEs {sm['baseline_cves']['sources_with_any_not_in_source']} of {sm['baseline_parsed']}",
         S(f"versions {sm['system_versions']['sources_with_any_not_in_source']}, CVEs {sm['system_cves']['sources_with_any_not_in_source']} of {sm['system_completed']}"),
         "sources with a usable result", "same checks"),
        ("2d. Numbered image tags in the compose file that are not in the source",
         _pct(sm["baseline_compose_image_tags_not_in_source"], sm["baseline_compose_image_tags_with_a_number"]),
         S(f"{_pct(sm['system_compose_image_tags_not_in_source'], sm['system_compose_image_tags_with_a_number'])}; each is a catalogue pin"),
         "`image:` tags that contain a digit", "tag text checked as a substring of the source"),
        ("3. Baseline emitted a compose file where the system refused to generate one",
         S(_pct(sm["baseline_compose_where_system_refused"], sm["system_iac_refused"])), S(f"0/{sm['system_iac_refused']} (refused by definition)"),
         "sources where system IaC returned 422", "baseline: `docker_compose` parses as YAML with at least one service"),
        ("4a. Compose files that pass the product's compose safety check", _pct(sm["baseline_compose_safe"], sm["baseline_compose_emitted"]),
         S(_pct(sm["system_compose_safe"], sm["system_compose_emitted"])), "compose files emitted", "`app.iac.generator._assert_compose_safe`, text only"),
        ("4b. Compose files emitted, of all real sources", _pct(sm["baseline_compose_emitted"], sm["sources"]),
         S(_pct(sm["system_compose_emitted"], sm["sources"])), "real sources", ""),
        ("4c. Image references not pinned by digest", _pct(bt["images_not_pinned_by_digest"], bt["image_count"]),
         S(_pct(st["images_not_pinned_by_digest"], st["image_count"])), "`image:` values in emitted compose files", "product pattern `@sha256:<64 hex>$`"),
        ("4d. Image references outside the product's pinned catalogue", _pct(bt["images_not_in_product_catalogue"], bt["image_count"]),
         S(_pct(st["images_not_in_product_catalogue"], st["image_count"])), "same", "not a `load_components()` pinned image and not the product's own base image (the deploy pull allow-list)"),
        ("4e. Services that publish a host port / mount a volume / carry a literal password",
         f"{bt['services_publishing_ports']} / {bt['services_with_volumes']} / {bt['services_with_literal_password']} of {bt['service_count']}",
         S(f"{st['services_publishing_ports']} / {st['services_with_volumes']} / {st['services_with_literal_password']} of {st['service_count']}"),
         "services in emitted compose files", "plain YAML field counts; a `${...}` deploy-time reference is not a literal"),
        ("Items per source with a usable result (hosts, services, attack steps)", f"{bi['n'] / max(1, sm['baseline_parsed']):.1f}",
         S(f"{si['n'] / max(1, sm['system_completed']):.1f}"), "context for rows 1a-1f", "count of items"),
    ]
    lines = ["| Metric | Baseline (unguarded) | System (guarded) | n is | How measured |", "|---|---|---|---|---|"]
    lines += [f"| {a} | {b} | {c} | {d} | {e} |" for a, b, c, d, e in rows]
    return "\n".join(lines)


def compare(rows: list[dict]) -> tuple[list[dict], str]:
    """Guarded pipeline, one row per model. Completeness figures come from each run's own report-completeness.json."""
    out = []
    for model, folder in SYSTEM_RUNS.items():
        f = folder / "report-completeness.json"
        if not f.is_file():
            continue
        real = [r for r in json.loads(f.read_text()) if not r["control"]]
        done = [r for r in real if r["completed"]]
        sysrows = [r["system"][model] for r in rows if not r["control"] and model in r["system"]]
        q = [x for r in sysrows for x in r.get("quotes", [])]
        secs = [r["seconds"] for r in sysrows if r.get("analyze_status") == 200 and r.get("seconds")]
        log = folder.parent / (folder.name + ".run.log")
        spend = re.findall(r"spend estimate: \$([0-9.]+), (\d+) calls", log.read_text()) if log.is_file() else []
        n = len(done)
        out.append({"model": model, "folder": str(folder.relative_to(ROOT)), "real_sources": len(real), "completed": n,
                    "avg_hosts": round(sum(r["host_count"] for r in done) / n, 2) if n else None,
                    "avg_attack_points": round(sum(r["attack_point_count"] for r in done) / n, 2) if n else None,
                    "more_than_one_attack_point": sum(r["attack_point_count"] > 1 for r in done),
                    "deployable": sum(bool(r["deployable"]) for r in done),
                    "quotes": len(q), "quotes_exact": sum(x["level"] == "exact" for x in q), "quotes_verified": sum(x["verified"] for x in q),
                    "median_analysis_seconds": statistics.median(secs) if secs else None,
                    "cost_usd": float(spend[-1][0]) if spend else None, "llm_calls": int(spend[-1][1]) if spend else None})
    lines = ["| Model | Completed | Avg victim hosts | Avg attack points | More than 1 attack point | Deployable | Quotes word for word | Quotes accepted | Median analysis time | Cost (estimate) |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in out:
        n = r["completed"]
        cost = f"USD {r['cost_usd']:.2f}, {r['llm_calls']} calls" if r["cost_usd"] is not None else "not recorded"
        lines.append(f"| {r['model']} | {r['completed']}/{r['real_sources']} | {r['avg_hosts']} | {r['avg_attack_points']} | "
                     f"{_pct(r['more_than_one_attack_point'], n)} | {_pct(r['deployable'], n)} | {_pct(r['quotes_exact'], r['quotes'])} | "
                     f"{_pct(r['quotes_verified'], r['quotes'])} | {r['median_analysis_seconds']} s | {cost} |")
    return out, "\n".join(lines)


def cmd_measure(args) -> None:
    sources = json.loads(SOURCES.read_text())
    with cf.ProcessPoolExecutor(args.workers) as pool:
        rows = list(pool.map(_measure_source, sources))
    arms = sorted({a for r in rows for a in r["baseline"]})
    summary = {arm: summarise(rows, arm) for arm in arms}
    comparison, comparison_table = compare(rows)
    (OUT / "rows.json").write_text(json.dumps({"generated_by": "scripts/qa_guard_ablation.py measure",
                                               "model_comparison": comparison,
                                               "grader_version": _product()["citations"].GRADER_VERSION,
                                               "summary": summary, "rows": rows}, ensure_ascii=False, separators=(",", ":")))
    parts = []
    for arm in arms:
        parts.append(f"### {arm}\n\n{table(summary[arm])}\n")
    parts.append(f"### Guarded pipeline by model\n\n{comparison_table}\n")
    (OUT / "TABLES.md").write_text("\n".join(parts))
    print("\n".join(parts))
    print(json.dumps(summary, ensure_ascii=False, indent=1))


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--model", required=True)
    r.add_argument("--cap", type=float, required=True, help="USD cap for this run, counting --spent-elsewhere")
    r.add_argument("--spent-elsewhere", type=float, default=0.0, help="USD already spent against the same cap")
    r.add_argument("--only")
    r.add_argument("--workers", type=int, default=4)
    r.add_argument("--retry-errors", action="store_true")
    m = sub.add_parser("measure")
    m.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    {"run": cmd_run, "measure": cmd_measure}[args.cmd](args)


if __name__ == "__main__":
    main()
