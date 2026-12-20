"""Full cancellation of a sourcing order (D7).

The client sees a transparent breakdown first and confirms the exact refund. Retentions (a % of the delivery fee and the
operation fee) come from the pricing parameters frozen when the seller accepted the order. Money moves only through the
idempotent ledger: one gross refund credit, then one debit per retention, so every amount is traceable.
Statuses: CANCELLATION_PENDING -> REFUND_PENDING -> REFUNDED (an interrupted request is resumed, never repeated).
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import ledger
from admin_alerts import raise_alert
from business import audit_log, notify
from db import db, new_id, now_iso, serialize
from pricing_rules import money
from rbac import require_module
from security import get_current_user
from sourcing_orders import _event, _present, _recompute, restore_stock

router = APIRouter(prefix="/api")

NOT_CANCELLABLE_ORDER = ("EXPEDIEE", "LIVREE", "ANNULEE", "REJETEE")


class CancelReq(BaseModel):
    expected_refund: float


def compute_cancellation(items: list, finance: dict) -> dict:
    """Pure breakdown. `items` are all items of the order; cancelled ones were already refunded individually."""
    active = [i for i in items if i["status"] != "CANCELLED"]
    initial_goods = sum(i["qty"] * i["initial_unit_price"] for i in items)
    delivery = float(finance.get("delivery_fee") or 0)
    initial_total = money(initial_goods + delivery)
    goods = money(sum(i["qty"] * i["unit_price"] for i in active))
    gross = money(float(goods) + delivery)
    cancel_cfg = (finance.get("config_snapshot") or {}).get("cancellation") or {}
    pct = float(cancel_cfg.get("delivery_fee_pct", 0))
    delivery_penalty = min(money(delivery * pct / 100), gross)
    op_fee = float(finance.get("operation_fee") or 0) if cancel_cfg.get("keep_operation_fee", True) else 0.0
    op_applied = min(money(op_fee), money(float(gross) - float(delivery_penalty)))
    refund = money(float(gross) - float(delivery_penalty) - float(op_applied))
    return {"currency": finance.get("currency"), "initial_total": float(initial_total), "goods_to_refund": float(goods),
            "delivery_fee": delivery, "gross_refundable": float(gross), "delivery_penalty_pct": pct,
            "delivery_penalty": float(delivery_penalty), "operation_fee": float(op_applied),
            "total_retained": float(money(float(delivery_penalty) + float(op_applied))), "refund": float(refund),
            "rules_missing": bool(finance.get("rules_missing")), "items_cancelled": len(active)}


async def _customer_workspace(so_id: str, user: dict) -> dict:
    so = await db.sourcing_orders.find_one({"id": so_id})
    if not so or so["customer_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Commande introuvable")
    return so


async def _preview(so: dict) -> dict:
    items = await db.sourcing_items.find({"sourcing_order_id": so["id"]}).to_list(500)
    return compute_cancellation(items, so.get("finance") or {})


@router.get("/sourcing-orders-mine/{so_id}/cancellation-preview")
async def cancellation_preview(so_id: str, user: dict = Depends(get_current_user)):
    so = await _customer_workspace(so_id, user)
    if so.get("cancellation"):
        return {"preview": so["cancellation"], "already_cancelled": True}
    return {"preview": await _preview(so), "already_cancelled": False}


@router.post("/sourcing-orders-mine/{so_id}/cancel")
async def cancel_sourcing_order(so_id: str, req: CancelReq, user: dict = Depends(get_current_user)):
    so = await _customer_workspace(so_id, user)
    if not so.get("cancellation"):
        order = await db.orders.find_one({"id": so["order_id"]})
        if not order or order.get("status") in NOT_CANCELLABLE_ORDER:
            raise HTTPException(status_code=409, detail="Cette commande ne peut plus être annulée.")
        if so["status"] == "CANCELLED":
            raise HTTPException(status_code=409, detail="Commande déjà annulée.")
        preview = await _preview(so)
        if abs(preview["refund"] - float(req.expected_refund)) > 0.005:
            raise HTTPException(status_code=409, detail="Les montants ont changé : consultez à nouveau le récapitulatif.")
        record = {**preview, "id": new_id(), "status": "CANCELLATION_PENDING", "requested_at": now_iso(), "requested_by": user["id"]}
        # Atomic claim: only one request can start the cancellation of a given order.
        claimed = await db.sourcing_orders.update_one({"id": so_id, "cancellation": {"$exists": False}, "delivery_status": {"$exists": False}},
                                                   {"$set": {"cancellation": record}})
        if claimed.modified_count:
            await _event(so_id, "CANCELLATION_REQUESTED", user, {k: preview[k] for k in ("refund", "total_retained")})
        so = await db.sourcing_orders.find_one({"id": so_id})
        if not so.get("cancellation"):
            raise HTTPException(status_code=409, detail="Cette commande ne peut plus être annulée.")
    try:
        return await _finish(so, user)
    except HTTPException:
        raise
    except Exception as e:
        await raise_alert("REFUND_PROBLEM", f"Échec du remboursement de la commande {so['order_ref']} : {e}", order_id=so["order_id"],
                          ref=so["order_ref"], dedupe=f"refund:{so['id']}")
        raise


async def _finish(so: dict, actor: dict) -> dict:
    """Idempotent: every step can be replayed after a crash without moving money twice."""
    rec = so["cancellation"]
    cur = rec["currency"]
    if rec["status"] == "CANCELLATION_PENDING":
        await db.price_changes.update_many({"sourcing_order_id": so["id"], "status": {"$in": ["PENDING", "AWAITING_FUNDS", "PROCESSING"]}},
                                           {"$set": {"status": "CANCELLED"}})
        await db.sourcing_items.update_many({"sourcing_order_id": so["id"], "status": {"$ne": "CANCELLED"}},
                                            {"$set": {"status": "CANCELLED", "cancelled_at": now_iso(),
                                                      "cancelled_by": "CLIENT_FULL_CANCELLATION", "updated_at": now_iso()}})
        await db.sourcing_orders.update_one({"id": so["id"], "cancellation.status": "CANCELLATION_PENDING"},
                                            {"$set": {"cancellation.status": "REFUND_PENDING"}})
    base = f"order:{so['id']}:cancel"
    if rec["gross_refundable"] > 0:
        await ledger.post(key=f"{base}:refund", user_id=so["customer_id"], kind="CANCELLATION_REFUND", amount=rec["gross_refundable"],
                          currency=cur, order_id=so["order_id"], ref_id=rec["id"], actor_id=actor["id"],
                          description=f"Remboursement annulation commande {so['order_ref']} (avant retenues)",
                          detail={"goods": rec["goods_to_refund"], "delivery_fee": rec["delivery_fee"]})
    for kind, field, label in (("PENALTY", "delivery_penalty", "Pénalité d'annulation (frais de livraison)"),
                               ("FEE", "operation_fee", "Frais d'opération retenus")):
        if rec[field] > 0:
            await ledger.post(key=f"{base}:{field}", user_id=so["customer_id"], kind=kind, amount=rec[field], currency=cur,
                              order_id=so["order_id"], ref_id=rec["id"], actor_id=actor["id"],
                              description=f"{label} - commande {so['order_ref']}", detail={"pct": rec["delivery_penalty_pct"]})
    won = await db.sourcing_orders.update_one({"id": so["id"], "cancellation.status": "REFUND_PENDING"},
                                              {"$set": {"cancellation.status": "REFUNDED", "cancellation.refunded_at": now_iso()}})
    if won.modified_count:  # only the request that completes the refund notifies and closes the order
        async for it in db.sourcing_items.find({"sourcing_order_id": so["id"]}):
            await restore_stock(it)
        await _recompute(so["id"])
        await db.orders.update_one({"id": so["order_id"], "status": {"$nin": list(NOT_CANCELLABLE_ORDER)}},
                                   {"$set": {"status": "ANNULEE", "cancelled_at": now_iso(), "cancelled_by": actor["id"],
                                             "refund_amount": rec["refund"], "refund_currency": cur, "sourcing_cancelled": True},
                                    "$push": {"status_history": {"status": "ANNULEE", "at": now_iso(), "by": actor["id"]}}})
        await db.wallet_transactions.delete_many({"order_id": so["order_id"], "status": {"$in": ["PENDING", "AWAITING_VALIDATION"]}})
        await _event(so["id"], "CANCELLED_REFUNDED", actor, {"refund": rec["refund"], "retained": rec["total_retained"]})
        await audit_log(actor, "SOURCING_ORDER_CANCEL", "order", so["order_id"], None, f"refund {rec['refund']} {cur}, retained {rec['total_retained']}")
        await notify(so["customer_id"], "ORDER_CANCELLED", "Commande annulée",
                     f"Commande {so['order_ref']} annulée. {rec['refund']} {cur} remboursés (retenues : {rec['total_retained']} {cur}).",
                     f"/account/orders?order_id={so['order_id']}")
        await notify(so["seller_id"], "ORDER_CANCELLED", "Annulation de commande", f"Le client a annulé la commande {so['order_ref']}.",
                     f"/merchant/sourcing-orders/{so['id']}")
    final = await db.sourcing_orders.find_one({"id": so["id"]})
    return {"status": final["status"], "cancellation": serialize(final["cancellation"])}


# ---------------------------------------------------------------- admin
@router.get("/admin/sourcing-cancellations")
async def admin_list(status: Optional[str] = None, user: dict = Depends(require_module("orders"))):
    q = {"cancellation": {"$exists": True}}
    if status:
        q["cancellation.status"] = status
    rows = await db.sourcing_orders.find(q).sort("updated_at", -1).to_list(500)
    return {"cancellations": [{"id": r["id"], "order_ref": r["order_ref"], "customer_id": r["customer_id"], "seller_id": r["seller_id"],
                               "cancellation": serialize(r["cancellation"])} for r in rows]}


@router.post("/admin/sourcing-cancellations/{so_id}/resume")
async def admin_resume(so_id: str, user: dict = Depends(require_module("orders"))):
    """Completes an interrupted cancellation/refund. Safe to call repeatedly (idempotent ledger)."""
    so = await db.sourcing_orders.find_one({"id": so_id, "cancellation": {"$exists": True}})
    if not so:
        raise HTTPException(status_code=404, detail="Annulation introuvable")
    return await _finish(so, user)
