"""The ONLY place OpenAI is called. Enforces budget, caches, logs usage.

- Never logs or returns the API key.
- Caches identical requests (model+messages+params) to avoid repeat paid calls.
- Records every call in the budget ledger.
- On failure keeps the error and allows retry; never fabricates a result.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any

from app import config
from app.llm import budget

_CACHE_LOCK = threading.Lock()
_CACHE_DB = config.DATA_DIR / "llm_cache.db"


def _cache_conn() -> sqlite3.Connection:
    c = sqlite3.connect(_CACHE_DB, timeout=30)
    c.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, response TEXT, ts REAL)")
    return c


def _key(model: str, messages: list[dict], params: dict) -> str:
    blob = json.dumps({"m": model, "msgs": messages, "p": params}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _cache_get(key: str) -> dict | None:
    with _CACHE_LOCK, _cache_conn() as c:
        row = c.execute("SELECT response FROM cache WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def _cache_put(key: str, response: dict) -> None:
    with _CACHE_LOCK, _cache_conn() as c:
        c.execute("INSERT OR REPLACE INTO cache(key,response,ts) VALUES(?,?,?)",
                  (key, json.dumps(response, ensure_ascii=False), time.time()))


class LLMError(RuntimeError):
    pass


def _client():
    if not config.OPENAI_API_KEY:
        raise LLMError("OPENAI_API_KEY not set")
    from openai import OpenAI

    return OpenAI(api_key=config.OPENAI_API_KEY)


def complete(
    messages: list[dict[str, str]],
    *,
    purpose: str,
    model: str | None = None,
    tier: str = "task",            # "task" or "batch" (batch halts earlier)
    max_output_tokens: int | None = None,
    response_format: dict | None = None,
    temperature: float | None = None,
    agent: str = "",
    use_cache: bool = True,
    web_search: bool = False,
) -> dict[str, Any]:
    """Return {text, model, usage, cached, est_cost_usd}. Raises BudgetExceeded / LLMError.

    ``web_search=True`` lets the model use OpenAI's hosted search and adds ``citations``
    ([{url, title, start, end}], offsets into ``text``), ``searches`` and ``retrieved_at``. It needs
    CR_WEB_SEARCH and never falls back to an answer without search.
    """
    if web_search:
        if not config.WEB_SEARCH:
            raise LLMError("Web search is switched off (CR_WEB_SEARCH).")
        if response_format:
            raise LLMError("Web search cannot be combined with a response format.")
    model = model or config.MODEL_CHEAP
    max_out = max_output_tokens or config.MAX_OUTPUT_TOKENS
    params = {"response_format": response_format, "temperature": temperature, "max_output_tokens": max_out,
              **({"web_search": True} if web_search else {})}
    key = _key(model, messages, params)

    if use_cache:
        hit = _cache_get(key)
        if hit is not None:
            budget.record(purpose + ":cache", model, hit.get("usage", {}).get("input_tokens", 0),
                          hit.get("usage", {}).get("output_tokens", 0), cached=True, agent=agent)
            return {**hit, "cached": True, "est_cost_usd": 0.0}

    est_text = "\n".join(m.get("content", "") for m in messages)
    search_usd = config.WEB_SEARCH_CALL_USD + budget.estimate_cost(model, config.WEB_SEARCH_CONTENT_TOKENS, 0)
    budget.check_can_spend(model, est_text, max_out, tier=tier,  # raises if over budget
                           extra_usd=search_usd * config.WEB_SEARCH_MAX_CALLS if web_search else 0.0)

    last_err: Exception | None = None
    # A search is paid for each time and the caller has a fallback, so it is tried once.
    for attempt in range(1 if web_search else config.MAX_RETRIES + 1):
        try:
            if web_search:
                text, usage, found = _call_web_search(model, messages, max_out, temperature)
                cost = budget.record(purpose, model, usage["input_tokens"], usage["output_tokens"],
                                     cached=False, agent=agent, extra_usd=search_usd * found["searches"])
                answer = {"text": text, "model": model, "usage": usage, **found}
                if use_cache:
                    _cache_put(key, answer)
                return {**answer, "cached": False, "est_cost_usd": round(cost, 6)}
            text, usage = _call_openai(model, messages, max_out, response_format, temperature)
            cost = budget.record(purpose, model, usage["input_tokens"], usage["output_tokens"],
                                 cached=False, agent=agent)
            result = {"text": text, "model": model, "usage": usage, "cached": False, "est_cost_usd": round(cost, 6)}
            if use_cache:
                _cache_put(key, {"text": text, "model": model, "usage": usage})
            return result
        except budget.BudgetExceeded:
            raise
        except Exception as e:  # keep error, allow retry; never fabricate
            last_err = e
            if not web_search:
                time.sleep(1.5 * (attempt + 1))
    raise LLMError(f"LLM call failed after retries: {type(last_err).__name__}: {last_err}")


def _unsupported_param(err: Exception, name: str) -> bool:
    """True when the provider rejected the request specifically because optional param
    `name` is not supported for this model (temperature on reasoning models, reasoning on
    non-reasoning models like gpt-4.1-mini)."""
    msg = str(err).lower()
    return name in msg and ("unsupported" in msg or "not supported" in msg)


def _responses_create(client, kwargs: dict[str, Any]):
    """Create a Responses call, dropping any OPTIONAL param the model rejects (one per retry)
    so the same code path works across model families without a hardcoded capability list."""
    for _ in range(3):
        try:
            return client.responses.create(**kwargs)
        except Exception as e:
            dropped = next((p for p in ("reasoning", "temperature") if p in kwargs and _unsupported_param(e, p)), None)
            if not dropped:
                raise
            kwargs.pop(dropped, None)
    return client.responses.create(**kwargs)


def _usage(response) -> dict[str, int]:
    u = getattr(response, "usage", None)
    return {"input_tokens": (getattr(u, "input_tokens", 0) or 0) if u else 0,
            "output_tokens": (getattr(u, "output_tokens", 0) or 0) if u else 0}


def _call_web_search(model, messages, max_out, temperature):
    """One Responses call with the hosted search tool. No Chat Completions fallback: that would
    answer from memory while the caller believes the answer was looked up."""
    kwargs: dict[str, Any] = {"model": model, "input": messages, "max_output_tokens": max_out,
                              "tools": [{"type": "web_search"}], "max_tool_calls": config.WEB_SEARCH_MAX_CALLS}
    if temperature is not None:
        kwargs["temperature"] = temperature
    if config.REASONING_EFFORT:
        kwargs["reasoning"] = {"effort": config.REASONING_EFFORT}
    client = _client().with_options(timeout=config.WEB_SEARCH_TIMEOUT_S, max_retries=0)
    r = _responses_create(client, kwargs)
    text, citations, searches = "", [], 0
    for item in getattr(r, "output", None) or []:
        kind = getattr(item, "type", "")
        if kind == "web_search_call":
            searches += 1
        for part in (getattr(item, "content", None) or []) if kind == "message" else []:
            if getattr(part, "type", "") != "output_text":
                continue
            for note in getattr(part, "annotations", None) or []:
                if getattr(note, "type", "") == "url_citation":
                    citations.append({"url": str(note.url), "title": str(getattr(note, "title", "") or ""),
                                      "start": len(text) + int(note.start_index), "end": len(text) + int(note.end_index)})
            text += part.text or ""
    complete_answer = getattr(r, "status", "completed") == "completed"
    # A cut-off answer is paid for, but nothing in it is used.
    return (text if complete_answer else ""), _usage(r), {
        "citations": citations if complete_answer else [], "searches": searches,
        "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def _call_openai(model, messages, max_out, response_format, temperature):
    client = _client()
    # Prefer Responses API; fall back to Chat Completions for older models.
    try:
        kwargs: dict[str, Any] = {
            "model": model,
            "input": messages,
            "max_output_tokens": max_out,
        }
        if response_format and response_format.get("type") == "json_object":
            kwargs["text"] = {"format": {"type": "json_object"}}
        if temperature is not None:
            kwargs["temperature"] = temperature
        if config.REASONING_EFFORT:
            kwargs["reasoning"] = {"effort": config.REASONING_EFFORT}
        r = _responses_create(client, kwargs)
        text = getattr(r, "output_text", "") or ""
        return text, _usage(r)
    except TypeError:
        pass
    # Chat Completions fallback
    kwargs = {"model": model, "messages": messages, "max_tokens": max_out}
    if response_format:
        kwargs["response_format"] = response_format
    if temperature is not None:
        kwargs["temperature"] = temperature
    try:
        r = client.chat.completions.create(**kwargs)
    except Exception as e:  # same temperature-unsupported guard for the chat path
        if temperature is None or not _unsupported_param(e, "temperature"):
            raise
        kwargs.pop("temperature", None)
        r = client.chat.completions.create(**kwargs)
    text = r.choices[0].message.content or ""
    u = r.usage
    usage = {"input_tokens": getattr(u, "prompt_tokens", 0), "output_tokens": getattr(u, "completion_tokens", 0)}
    return text, usage
