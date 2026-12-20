"""Admin back-office for sourcing orders, refunds, alerts and financial reconciliation (D8)."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import admin_alerts
from business import audit_log
from db import db, now_iso, serialize
from rbac import require_module
from security import get_current_user
from sourcing_orders import _event, _present

router = APIRouter(prefix="/api")

REFUND_KINDS = ["ITEM_REFUND", "PRICE_DIFF_REFUND", "CANCELLATION_REFUND", "PENALTY", "FEE"]


class DisputeReq(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


class ResolveReq(BaseModel):
    note: str = Field(default="", max_length=500)


@router.post("/sourcing-orders/{so_id}/dispute")
async def open_dispute(so_id: str, req: DisputeReq, user: dict = Depends(get_current_user)):
    so = await db.sourcing_orders.find_one({"id": so_id})
    if not so or user["id"] not in (so["customer_id"], so["seller_id"]):
        raise HTTPException(status_code=404, detail="Commande introuvable")
    alert = await admin_alerts.raise_alert("DISPUTE", f"Litige sur la commande {so['order_ref']} : {req.reason}", order_id=so["order_id"],
                                           ref=so["order_ref"], dedupe=f"dispute:{so_id}:{user['id']}", reporter_id=user["id"])
    if not alert:
        raise HTTPException(status_code=409, detail="Un litige de votre part est déjà ouvert sur cette commande.")
    await _event(so_id, "DISPUTE_OPENED", user, {"reason": req.reason})
    return {"alert": serialize(alert)}


@router.get("/admin/sourcing/orders")
async def admin_orders(status: Optional[str] = None, q: Optional[str] = None, user: dict = Depends(require_module("orders"))):
    counts = {}
    async for so in db.sourcing_orders.find({}, {"status": 1}):
        counts[so["status"]] = counts.get(so["status"], 0) + 1
    query = {}
    if status:
        query["status"] = status
    if q:
        query["order_ref"] = {"$regex": q.strip(), "$options": "i"}
    rows = await db.sourcing_orders.find(query).sort("updated_at", -1).to_list(300)
    refunding = await db.sourcing_orders.count_documents({"cancellation.status": {"$in": ["CANCELLATION_PENDING", "REFUND_PENDING"]}})
    return {"counts": counts, "refunds_pending": refunding,
            "orders": [{k: r.get(k) for k in ("id", "order_ref", "status", "seller_id", "customer_id", "currency", "partially_cancelled", "updated_at")}
                       | {"cancellation_status": (r.get("cancellation") or {}).get("status")} for r in rows]}


@router.get("/admin/sourcing/orders/{so_id}")
async def admin_order_detail(so_id: str, user: dict = Depends(require_module("orders"))):
    so = await db.sourcing_orders.find_one({"id": so_id})
    if not so:
        raise HTTPException(status_code=404, detail="Commande introuvable")
    events = await db.sourcing_order_events.find({"order_id": so_id}).sort("created_at", 1).to_list(500)
    entries = await db.ledger_entries.find({"order_id": so["order_id"]}).sort("created_at", 1).to_list(500)
    alerts = await db.admin_alerts.find({"order_id": so["order_id"]}).sort("created_at", -1).to_list(50)
    return {"sourcing_order": await _present(so), "events": [serialize(e) for e in events],
            "ledger": [serialize(e) for e in entries], "alerts": [serialize(a) for a in alerts]}


@router.get("/admin/sourcing/refunds")
async def admin_refunds(user: dict = Depends(require_module("orders"))):
    entries = await db.ledger_entries.find({"kind": {"$in": REFUND_KINDS}}).sort("created_at", -1).to_list(500)
    pending = await db.sourcing_orders.find({"cancellation.status": {"$in": ["CANCELLATION_PENDING", "REFUND_PENDING"]}}).to_list(200)
    totals = {}
    for e in entries:
        key = (e["currency"], e["kind"])
        totals[key] = round(totals.get(key, 0) + e["amount"], 2)
    return {"entries": [serialize(e) for e in entries],
            "pending": [{"id": p["id"], "order_ref": p["order_ref"], "status": p["cancellation"]["status"]} for p in pending],
            "totals": [{"currency": c, "kind": k, "amount": v} for (c, k), v in sorted(totals.items())]}


@router.get("/admin/alerts")
async def list_alerts(status: Optional[str] = None, user: dict = Depends(require_module("orders"))):
    rows = await db.admin_alerts.find({"status": status} if status else {}).sort("created_at", -1).to_list(300)
    return {"alerts": [serialize(a) for a in rows]}


@router.post("/admin/alerts/{alert_id}/resolve")
async def resolve_alert(alert_id: str, req: ResolveReq, user: dict = Depends(require_module("orders"))):
    # Atomic claim; clearing open_key lets the same problem be raised again later.
    res = await db.admin_alerts.update_one({"id": alert_id, "status": "OPEN"},
                                           {"$set": {"status": "RESOLVED", "resolved_by": user["id"], "resolved_at": now_iso(), "note": req.note},
                                            "$unset": {"open_key": ""}})
    if not res.modified_count:
        raise HTTPException(status_code=409, detail="Alerte introuvable ou déjà traitée.")
    await audit_log(user, "RESOLVE_ALERT", "admin_alert", alert_id, "OPEN", "RESOLVED")
    return {"status": "RESOLVED"}


GRACE_S = 300  # operations younger than this may still be in flight


async def run_reconcile(grace_s: Optional[int] = None) -> list:
    """Detects ledger entries whose wallet effect is missing and stuck refunds. Raises one alert per problem."""
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=GRACE_S if grace_s is None else grace_s)).isoformat()
    found = []
    async for e in db.ledger_entries.find({"created_at": {"$lt": cutoff}}):
        has_tx = await db.wallet_transactions.find_one({"ledger_id": e["id"]})
        if not has_tx or not e.get("wallet_applied"):
            msg = f"Écriture {e['kind']} de {e['amount']} {e['currency']} sans effet complet sur le portefeuille."
            found.append({"ledger_id": e["id"], "message": msg})
            await admin_alerts.raise_alert("FINANCIAL_ANOMALY", msg, order_id=e.get("order_id"), dedupe=f"ledger:{e['id']}")
    async for so in db.sourcing_orders.find({"cancellation.status": {"$in": ["CANCELLATION_PENDING", "REFUND_PENDING"]},
                                             "cancellation.requested_at": {"$lt": cutoff}}):
        msg = f"Remboursement de la commande {so['order_ref']} bloqué ({so['cancellation']['status']})."
        found.append({"order_ref": so["order_ref"], "message": msg})
        await admin_alerts.raise_alert("REFUND_PROBLEM", msg, order_id=so["order_id"], ref=so["order_ref"], dedupe=f"refund:{so['id']}")
    return found


@router.post("/admin/sourcing/reconcile")
async def reconcile(user: dict = Depends(require_module("orders"))):
    return {"anomalies": await run_reconcile()}


async def reconcile_loop(interval_s: int = 3600):
    """Scheduled financial control; alerts are deduplicated, so several server processes are harmless."""
    await asyncio.sleep(180)
    while True:
        try:
            await run_reconcile()
        except Exception:
            logging.getLogger(__name__).exception("Scheduled financial reconciliation failed")
        await asyncio.sleep(interval_s)


async def setup_sourcing_admin():
    await admin_alerts.setup_alerts()
