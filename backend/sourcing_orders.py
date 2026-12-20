"""Dependent-seller workspace: per-item sourcing statuses, price changes, refunds, shop transfers.

An existing catalogue order (db.orders) is attached to a workspace (`sourcing_orders`). Each order line becomes a
`sourcing_items` document with its own status, so refusing / cancelling one item never touches the others.
Money only moves through `ledger.post` (idempotent, append-only). Cancellation of a whole order is D7.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

import ledger
import pricing_admin
import pricing_rules
from admin_alerts import raise_alert
from business import audit_log, notify, wallet_balances
from db import db, new_id, now_iso, serialize
from rbac import require_module
from security import get_current_user
from sourcing_points import require_sales_profile

router = APIRouter(prefix="/api")

ITEM_STATUSES = {"TO_SOURCE", "PENDING_PRICE_APPROVAL", "AWAITING_FUNDS", "PURCHASED", "UNAVAILABLE", "CANCELLED"}
CHANGE_OPEN = ("PENDING", "AWAITING_FUNDS")


def derive_order_status(item_statuses: list, planned: bool) -> str:
    """Order-level status computed from the item statuses (single source of truth)."""
    active = [s for s in item_statuses if s != "CANCELLED"]
    if not active:
        return "CANCELLED"
    if "AWAITING_FUNDS" in active:
        return "AWAITING_EXTRA_PAYMENT"
    if "PENDING_PRICE_APPROVAL" in active:
        return "AWAITING_CLIENT_APPROVAL"
    if all(s == "PURCHASED" for s in active):
        return "SOURCED"
    if "PURCHASED" in active:
        return "SOURCING_IN_PROGRESS"
    return "SOURCING_PLANNED" if planned else "ACCEPTED"


class CreateReq(BaseModel):
    order_id: str
    plan_id: Optional[str] = None


class PriceReq(BaseModel):
    observed_unit_price: float = Field(gt=0)
    note: str = Field(default="", max_length=300)


class TransferReq(BaseModel):
    sale_point_id: str
    offer_id: Optional[str] = None
    reason: str = Field(default="", max_length=300)


class RespondReq(BaseModel):
    accept: bool


async def _event(order_id: str, kind: str, actor: dict, detail: dict, item_id: Optional[str] = None):
    await db.sourcing_order_events.insert_one({"id": new_id(), "order_id": order_id, "item_id": item_id, "kind": kind,
                                               "actor_id": actor["id"], "detail": detail, "created_at": now_iso()})


async def _recompute(so_id: str) -> str:
    so = await db.sourcing_orders.find_one({"id": so_id})
    items = await db.sourcing_items.find({"sourcing_order_id": so_id}).to_list(500)
    status = so.get("delivery_status") or derive_order_status([i["status"] for i in items], bool(so.get("plan_id")))
    cancelled = sum(1 for i in items if i["status"] == "CANCELLED")
    await db.sourcing_orders.update_one({"id": so_id}, {"$set": {
        "status": status, "partially_cancelled": 0 < cancelled < len(items), "updated_at": now_iso()}})
    return status


async def _freeze_finance(order: dict, shop: dict, currency: str, rate: float) -> dict:
    """Copy of the pricing parameters and fees at acceptance time: later admin changes never alter this order."""
    delivery = round(float(order.get("buyer_shipping") or 0), 2)
    out = {"delivery_fee": delivery, "currency": currency, "config_snapshot": None, "operation_fee": 0.0,
           "operation_detail": None, "rules_missing": True, "warning": None}
    country = shop.get("country") or order.get("destination_country") or ""
    try:
        cfg = await pricing_admin.get_active_config(country)
        eligible = sum(float(i["unit_price"]) * int(i["qty"]) for i in order["items"]) * rate
        eligible_cfg = await pricing_admin.convert_amount(eligible, currency, cfg["currency"])
        detail = pricing_rules.operation_fee(cfg, eligible_cfg["amount"])
        back = await pricing_admin.convert_amount(detail["fee"], cfg["currency"], currency)
        out.update({"config_snapshot": pricing_rules.snapshot_config(cfg), "operation_fee": float(back["amount"]),
                    "operation_detail": detail, "rules_missing": False})
    except (LookupError, ValueError) as e:
        out["warning"] = str(e)
    return out


async def _own_workspace(so_id: str, user: dict) -> dict:
    so = await db.sourcing_orders.find_one({"id": so_id})
    if not so or so["seller_id"] != user["id"]:  # never reveal other sellers' orders
        raise HTTPException(status_code=404, detail="Commande introuvable")
    return so


async def _own_item(so_id: str, item_id: str, user: dict):
    so = await _own_workspace(so_id, user)
    if so.get("cancellation"):
        raise HTTPException(status_code=409, detail="Cette commande est en cours d'annulation ou annulée.")
    item = await db.sourcing_items.find_one({"id": item_id, "sourcing_order_id": so_id})
    if not item:
        raise HTTPException(status_code=404, detail="Article introuvable")
    return so, item


async def _claim_item(item: dict, from_statuses, to_status: str, extra: Optional[dict] = None) -> bool:
    res = await db.sourcing_items.update_one({"id": item["id"], "status": {"$in": list(from_statuses)}},
                                             {"$set": {"status": to_status, "updated_at": now_iso(), **(extra or {})}})
    return bool(res.modified_count)


def _amount(item: dict, unit_price: Optional[float] = None) -> float:
    return round(item["qty"] * (item["unit_price"] if unit_price is None else unit_price), 2)


async def _present(so: dict) -> dict:
    items = await db.sourcing_items.find({"sourcing_order_id": so["id"]}).to_list(500)
    spids = {i["sale_point_id"] for i in items if i.get("sale_point_id")}
    sps = {s["id"]: s async for s in db.sale_points.find({"id": {"$in": list(spids)}})} if spids else {}
    changes = await db.price_changes.find({"sourcing_order_id": so["id"]}).to_list(500)
    out = []
    for i in items:
        d = serialize(i)
        sp = sps.get(i.get("sale_point_id"))
        d["sale_point"] = {k: sp.get(k) for k in ("id", "name", "address", "city", "lat", "lon")} if sp else None
        d["price_changes"] = [serialize(c) for c in changes if c["item_id"] == i["id"]]
        out.append(d)
    return {**serialize(so), "items": out}


# ---------------------------------------------------------------- seller
@router.post("/sourcing-orders")
async def create_workspace(req: CreateReq, user: dict = Depends(require_sales_profile("DEPENDENT"))):
    order = await db.orders.find_one({"id": req.order_id})
    shop = await db.shops.find_one({"id": order["shop_id"]}) if order else None
    if not order or not shop or shop.get("owner_id") != user["id"]:
        raise HTTPException(status_code=404, detail="Commande introuvable")
    if order.get("status") in ("ANNULEE", "REJETEE"):
        raise HTTPException(status_code=409, detail="Cette commande est annulée.")
    existing = await db.sourcing_orders.find_one({"order_id": order["id"]})
    if existing:
        return {"sourcing_order": await _present(existing), "created": False}
    plan = None
    if req.plan_id:
        plan = await db.sourcing_plans.find_one({"id": req.plan_id, "seller_id": user["id"], "status": "ACTIVE"})
        if not plan:
            raise HTTPException(status_code=404, detail="Plan introuvable ou inactif")
        if plan.get("order_id"):
            raise HTTPException(status_code=409, detail="Ce plan est déjà lié à une commande.")
    rate = float(order.get("fx_rate") or 1)
    currency = order.get("buyer_currency") or order["currency"]
    finance = await _freeze_finance(order, shop, currency, rate)
    so = {"id": new_id(), "order_id": order["id"], "order_ref": order["ref"], "seller_id": user["id"], "finance": finance,
          "customer_id": order["customer_id"], "currency": currency, "status": "ACCEPTED", "plan_id": None,
          "partially_cancelled": False, "created_at": now_iso(), "updated_at": now_iso()}
    try:
        await db.sourcing_orders.insert_one(so)
    except DuplicateKeyError:  # concurrent creation: the unique order_id index decides
        return {"sourcing_order": await _present(await db.sourcing_orders.find_one({"order_id": order["id"]})), "created": False}
    lines = {}
    if plan:
        claimed = await db.sourcing_plans.update_one({"id": plan["id"], "order_id": None}, {"$set": {"order_id": order["id"]}})
        if claimed.modified_count:
            so["plan_id"] = plan["id"]
            await db.sourcing_orders.update_one({"id": so["id"]}, {"$set": {"plan_id": plan["id"]}})
            for stop in plan["solution"]["stops"]:
                for ln in stop["items"]:
                    lines[ln["item_id"]] = (stop["sale_point_id"], ln["offer_id"])
    for idx, oi in enumerate(order["items"]):
        sp_id, offer_id = lines.get(oi["product_id"], (None, None))
        await db.sourcing_items.insert_one({
            "id": new_id(), "sourcing_order_id": so["id"], "order_id": order["id"], "seller_id": user["id"],
            "customer_id": order["customer_id"], "line_index": idx, "product_id": oi["product_id"], "name": oi["name"],
            "variant_label": oi.get("variant_label") or "", "qty": int(oi["qty"]),
            "initial_unit_price": round(float(oi["unit_price"]) * rate, 2),
            "unit_price": round(float(oi["unit_price"]) * rate, 2), "currency": currency, "status": "TO_SOURCE",
            "sale_point_id": sp_id, "offer_id": offer_id, "created_at": now_iso(), "updated_at": now_iso()})
    await _recompute(so["id"])
    await _event(so["id"], "ACCEPTED", user, {"plan_id": so["plan_id"]})
    await audit_log(user, "SOURCING_ORDER_ACCEPT", "order", order["id"], None, so["id"])
    await notify(order["customer_id"], "SOURCING_ACCEPTED", "Commande acceptée",
                 f"Votre commande {order['ref']} a été acceptée par le commercial.", f"/account/orders?order_id={order['id']}")
    return {"sourcing_order": await _present(await db.sourcing_orders.find_one({"id": so["id"]})), "created": True}


@router.get("/sourcing-orders")
async def list_workspaces(user: dict = Depends(require_sales_profile("DEPENDENT"))):
    rows = await db.sourcing_orders.find({"seller_id": user["id"]}).sort("created_at", -1).to_list(200)
    return {"sourcing_orders": [serialize(r) for r in rows]}


@router.get("/sourcing-orders/{so_id}")
async def get_workspace(so_id: str, user: dict = Depends(require_sales_profile("DEPENDENT"))):
    so = await _own_workspace(so_id, user)
    events = await db.sourcing_order_events.find({"order_id": so_id}).sort("created_at", 1).to_list(500)
    return {"sourcing_order": await _present(so), "events": [serialize(e) for e in events]}


@router.post("/sourcing-orders/{so_id}/items/{item_id}/report-price")
async def report_price(so_id: str, item_id: str, req: PriceReq, user: dict = Depends(require_sales_profile("DEPENDENT"))):
    so, item = await _own_item(so_id, item_id, user)
    if item["status"] != "TO_SOURCE":
        raise HTTPException(status_code=409, detail="Un prix ne peut être signalé que pour un article à approvisionner.")
    old, new = item["unit_price"], round(req.observed_unit_price, 2)
    if new == old:
        return {"result": "UNCHANGED"}
    diff = round((new - old) * item["qty"], 2)
    change = {"id": new_id(), "sourcing_order_id": so_id, "order_id": so["order_id"], "item_id": item_id,
              "seller_id": user["id"], "customer_id": so["customer_id"], "old_unit_price": old, "new_unit_price": new,
              "qty": item["qty"], "difference": diff, "currency": item["currency"], "note": req.note,
              "sale_point_id": item.get("sale_point_id"), "status": "PENDING", "created_at": now_iso()}
    if diff < 0:
        # Cheaper than expected: the client gets the difference back, nothing to approve.
        if not await _claim_item(item, ["TO_SOURCE"], "TO_SOURCE", {"unit_price": new}):
            raise HTTPException(status_code=409, detail="Article modifié entre-temps.")
        change["status"] = "AUTO_REFUNDED"
        await db.price_changes.insert_one(change)
        await ledger.post(key=f"pricechange:{change['id']}:refund", user_id=so["customer_id"], kind="PRICE_DIFF_REFUND",
                          amount=-diff, currency=item["currency"], order_id=so["order_id"], item_id=item_id,
                          ref_id=change["id"], actor_id=user["id"],
                          description=f"Baisse de prix {item['name']} (commande {so['order_ref']})",
                          detail={"old": old, "new": new, "qty": item["qty"]})
        await _event(so_id, "PRICE_DECREASE", user, {"old": old, "new": new, "refund": -diff}, item_id)
        await notify(so["customer_id"], "PRICE_DECREASE", "Prix en baisse",
                     f"« {item['name']} » coûte moins cher : {-diff} {item['currency']} crédités.", f"/account/orders?order_id={so['order_id']}")
        await _recompute(so_id)
        return {"result": "REFUNDED", "price_change": serialize(change)}
    if not await _claim_item(item, ["TO_SOURCE"], "PENDING_PRICE_APPROVAL"):
        raise HTTPException(status_code=409, detail="Article modifié entre-temps.")
    await db.price_changes.insert_one(change)
    await _event(so_id, "PRICE_INCREASE_PROPOSED", user, {"old": old, "new": new, "extra": diff}, item_id)
    await notify(so["customer_id"], "PRICE_CHANGE", "Modification de prix à approuver",
                 f"« {item['name']} » passe de {old} à {new} {item['currency']} (supplément {diff} {item['currency']}).",
                 f"/account/orders?order_id={so['order_id']}")
    await _recompute(so_id)
    return {"result": "PENDING_APPROVAL", "price_change": serialize(change)}


@router.post("/sourcing-orders/{so_id}/items/{item_id}/purchase")
async def mark_purchased(so_id: str, item_id: str, user: dict = Depends(require_sales_profile("DEPENDENT"))):
    so, item = await _own_item(so_id, item_id, user)
    if not await _claim_item(item, ["TO_SOURCE"], "PURCHASED", {"purchased_at": now_iso()}):
        raise HTTPException(status_code=409, detail="L'article doit être à approvisionner (sans prix en attente).")
    await _event(so_id, "PURCHASED", user, {"unit_price": item["unit_price"]}, item_id)
    return {"status": await _recompute(so_id)}


@router.post("/sourcing-orders/{so_id}/items/{item_id}/unavailable")
async def mark_unavailable(so_id: str, item_id: str, user: dict = Depends(require_sales_profile("DEPENDENT"))):
    so, item = await _own_item(so_id, item_id, user)
    if not await _claim_item(item, ["TO_SOURCE"], "UNAVAILABLE"):
        raise HTTPException(status_code=409, detail="Article non modifiable dans son statut actuel.")
    await _event(so_id, "UNAVAILABLE", user, {"sale_point_id": item.get("sale_point_id")}, item_id)
    await raise_alert("SOURCING_PROBLEM", f"Article indisponible « {item['name']} » (commande {so['order_ref']}).", order_id=so["order_id"],
                      ref=so["order_ref"], dedupe=f"unavailable:{item_id}")
    await notify(user["id"], "ITEM_UNAVAILABLE", "Article indisponible", f"« {item['name']} » est indisponible : changez de boutique ou annulez l'article.",
                 f"/merchant/sourcing-orders/{so_id}")
    return {"status": await _recompute(so_id)}


@router.post("/sourcing-orders/{so_id}/items/{item_id}/transfer")
async def transfer_item(so_id: str, item_id: str, req: TransferReq, user: dict = Depends(require_sales_profile("DEPENDENT"))):
    so, item = await _own_item(so_id, item_id, user)
    if item["status"] not in ("TO_SOURCE", "UNAVAILABLE"):
        raise HTTPException(status_code=409, detail="Le changement de boutique n'est possible qu'avant la proposition d'un nouveau prix ou l'achat.")
    if not await db.sale_points.find_one({"id": req.sale_point_id, "active": {"$ne": False}}):
        raise HTTPException(status_code=404, detail="Point de vente introuvable")
    offer = None
    if req.offer_id:
        offer = await db.product_offers.find_one({"id": req.offer_id, "seller_id": user["id"], "sale_point_id": req.sale_point_id,
                                                  "active": True, "available": True})
        confirmed = offer and await db.product_matches.find_one({"offer_id": offer["id"], "product_id": item["product_id"], "status": "CONFIRMED"})
        if not confirmed:
            raise HTTPException(status_code=400, detail="Offre invalide ou non rapprochée de ce produit.")
    old = {"sale_point_id": item.get("sale_point_id"), "offer_id": item.get("offer_id")}
    res = await db.sourcing_items.update_one(
        {"id": item_id, "status": {"$in": ["TO_SOURCE", "UNAVAILABLE"]}},
        {"$set": {"status": "TO_SOURCE", "sale_point_id": req.sale_point_id, "offer_id": req.offer_id, "updated_at": now_iso()}})
    if not res.modified_count:
        raise HTTPException(status_code=409, detail="Article modifié entre-temps.")
    await _event(so_id, "SALE_POINT_CHANGED", user, {"from": old, "to": {"sale_point_id": req.sale_point_id, "offer_id": req.offer_id},
                                                      "reason": req.reason, "offer_price": offer and offer["unit_price"],
                                                      "offer_currency": offer and offer["currency"]}, item_id)
    await _recompute(so_id)
    await notify(so["customer_id"], "ORDER_MODIFIED", "Commande modifiée", f"Le point d'achat de « {item['name']} » a changé (commande {so['order_ref']}).",
                 f"/account/orders?order_id={so['order_id']}")
    return {"status": "TO_SOURCE", "sale_point_id": req.sale_point_id}


@router.post("/sourcing-orders/{so_id}/items/{item_id}/cancel")
async def seller_cancel_item(so_id: str, item_id: str, user: dict = Depends(require_sales_profile("DEPENDENT"))):
    """Only an unavailable item can be dropped by the seller; the client is refunded that item only."""
    so, item = await _own_item(so_id, item_id, user)
    if not await _claim_item(item, ["UNAVAILABLE"], "CANCELLED", {"cancelled_at": now_iso(), "cancelled_by": "SELLER"}):
        raise HTTPException(status_code=409, detail="Seul un article indisponible peut être annulé par le commercial.")
    await _refund_item(so, item, user, "unavailable")
    await notify(so["customer_id"], "ITEM_CANCELLED", "Article annulé", f"« {item['name']} » est indisponible, il a été remboursé.",
                 f"/account/orders?order_id={so['order_id']}")
    return {"status": await _recompute(so_id)}


async def restore_stock(item: dict):
    """Gives the catalogue stock of a cancelled line back, at most once per item (atomic claim)."""
    if not (await db.sourcing_items.update_one({"id": item["id"], "stock_restored": {"$ne": True}}, {"$set": {"stock_restored": True}})).modified_count:
        return
    order = await db.orders.find_one({"id": item["order_id"]})
    try:
        oi = order["items"][item["line_index"]]
    except (TypeError, KeyError, IndexError):
        return
    if oi.get("variant_id"):
        await db.products.update_one({"id": oi["product_id"], "variants.id": oi["variant_id"]},
                                     {"$inc": {"variants.$.stock": oi["qty"], "variants.$.sold": -oi["qty"], "stock": oi["qty"], "sold": -oi["qty"]}})
    else:
        await db.products.update_one({"id": oi["product_id"]}, {"$inc": {"stock": oi["qty"], "sold": -oi["qty"]}})


async def _refund_item(so: dict, item: dict, actor: dict, reason: str):
    await restore_stock(item)
    await ledger.post(key=f"item:{item['id']}:refund", user_id=so["customer_id"], kind="ITEM_REFUND",
                      amount=_amount(item), currency=item["currency"], order_id=so["order_id"], item_id=item["id"],
                      actor_id=actor["id"], description=f"Remboursement article {item['name']} (commande {so['order_ref']})",
                      detail={"reason": reason, "unit_price": item["unit_price"], "qty": item["qty"]})
    await _event(so["id"], "ITEM_CANCELLED", actor, {"reason": reason, "refund": _amount(item)}, item["id"])


@router.post("/sourcing-orders/{so_id}/start-delivery")
async def start_delivery(so_id: str, user: dict = Depends(require_sales_profile("DEPENDENT"))):
    await _own_workspace(so_id, user)
    # Atomic claim, mutually exclusive with the cancellation claim (which also tests this field).
    claimed = await db.sourcing_orders.update_one(
        {"id": so_id, "status": "SOURCED", "cancellation": {"$exists": False}, "delivery_status": {"$exists": False}},
        {"$set": {"delivery_status": "IN_DELIVERY", "status": "IN_DELIVERY", "delivery_started_at": now_iso(), "updated_at": now_iso()}})
    if not claimed.modified_count:
        raise HTTPException(status_code=409, detail="La livraison ne peut démarrer que lorsque tous les articles actifs sont achetés.")
    so = await db.sourcing_orders.find_one({"id": so_id})
    await db.orders.update_one({"id": so["order_id"]}, {"$set": {"status": "EXPEDIEE"}})
    await _event(so_id, "DELIVERY_STARTED", user, {})
    await notify(so["customer_id"], "DELIVERY_STARTED", "Livraison en cours", f"Votre commande {so['order_ref']} est en route.",
                 f"/account/orders?order_id={so['order_id']}")
    return {"status": "IN_DELIVERY"}


@router.post("/sourcing-orders/{so_id}/complete-delivery")
async def complete_delivery(so_id: str, user: dict = Depends(require_sales_profile("DEPENDENT"))):
    await _own_workspace(so_id, user)
    claimed = await db.sourcing_orders.update_one(
        {"id": so_id, "delivery_status": "IN_DELIVERY"},
        {"$set": {"delivery_status": "DELIVERED", "status": "DELIVERED", "delivered_at": now_iso(), "updated_at": now_iso()}})
    if not claimed.modified_count:
        raise HTTPException(status_code=409, detail="La commande n'est pas en cours de livraison.")
    so = await db.sourcing_orders.find_one({"id": so_id})
    await db.orders.update_one({"id": so["order_id"]}, {"$set": {"status": "LIVREE"}})
    await _event(so_id, "DELIVERED", user, {})
    await notify(so["customer_id"], "DELIVERED", "Commande livrée", f"Votre commande {so['order_ref']} a été livrée.",
                 f"/account/orders?order_id={so['order_id']}")
    return {"status": "DELIVERED"}


# ---------------------------------------------------------------- client
@router.get("/sourcing-orders-mine")
async def my_sourcing_orders(user: dict = Depends(get_current_user)):
    rows = await db.sourcing_orders.find({"customer_id": user["id"]}).sort("created_at", -1).to_list(200)
    return {"sourcing_orders": [await _present(r) for r in rows]}


@router.post("/price-changes/{change_id}/respond")
async def respond_price_change(change_id: str, req: RespondReq, user: dict = Depends(get_current_user)):
    change = await db.price_changes.find_one({"id": change_id})
    if not change or change["customer_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Demande introuvable")
    so = await db.sourcing_orders.find_one({"id": change["sourcing_order_id"]})
    item = await db.sourcing_items.find_one({"id": change["item_id"]})
    cur = change["currency"]
    if req.accept:
        async with ledger.user_lock(user["id"]):
            claimed = await db.price_changes.update_one({"id": change_id, "status": {"$in": list(CHANGE_OPEN)}},
                                                        {"$set": {"status": "PROCESSING", "updated_at": now_iso()}})
            if not claimed.modified_count:
                raise HTTPException(status_code=409, detail="Cette demande a déjà été traitée.")
            bal = await wallet_balances(user["id"], cur)
            if bal["total_available"] + 1e-9 < change["difference"]:
                await db.price_changes.update_one({"id": change_id}, {"$set": {"status": "AWAITING_FUNDS"}})
                await db.sourcing_items.update_one({"id": item["id"]}, {"$set": {"status": "AWAITING_FUNDS", "updated_at": now_iso()}})
                await _event(so["id"], "AWAITING_FUNDS", user, {"needed": change["difference"], "available": bal["total_available"]}, item["id"])
                await notify(user["id"], "FUNDS_REQUIRED", "Solde insuffisant",
                             f"Approvisionnez votre portefeuille de {round(change['difference'] - bal['total_available'], 2)} {cur} pour valider le nouveau prix.",
                             "/account/wallet")
                await _recompute(so["id"])
                return {"result": "AWAITING_FUNDS", "missing": round(change["difference"] - bal["total_available"], 2), "currency": cur}
            try:
                await ledger.post(key=f"pricechange:{change_id}:debit", user_id=user["id"], kind="EXTRA_DEBIT", amount=change["difference"],
                                  currency=cur, order_id=so["order_id"], item_id=item["id"], ref_id=change_id,
                                  description=f"Supplément de prix {item['name']} (commande {so['order_ref']})",
                                  detail={"old": change["old_unit_price"], "new": change["new_unit_price"], "qty": change["qty"]})
            except Exception:
                await db.price_changes.update_one({"id": change_id}, {"$set": {"status": "PENDING"}})
                raise
            await db.sourcing_items.update_one({"id": item["id"]}, {"$set": {"status": "TO_SOURCE", "unit_price": change["new_unit_price"], "updated_at": now_iso()}})
            await db.price_changes.update_one({"id": change_id}, {"$set": {"status": "ACCEPTED", "responded_at": now_iso()}})
        await _event(so["id"], "PRICE_ACCEPTED", user, {"extra_paid": change["difference"]}, item["id"])
        await notify(change["seller_id"], "PRICE_ACCEPTED", "Prix accepté", f"Le client a accepté le nouveau prix de « {item['name']} ».",
                     f"/merchant/sourcing-orders/{so['id']}")
        return {"result": "ACCEPTED", "status": await _recompute(so["id"]), "extra_paid": change["difference"]}
    claimed = await db.price_changes.update_one({"id": change_id, "status": {"$in": list(CHANGE_OPEN)}},
                                                {"$set": {"status": "REFUSED", "responded_at": now_iso()}})
    if not claimed.modified_count:
        raise HTTPException(status_code=409, detail="Cette demande a déjà été traitée.")
    await db.sourcing_items.update_one({"id": item["id"]}, {"$set": {"status": "CANCELLED", "cancelled_at": now_iso(),
                                                                       "cancelled_by": "CLIENT_PRICE_REFUSAL", "updated_at": now_iso()}})
    await _refund_item(so, item, user, "price_refused")
    await notify(change["seller_id"], "PRICE_REFUSED", "Prix refusé", f"Le client a refusé le nouveau prix de « {item['name']} » : l'article est annulé.",
                 f"/merchant/sourcing-orders/{so['id']}")
    return {"result": "REFUSED", "status": await _recompute(so["id"]), "refunded": _amount(item)}


@router.get("/ledger/mine")
async def my_ledger(user: dict = Depends(get_current_user)):
    rows = await db.ledger_entries.find({"user_id": user["id"]}).sort("created_at", -1).to_list(300)
    return {"entries": [serialize(r) for r in rows]}


@router.get("/admin/ledger")
async def admin_ledger(order_id: Optional[str] = None, user: dict = Depends(require_module("orders"))):
    rows = await db.ledger_entries.find({"order_id": order_id} if order_id else {}).sort("created_at", -1).to_list(500)
    return {"entries": [serialize(r) for r in rows]}


async def setup_sourcing_orders():
    await ledger.setup_ledger()
    await db.sourcing_orders.create_index("id", unique=True)
    await db.sourcing_orders.create_index("order_id", unique=True)
    await db.sourcing_items.create_index("id", unique=True)
    await db.sourcing_items.create_index("sourcing_order_id")
    await db.price_changes.create_index("id", unique=True)
    await db.sourcing_order_events.create_index([("order_id", 1), ("created_at", 1)])
