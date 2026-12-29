"""The ONLY place an LLM provider is called. Enforces budget, caches, logs usage.

Provider is chosen by model id: "claude-*" goes to the Anthropic Messages API, everything
else to OpenAI.

- Never logs or returns the API key.
- Caches identical requests (model+messages+params) to avoid repeat paid calls.
- Records every call in the budget ledger.
- On failure keeps the error and allows retry; never fabricates a result.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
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


class LLMRefused(LLMError):
    """The provider declined the request. Retrying the same request does not help."""


class LLMTruncated(LLMError):
    """The answer was cut off at max_tokens. It is billed, never cached, and not retried as is."""

    def __init__(self, message: str, usage: dict[str, Any]):
        super().__init__(message)
        self.usage = usage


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
) -> dict[str, Any]:
    """Return {text, model, usage, cached, est_cost_usd}. Raises BudgetExceeded / LLMError."""
    model = model or config.MODEL_CHEAP
    max_out = max_output_tokens or config.MAX_OUTPUT_TOKENS
    params = {"response_format": response_format, "temperature": temperature, "max_output_tokens": max_out}
    if _is_anthropic(model):
        params["anthropic_effort"] = config.ANTHROPIC_EFFORT
    key = _key(model, messages, params)

    if use_cache:
        hit = _cache_get(key)
        if hit is not None:
            budget.record(purpose + ":cache", model, hit.get("usage", {}).get("input_tokens", 0),
                          hit.get("usage", {}).get("output_tokens", 0), cached=True, agent=agent)
            return {**hit, "cached": True, "est_cost_usd": 0.0}

    est_text = "\n".join(m.get("content", "") for m in messages)
    worst_out = max_out + (config.ANTHROPIC_THINKING_HEADROOM if _is_anthropic(model) else 0)
    budget.check_can_spend(model, est_text, worst_out, tier=tier)  # raises if over budget

    last_err: Exception | None = None
    for attempt in range(config.MAX_RETRIES + 1):
        try:
            if _is_anthropic(model):
                text, usage = _call_anthropic(model, messages, max_out + config.ANTHROPIC_THINKING_HEADROOM,
                                              response_format)
            else:
                text, usage = _call_openai(model, messages, max_out, response_format, temperature)
            cost = budget.record(purpose, model, usage["input_tokens"], usage["output_tokens"],
                                 cached=False, agent=agent)
            result = {"text": text, "model": model, "usage": usage, "cached": False, "est_cost_usd": round(cost, 6)}
            if use_cache:
                _cache_put(key, {"text": text, "model": model, "usage": usage})
            return result
        except (budget.BudgetExceeded, LLMRefused):
            raise
        except LLMTruncated as e:
            budget.record(purpose + ":truncated", model, e.usage.get("input_tokens", 0),
                          e.usage.get("output_tokens", 0), cached=False, agent=agent)
            raise
        except Exception as e:  # keep error, allow retry; never fabricate
            last_err = e
            time.sleep(1.5 * (attempt + 1))
    raise LLMError(f"LLM call failed after retries: {type(last_err).__name__}: {last_err}")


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
        r = client.responses.create(**kwargs)
        text = getattr(r, "output_text", "") or ""
        u = getattr(r, "usage", None)
        usage = {
            "input_tokens": getattr(u, "input_tokens", 0) if u else 0,
            "output_tokens": getattr(u, "output_tokens", 0) if u else 0,
        }
        return text, usage
    except TypeError:
        pass
    # Chat Completions fallback
    kwargs = {"model": model, "messages": messages, "max_tokens": max_out}
    if response_format:
        kwargs["response_format"] = response_format
    if temperature is not None:
        kwargs["temperature"] = temperature
    r = client.chat.completions.create(**kwargs)
    text = r.choices[0].message.content or ""
    u = r.usage
    usage = {"input_tokens": getattr(u, "prompt_tokens", 0), "output_tokens": getattr(u, "completion_tokens", 0)}
    return text, usage


# --- Anthropic ---------------------------------------------------------------------------------
_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
_JSON_FENCE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n?```\s*$", re.S)


def _is_anthropic(model: str) -> bool:
    return model.startswith("claude-")


def _call_anthropic(model, messages, max_tokens, response_format=None):
    """One Messages API request over HTTPS, streamed so a long answer does not hit an idle timeout.

    - `temperature` is not sent: current Claude models reject non-default sampling values.
    - Thinking stays on (the models do not allow turning it off); depth is set by CR_ANTHROPIC_EFFORT.
      Thinking tokens are billed as output and counted in usage.
    - There is no JSON mode. When the caller asked for a JSON object, a Markdown code fence around
      the answer is removed; the text is otherwise returned as the model wrote it.
    - A refusal raises LLMRefused. No fallback model is used, so results stay those of `model`.
    """
    if not config.ANTHROPIC_API_KEY:
        raise LLMError("ANTHROPIC_API_KEY / CLAUDE_API_KEY not set")
    system = "\n\n".join(m.get("content", "") for m in messages if m.get("role") == "system")
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "stream": True,
        "messages": [{"role": m["role"], "content": m.get("content", "")} for m in messages if m.get("role") != "system"],
    }
    if system:
        body["system"] = system
    if config.ANTHROPIC_EFFORT:
        body["output_config"] = {"effort": config.ANTHROPIC_EFFORT}
    request = urllib.request.Request(_ANTHROPIC_URL, json.dumps(body).encode("utf-8"), method="POST", headers={
        "x-api-key": config.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    parts: list[str] = []
    usage = {"input_tokens": 0, "output_tokens": 0}
    stop_reason, stop_details = None, None
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            for raw in response:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                event = json.loads(line[5:])
                kind = event.get("type")
                if kind == "message_start":
                    u = event.get("message", {}).get("usage", {})
                    usage["input_tokens"] = (u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                                             + u.get("cache_read_input_tokens", 0))
                    usage["output_tokens"] = u.get("output_tokens", 0)
                elif kind == "content_block_delta" and event.get("delta", {}).get("type") == "text_delta":
                    parts.append(event["delta"].get("text", ""))
                elif kind == "message_delta":
                    stop_reason = event.get("delta", {}).get("stop_reason") or stop_reason
                    stop_details = event.get("delta", {}).get("stop_details") or stop_details
                    usage["output_tokens"] = event.get("usage", {}).get("output_tokens", usage["output_tokens"])
                elif kind == "error":
                    error = event.get("error", {})
                    raise LLMError(f"Anthropic stream error: {error.get('type')}: {str(error.get('message'))[:300]}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise LLMError(f"Anthropic HTTP {exc.code}: {detail}") from None
    if stop_reason is None:
        raise LLMError("Anthropic stream ended before the message was complete")
    if stop_reason == "refusal":
        raise LLMRefused(f"model refused the request: {stop_details}")
    if stop_reason == "max_tokens":
        raise LLMTruncated(f"LLM output was cut off at max_tokens ({max_tokens}); nothing was cached", usage)
    text = "".join(parts)
    if response_format and response_format.get("type") == "json_object":
        fenced = _JSON_FENCE.match(text)
        if fenced:
            text = fenced.group(1)
    usage["stop_reason"] = stop_reason
    return text, usage
