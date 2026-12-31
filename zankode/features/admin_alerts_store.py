# -*- coding: utf-8 -*-
"""Admin work-card alerts (delivered, resolved, stale-button lookups).

Extracted from :mod:`zankode.storage`, which re-exports every name here.
"""

from __future__ import annotations

from typing import Optional

from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..storage import _insert_returning_id, db, now

def record_admin_alert(
    kind: str,
    entity_id: int,
    admin_id: int,
    chat_id: int,
    message_id: int,
    has_photo: int = 0,
) -> int:
    """Remember one delivered admin work card so it can be retired later."""
    with db() as c:
        return _insert_returning_id(
            c,
            "INSERT INTO admin_alerts("
            "kind,entity_id,admin_id,chat_id,message_id,has_photo,created_at"
            ") VALUES(?,?,?,?,?,?,?)",
            (
                str(kind)[:40], int(entity_id), int(admin_id), int(chat_id),
                int(message_id), 1 if has_photo else 0, now(),
            ),
        )

def unresolved_admin_alerts(kind: str, entity_id: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM admin_alerts WHERE kind=? AND entity_id=? "
            "AND resolved_at IS NULL ORDER BY id",
            (str(kind)[:40], int(entity_id)),
        ).fetchall()

def mark_admin_alerts_resolved(alert_ids, actor: Optional[int]) -> int:
    """Retire the given cards; a second call resolves nothing."""
    ids = [int(a) for a in alert_ids or []]
    if not ids:
        return 0
    stamp = now()
    done = 0
    with db() as c:
        for alert_id in ids:
            cur = c.execute(
                "UPDATE admin_alerts SET resolved_at=?,resolved_by=? "
                "WHERE id=? AND resolved_at IS NULL",
                (stamp, actor, alert_id),
            )
            done += max(0, int(cur.rowcount or 0))
    return done

def admin_alert_resolution(kind: str, entity_id: int):
    """First resolution recorded for a work item, for a stale-button answer."""
    with db() as c:
        return c.execute(
            "SELECT resolved_by,resolved_at FROM admin_alerts "
            "WHERE kind=? AND entity_id=? AND resolved_at IS NOT NULL "
            "ORDER BY resolved_at LIMIT 1",
            (str(kind)[:40], int(entity_id)),
        ).fetchone()
