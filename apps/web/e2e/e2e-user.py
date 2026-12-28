"""Create or remove the throwaway instructor account the browser e2e signs in with (see global-setup.ts).

usage: CR_E2E_USER=... CR_E2E_PASS=... e2e-user.py create|delete   (CR_DATA_DIR selects the store, as in seed-scenario.py)
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
os.environ.setdefault("CR_DATA_DIR", str(ROOT / "apps" / "api" / "data"))
sys.path[:0] = [str(ROOT / "apps" / "api"), str(ROOT / "packages" / "contracts")]

from app import store_auth  # noqa: E402

name = os.environ["CR_E2E_USER"]
if not name.startswith("e2e_"):
    raise SystemExit("refusing to touch an account that is not an e2e_ account")
if sys.argv[1] == "create":
    store_auth.create_user(name, os.environ["CR_E2E_PASS"], "instructor")
elif sys.argv[1] == "delete":
    user = store_auth.get_user_by_username(name)
    if user:
        with store_auth._LOCK, store_auth._conn() as c:
            c.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
            c.execute("DELETE FROM users WHERE id=?", (user["id"],))
else:
    raise SystemExit(__doc__)
