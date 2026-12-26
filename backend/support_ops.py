"""Step 7: Support tickets, security incidents and a read-only system status for operators."""
import os
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from db import db, new_id, now_iso
from rbac import require_module
from security import get_current_user

router = APIRouter(prefix="/api")
TICKET_STATUS = ("OPEN", "IN_PROGRESS", "RESOLVED", "CLOSED")
SEVERITY = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
INCIDENT_STATUS = ("OPEN", "INVESTIGATING", "MITIGATED", "CLOSED")
_started = time.time()


class TicketReq(BaseModel):
    subject: str
    message: str
    order_id: Optional[str] = None


class TicketUpdate(BaseModel):
    status: Optional[str] = None
    reply: Optional[str] = None


class IncidentReq(BaseModel):
    title: str
    severity: str = "MEDIUM"
    description: str = ""


class IncidentUpdate(BaseModel):
    status: Optional[str] = None
    severity: Optional[str] = None
    note: Optional[str] = None


@router.post("/support/tickets")
async def open_ticket(req: TicketReq, user: dict = Depends(get_current_user)):
    if not req.subject.strip() or not req.message.strip():
        raise HTTPException(status_code=400, detail="Sujet et message requis")
    doc = {"id": new_id(), "user_id": user["id"], "user_email": user.get("email"), "subject": req.subject.strip()[:200],
           "order_id": req.order_id, "status": "OPEN", "created_at": now_iso(), "updated_at": now_iso(),
           "messages": [{"from": "USER", "by": user["id"], "text": req.message.strip()[:4000], "at": now_iso()}]}
    await db.support_tickets.insert_one(dict(doc))
    return doc


@router.get("/support/tickets")
async def my_tickets(user: dict = Depends(get_current_user)):
    return await db.support_tickets.find({"user_id": user["id"]}, {"_id": 0}).sort("updated_at", -1).to_list(100)


@router.get("/admin/support/tickets")
async def admin_tickets(status: Optional[str] = None, user: dict = Depends(require_module("orders"))):
    q = {"status": status} if status else {}
    return await db.support_tickets.find(q, {"_id": 0}).sort("updated_at", -1).to_list(300)


@router.put("/admin/support/tickets/{tid}")
async def update_ticket(tid: str, req: TicketUpdate, user: dict = Depends(require_module("orders"))):
    t = await db.support_tickets.find_one({"id": tid})
    if not t:
        raise HTTPException(status_code=404, detail="Ticket introuvable")
    upd, push = {"updated_at": now_iso()}, None
    if req.status:
        if req.status not in TICKET_STATUS:
            raise HTTPException(status_code=400, detail="Statut inconnu")
        upd["status"] = req.status
    if req.reply and req.reply.strip():
        push = {"from": "STAFF", "by": user["id"], "text": req.reply.strip()[:4000], "at": now_iso()}
        upd.setdefault("status", "IN_PROGRESS" if t["status"] == "OPEN" else t["status"])
    op = {"$set": upd}
    if push:
        op["$push"] = {"messages": push}
    await db.support_tickets.update_one({"id": tid}, op)
    return {"ok": True}


@router.get("/admin/incidents")
async def list_incidents(user: dict = Depends(require_module("audit"))):
    return await db.security_incidents.find({}, {"_id": 0}).sort("created_at", -1).to_list(300)


@router.post("/admin/incidents")
async def create_incident(req: IncidentReq, user: dict = Depends(require_module("audit"))):
    if req.severity not in SEVERITY or not req.title.strip():
        raise HTTPException(status_code=400, detail="Titre et gravité valides requis")
    doc = {"id": new_id(), "title": req.title.strip()[:200], "severity": req.severity, "description": req.description[:4000],
           "status": "OPEN", "created_by": user["id"], "created_at": now_iso(), "timeline": [
               {"at": now_iso(), "by": user["id"], "event": "Incident ouvert"}]}
    await db.security_incidents.insert_one(dict(doc))
    return doc


@router.put("/admin/incidents/{iid}")
async def update_incident(iid: str, req: IncidentUpdate, user: dict = Depends(require_module("audit"))):
    inc = await db.security_incidents.find_one({"id": iid})
    if not inc:
        raise HTTPException(status_code=404, detail="Incident introuvable")
    upd, events = {}, []
    if req.status:
        if req.status not in INCIDENT_STATUS:
            raise HTTPException(status_code=400, detail="Statut inconnu")
        upd["status"] = req.status
        events.append(f"Statut → {req.status}")
    if req.severity:
        if req.severity not in SEVERITY:
            raise HTTPException(status_code=400, detail="Gravité inconnue")
        upd["severity"] = req.severity
        events.append(f"Gravité → {req.severity}")
    if req.note and req.note.strip():
        events.append(req.note.strip()[:1000])
    if not events:
        return {"ok": True}
    op = {"$push": {"timeline": {"$each": [{"at": now_iso(), "by": user["id"], "event": e} for e in events]}}}
    if upd:
        op["$set"] = upd
    await db.security_incidents.update_one({"id": iid}, op)
    return {"ok": True}


@router.get("/admin/system-status")
async def system_status(user: dict = Depends(require_module("settings"))):
    t0 = time.time()
    try:
        await db.command("ping")
        db_ok, err = True, None
    except Exception as e:  # reported to the operator, never raised
        db_ok, err = False, str(e)[:200]
    latest_fx = await db.fx_rates.find_one({"auto": True}, sort=[("created_at", -1)])
    return {
        "uptime_s": int(time.time() - _started),
        "db": {"ok": db_ok, "latency_ms": int((time.time() - t0) * 1000), "error": err},
        "open_tickets": await db.support_tickets.count_documents({"status": {"$in": ["OPEN", "IN_PROGRESS"]}}),
        "open_incidents": await db.security_incidents.count_documents({"status": {"$ne": "CLOSED"}}),
        "open_alerts": await db.admin_alerts.count_documents({"status": "OPEN"}),
        "last_fx_sync": (latest_fx or {}).get("created_at"),
        "config": {k: bool(os.environ.get(k)) for k in ("CORS_ORIGINS", "FRONTEND_URL", "FX_SYNC_INTERVAL_S", "RATE_LIMIT_PER_MIN")},
    }
