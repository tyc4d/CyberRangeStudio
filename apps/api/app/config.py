"""Central config. Reads from environment; never hardcodes secrets."""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path

API_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = API_DIR.parent.parent
DATA_DIR = Path(os.getenv("CR_DATA_DIR", API_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

# --- Network access ---
# Source addresses allowed to call the API (comma-separated CIDRs). Only matters when uvicorn
# is bound beyond loopback (--host 0.0.0.0); everything else gets 403. The API has no auth.
ALLOWED_CIDRS = tuple(
    ipaddress.ip_network(c.strip(), strict=False)
    for c in os.getenv("CR_ALLOWED_CIDRS", "127.0.0.0/8,::1/128,192.168.0.0/16").split(",")
    if c.strip()
)

# Browser origins that may open a WebSocket besides the app's own (comma-separated, e.g. a demo tunnel's
# "https://demo.example"). Browsers do not apply CORS to WebSockets, so the API checks the origin itself.
WS_ALLOWED_ORIGINS = tuple(o.strip().rstrip("/") for o in os.getenv("CR_WS_ALLOWED_ORIGINS", "").split(",") if o.strip())

# --- OpenAI / budget ---
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")

# Hard shared budget across ALL agents and experiments (USD).
BUDGET_HARD_CAP_USD = float(os.getenv("CR_BUDGET_HARD_CAP_USD", "50"))
BUDGET_STOP_NEW_USD = float(os.getenv("CR_BUDGET_STOP_NEW_USD", "45"))   # no new paid tasks past here
BUDGET_STOP_BATCH_USD = float(os.getenv("CR_BUDGET_STOP_BATCH_USD", "40"))  # no batch/research past here

# Conservative prices (USD per 1M tokens, input/output). Deliberately >= real list prices
# so the guard trips EARLY rather than late. Local estimate != provider invoice.
MODEL_PRICES: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.30, 1.20),
    "gpt-4.1-mini": (0.80, 3.20),
    "gpt-4.1": (3.00, 12.00),
    "gpt-5-nano": (0.20, 1.60),
    "gpt-5-mini": (0.60, 4.00),
    "gpt-5": (2.50, 20.00),
    "gpt-5.1": (3.00, 15.00),
    "gpt-5.2": (3.00, 15.00),
}
# Unknown model => very high price so the guard is conservative.
DEFAULT_PRICE = (10.0, 40.0)

# Task-tier default models.
MODEL_CHEAP = os.getenv("CR_MODEL_CHEAP", "gpt-4.1-mini")   # parsing, formatting, small tasks
MODEL_STRONG = os.getenv("CR_MODEL_STRONG", "gpt-5.1")       # hard attack-behavior analysis

# Reasoning effort for reasoning-capable models (gpt-5.x/6.x). Empty = don't send the param
# (the default for non-reasoning models like gpt-4.1-mini). Values: none|low|medium|high.
# Reasoning models share max_output_tokens between reasoning and the answer, so a high effort on
# a long extraction can exhaust the budget before the JSON finishes; "low" keeps room for output.
REASONING_EFFORT = os.getenv("CR_REASONING_EFFORT", "").strip()

# Web lookup for gap suggestions (OpenAI's hosted web_search tool). Off unless switched on: it costs
# extra, and product names and CVE ids leave this system as search queries.
WEB_SEARCH = os.getenv("CR_WEB_SEARCH", "").strip().lower() in {"1", "true", "yes", "on"}
WEB_SEARCH_MODEL = os.getenv("CR_WEB_SEARCH_MODEL", "").strip() or MODEL_CHEAP
WEB_SEARCH_TIMEOUT_S = float(os.getenv("CR_WEB_SEARCH_TIMEOUT_S", "60"))
WEB_SEARCH_MAX_LOOKUPS = int(os.getenv("CR_WEB_SEARCH_MAX_LOOKUPS", "8"))  # per request
WEB_SEARCH_MAX_CALLS = 3          # searches the model may run for one lookup
WEB_SEARCH_CALL_USD = 0.01        # list price per search, on top of tokens
WEB_SEARCH_CONTENT_TOKENS = 8000  # search text billed as input tokens, per search

# Call limits
MAX_OUTPUT_TOKENS = int(os.getenv("CR_MAX_OUTPUT_TOKENS", "4000"))
MAX_RETRIES = int(os.getenv("CR_MAX_RETRIES", "2"))
MAX_CONCURRENCY = int(os.getenv("CR_MAX_CONCURRENCY", "3"))


def price_for(model: str) -> tuple[float, float]:
    for key, price in MODEL_PRICES.items():
        if model == key or model.startswith(key + "-"):
            return price
    return DEFAULT_PRICE
