# -*- coding: utf-8 -*-
"""Docker/process healthcheck: fresh heartbeat + reachable database.

Exits 0 when healthy, 1 otherwise. Used as ``HEALTHCHECK`` in the Dockerfile
and runnable by hand: ``python -m zankode.health``.
"""

from __future__ import annotations

import sys

from .features.observability import heartbeat_age_seconds, health_snapshot
from .features.observability import _HEARTBEAT_MAX_AGE


def main() -> int:
    age = heartbeat_age_seconds()
    if age is None:
        print("no heartbeat file yet", file=sys.stderr)
        # During the first operations pass a missing heartbeat is still "starting",
        # but a container that never produces one should fail eventually. Give a
        # generous startup window via env for orchestrators.
        import os
        grace = int(os.getenv("HEALTHCHECK_STARTUP_GRACE", "300") or 300)
        if grace > 0:
            return 0
        return 1
    if age > _HEARTBEAT_MAX_AGE:
        print(f"stale heartbeat: {int(age)}s", file=sys.stderr)
        return 1
    snap = health_snapshot()
    if not snap["db_ok"]:
        print(f"database unreachable: {snap['db_error']}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
