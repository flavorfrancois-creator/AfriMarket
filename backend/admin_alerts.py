"""Administrator alerts (refund problems, financial anomalies, disputes, sourcing problems).

An alert is deduplicated by `dedupe`, so a recurring problem raises ONE open alert and ONE notification.
"""
from typing import Optional

from pymongo.errors import DuplicateKeyError

from business import notify
from db import db, new_id, now_iso

KINDS = {"REFUND_PROBLEM", "FINANCIAL_ANOMALY", "DISPUTE", "SOURCING_PROBLEM", "MESSAGING_PROBLEM"}
TITLES = {"REFUND_PROBLEM": "Problème de remboursement", "FINANCIAL_ANOMALY": "Anomalie financière",
          "DISPUTE": "Litige commercial", "SOURCING_PROBLEM": "Problème d'approvisionnement",
          "MESSAGING_PROBLEM": "Problème d'envoi (e-mail/SMS)"}


async def raise_alert(kind: str, message: str, *, order_id: Optional[str] = None, ref: Optional[str] = None,
                      dedupe: str, detail: Optional[dict] = None, reporter_id: Optional[str] = None) -> Optional[dict]:
    """Creates an OPEN alert once per `dedupe` key (while open) and notifies staff. Never raises."""
    assert kind in KINDS
    try:
        alert = {"id": new_id(), "kind": kind, "message": message[:500], "order_id": order_id, "order_ref": ref,
                 "dedupe": dedupe, "open_key": dedupe, "detail": detail or {}, "reporter_id": reporter_id,
                 "status": "OPEN", "created_at": now_iso()}
        await db.admin_alerts.insert_one(alert)
    except DuplicateKeyError:
        return None
    except Exception:
        return None
    try:
        async for a in db.users.find({"role": {"$in": ["ADMIN", "SUPER_ADMIN"]}}, {"_id": 1}):
            await notify(str(a["_id"]), kind, TITLES[kind], message[:200], "/admin/sourcing")
    except Exception:
        pass
    return alert


async def setup_alerts():
    # Unique only while open: once resolved, the same problem can be raised again.
    await db.admin_alerts.create_index("open_key", unique=True, sparse=True)
    await db.admin_alerts.create_index([("status", 1), ("created_at", -1)])
