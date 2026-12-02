"""Find (and with --apply, destroy) PVE workers that no reservation holds.

Usage: python -m app.deploy.pve_reaper [--apply]

Uses the same environment as the API (CR_PVE_* and CR_PVE_RESERVATION_DB). Only workers
created through that reservation database are destroyed; everything else is reported.
"""
from __future__ import annotations

import argparse
import json
import sys

from app.deploy.backends.proxmox import ProxmoxBackend


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="destroy the orphans found (default: report only)")
    args = parser.parse_args(argv)
    report = ProxmoxBackend.from_env().reap_orphans(apply=args.apply)
    json.dump(report, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
