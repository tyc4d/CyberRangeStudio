#!/usr/bin/env bash
# Starts the CyberRange API for the browser e2e run. Used by playwright.config.ts (webServer).
# Needs a Python venv with the backend deps and an env file holding OPENAI_API_KEY.
#   CR_VENV      venv directory           (default: <repo>/.venv)
#   CR_ENV_FILE  env file to load         (default: <repo>/.env)
#   CR_E2E_API_PORT                       (default: 8077)
#   CR_DATA_DIR  backend runtime data     (default: <repo>/apps/api/data)
#   CR_E2E_LLM=fixed  answer analysis calls from fixed-llm.py on loopback instead of the real LLM (needs its own
#                     CR_DATA_DIR: the backend caches answers, and a fixed one must not reach a real store)
#   CR_E2E_LLM_PORT                       (default: 8078)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
VENV="${CR_VENV:-$ROOT/.venv}"
ENV_FILE="${CR_ENV_FILE:-$ROOT/.env}"
PORT="${CR_E2E_API_PORT:-8077}"
[ -x "$VENV/bin/uvicorn" ] || { echo "start-api: no uvicorn in $VENV (run scripts/setup.sh or set CR_VENV)" >&2; exit 1; }
[ -f "$ENV_FILE" ] || { echo "start-api: env file $ENV_FILE not found (set CR_ENV_FILE)" >&2; exit 1; }
set -a; . "$ENV_FILE"; set +a
if [ "${CR_E2E_LLM:-}" = fixed ]; then
  [ -n "${CR_DATA_DIR:-}" ] || { echo "start-api: CR_E2E_LLM=fixed needs its own CR_DATA_DIR" >&2; exit 1; }
  LLM_PORT="${CR_E2E_LLM_PORT:-8078}"
  "$VENV/bin/python" "$ROOT/apps/web/e2e/fixed-llm.py" "$LLM_PORT" &
  LLM_PID=$!
  trap 'kill "$LLM_PID" 2>/dev/null || true' EXIT
  export OPENAI_BASE_URL="http://127.0.0.1:$LLM_PORT/v1" OPENAI_API_KEY=fixed-answer
fi
export CR_DATA_DIR="${CR_DATA_DIR:-$ROOT/apps/api/data}"
# Use this checkout's contracts package even if the venv has another checkout installed in editable mode.
export PYTHONPATH="$ROOT/packages/contracts${PYTHONPATH:+:$PYTHONPATH}"
cd "$ROOT/apps/api"
[ "${CR_E2E_LLM:-}" = fixed ] || exec "$VENV/bin/uvicorn" app.main:app --host 127.0.0.1 --port "$PORT"
"$VENV/bin/uvicorn" app.main:app --host 127.0.0.1 --port "$PORT"
