#!/usr/bin/env bash
# Isolated API for QA: own data dir, own instructor account, local Docker backend, no Proxmox settings.
# Reads ONLY OPENAI_API_KEY from the env file; the value is never printed.
#   CR_QA_DATA (required)  CR_QA_ADMIN_PASS (required)  CR_QA_ENV_FILE (required)  CR_QA_PORT=8111  CR_QA_VENV (required)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
KEY="$(sed -nE 's/^(export )?OPENAI_API_KEY=//p' "${CR_QA_ENV_FILE:?}" | tail -1 | sed -E "s/^[\"'](.*)[\"']\$/\1/")"
[ -n "$KEY" ] || { echo "OPENAI_API_KEY is empty in the env file" >&2; exit 1; }
for v in $(compgen -e | grep '^CR_PVE_' || true); do unset "$v"; done
export OPENAI_API_KEY="$KEY" CR_DATA_DIR="${CR_QA_DATA:?}" CR_DEPLOY_BACKEND=local-docker CR_LAB_SWEEPER=false
export CR_ADMIN_USER=qa-instructor CR_ADMIN_PASS="${CR_QA_ADMIN_PASS:?}"
export PYTHONPATH="$ROOT/packages/contracts"
cd "$ROOT/apps/api"
exec "${CR_QA_VENV:?}/bin/python" -m uvicorn app.main:app --host 127.0.0.1 --port "${CR_QA_PORT:-8111}"
