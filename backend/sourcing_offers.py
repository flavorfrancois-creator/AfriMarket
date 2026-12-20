"""Supplier offers (D3): which sale point sells which item, at what price, plus verified product matching."""
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import geo_rules
import product_matching
from business import audit_log
from config_data import currency_for_country
from db import db, new_id, now_iso, serialize
from security import get_current_user
from sourcing_points import _staff_can, reader, require_sales_profile

router = APIRouter(prefix="/api")

MATCH_STATUSES = ("CONFIRMED", "REJECTED")


class OfferReq(BaseModel):
    sale_point_id: str
    label: str = Field(min_length=2, max_length=200)
    brand: Optional[str] = Field(default="", max_length=80)
    category: Optional[str] = Field(default="", max_length=80)
    unit_price: float
    currency: Optional[str] = Field(default=None, max_length=3)
    available: bool = True
    qty_available: Optional[float] = None
    stock_is_approx: bool = False
    lead_time_days: Optional[int] = None
    conditions: Optional[str] = Field(default="", max_length=300)
    weight: Optional[float] = None
    weight_unit: Optional[str] = "kg"
    length: Optional[float] = None
    width: Optional[float] = None
    height: Optional[float] = None
    dim_unit: Optional[str] = "cm"


class OfferUpdateReq(BaseModel):
    label: Optional[str] = Field(default=None, min_length=2, max_length=200)
    brand: Optional[str] = Field(default=None, max_length=80)
    category: Optional[str] = Field(default=None, max_length=80)
    unit_price: Optional[float] = None
    available: Optional[bool] = None
    qty_available: Optional[float] = None
    stock_is_approx: Optional[bool] = None
    lead_time_days: Optional[int] = None
    conditions: Optional[str] = Field(default=None, max_length=300)
    active: Optional[bool] = None


class MatchReq(BaseModel):
    product_id: str
    status: str


def _bad(e: ValueError):
    return HTTPException(status_code=400, detail=str(e))


def _clean(data: dict) -> dict:
    price = data.get("unit_price")
    if price is None or price != price or price <= 0:
        raise ValueError("Le prix constaté doit être supérieur à 0.")
    qty = data.get("qty_available")
    if qty is not None and qty < 0:
        raise ValueError("La quantité ne peut pas être négative.")
    lead = data.get("lead_time_days")
    if lead is not None and lead < 0:
        raise ValueError("Le délai ne peut pas être négatif.")
    return {"unit_price": round(float(price), 4), "qty_available": qty, "lead_time_days": lead}


async def _own_or_staff(offer_id: str, user: dict) -> dict:
    offer = await db.product_offers.find_one({"id": offer_id})
    if not offer:
        raise HTTPException(status_code=404, detail="Offre introuvable")
    if offer["seller_id"] != user["id"] and not _staff_can(user):
        raise HTTPException(status_code=403, detail="Accès refusé")
    return offer


async def _record_price(offer: dict, price: float, actor: dict, source: str):
    """Append-only price history: observations are never edited."""
    await db.offer_price_history.insert_one({
        "id": new_id(), "offer_id": offer["id"], "sale_point_id": offer["sale_point_id"], "price": price,
        "currency": offer["currency"], "observed_by": actor["id"], "source": source, "observed_at": now_iso()})


def _public(offer: dict, sp: Optional[dict] = None) -> dict:
    out = serialize(offer)
    if sp:
        out["sale_point"] = {k: sp.get(k) for k in ("id", "name", "kind", "address", "district", "city", "country", "lat", "lon")}
    return out


async def _attach_sale_points(rows: list) -> list:
    ids = list({r["sale_point_id"] for r in rows})
    sps = {s["id"]: s async for s in db.sale_points.find({"id": {"$in": ids}})} if ids else {}
    return [_public(r, sps.get(r["sale_point_id"])) for r in rows]


@router.post("/offers")
async def create_offer(req: OfferReq, user: dict = Depends(require_sales_profile())):
    sp = await db.sale_points.find_one({"id": req.sale_point_id, "active": {"$ne": False}})
    if not sp:
        raise HTTPException(status_code=404, detail="Point de vente introuvable")
    data = req.model_dump()
    try:
        base = _clean(data)
        measures = geo_rules.normalize_measures(req.weight, req.weight_unit, req.length, req.width, req.height, req.dim_unit)
    except ValueError as e:
        raise _bad(e)
    currency = (req.currency or currency_for_country(sp["country"])["code"]).upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise HTTPException(status_code=400, detail="Devise invalide.")
    # One live offer per seller, sale point and label avoids duplicates; update the existing one instead.
    label_norm = geo_rules.norm_text(req.label)
    if await db.product_offers.find_one({"seller_id": user["id"], "sale_point_id": sp["id"], "label_norm": label_norm,
                                         "active": True}):
        raise HTTPException(status_code=409, detail="Vous avez déjà enregistré cet article pour ce point de vente.")
    offer = {
        "id": new_id(), "seller_id": user["id"], "sale_point_id": sp["id"], "label": req.label.strip(),
        "label_norm": label_norm, "brand": (req.brand or "").strip(), "category": (req.category or "").strip(),
        **base, **measures, "currency": currency, "available": req.available, "stock_is_approx": req.stock_is_approx,
        "conditions": (req.conditions or "").strip(), "active": True, "price_checked_at": now_iso(),
        "created_at": now_iso(), "updated_at": now_iso(),
    }
    await db.product_offers.insert_one(offer)
    await _record_price(offer, offer["unit_price"], user, "CREATE")
    await audit_log(user, "CREATE_OFFER", "offer", offer["id"], None, f"{offer['label']} @ {sp['name']}")
    return {"offer": _public(offer, sp)}


@router.get("/offers")
async def list_offers(mine: bool = False, sale_point_id: Optional[str] = None, product_id: Optional[str] = None,
                      q: Optional[str] = None, available: Optional[bool] = None, limit: int = 200,
                      user: dict = Depends(reader)):
    query: dict = {"active": True}
    if mine or not _staff_can(user):
        query["seller_id"] = user["id"]
    if sale_point_id:
        query["sale_point_id"] = sale_point_id
    if q:
        query["label_norm"] = {"$regex": re.escape(geo_rules.norm_text(q)).replace(r"\ ", ".*")}
    if available is not None:
        query["available"] = available
    if product_id:
        ids = [m["offer_id"] async for m in db.product_matches.find({"product_id": product_id, "status": "CONFIRMED"})]
        query["id"] = {"$in": ids}
    rows = await db.product_offers.find(query).sort("unit_price", 1).to_list(max(1, min(limit, 500)))
    return {"offers": await _attach_sale_points(rows)}


@router.put("/offers/{offer_id}")
async def update_offer(offer_id: str, req: OfferUpdateReq, user: dict = Depends(reader)):
    offer = await _own_or_staff(offer_id, user)
    changes = req.model_dump(exclude_none=True)
    merged = {**offer, **changes}
    try:
        base = _clean(merged)
    except ValueError as e:
        raise _bad(e)
    upd = {k: v for k, v in changes.items() if k not in ("unit_price", "qty_available", "lead_time_days")}
    upd.update({k: base[k] for k in ("qty_available", "lead_time_days") if k in changes})
    if "label" in upd:
        upd["label"] = upd["label"].strip()
        upd["label_norm"] = geo_rules.norm_text(upd["label"])
    price_changed = "unit_price" in changes and base["unit_price"] != offer["unit_price"]
    if "unit_price" in changes:
        upd["unit_price"] = base["unit_price"]
        upd["price_checked_at"] = now_iso()
    # A new label may point to another article: earlier confirmations no longer hold.
    label_changed = "label" in upd and upd["label_norm"] != offer["label_norm"]
    upd["updated_at"] = now_iso()
    await db.product_offers.update_one({"id": offer_id}, {"$set": upd})
    if "unit_price" in changes:
        await _record_price({**offer, **upd}, base["unit_price"], user, "UPDATE")
    if label_changed:
        await db.product_matches.update_many({"offer_id": offer_id, "status": "CONFIRMED"},
                                             {"$set": {"status": "STALE", "updated_at": now_iso()}})
    if price_changed or "available" in changes:
        await audit_log(user, "UPDATE_OFFER", "offer", offer_id,
                        {"unit_price": offer["unit_price"], "available": offer["available"]},
                        {"unit_price": upd.get("unit_price", offer["unit_price"]),
                         "available": upd.get("available", offer["available"])})
    sp = await db.sale_points.find_one({"id": offer["sale_point_id"]})
    return {"offer": _public({**offer, **upd}, sp)}


@router.get("/offers/{offer_id}/history")
async def offer_history(offer_id: str, user: dict = Depends(reader)):
    await _own_or_staff(offer_id, user)
    rows = await db.offer_price_history.find({"offer_id": offer_id}).sort("observed_at", -1).to_list(200)
    return {"history": [serialize(r) for r in rows]}


@router.get("/offers/{offer_id}/suggestions")
async def suggest_matches(offer_id: str, limit: int = 10, user: dict = Depends(reader)):
    """Catalogue products that may be the same item. Suggestions only: a person must confirm each one."""
    offer = await _own_or_staff(offer_id, user)
    tokens = [t for t in product_matching._name_tokens(offer["label"]) if len(t) > 2]
    cond = [{"name": {"$regex": re.escape(t), "$options": "i"}} for t in tokens]
    if offer.get("category"):
        cond.append({"category": offer["category"]})
    if not cond:
        return {"suggestions": []}
    candidates = await db.products.find({"$or": cond, "status": "ACTIVE", "moderation_status": {"$ne": "REJECTED"}}).to_list(300)
    decided = {m["product_id"]: m["status"] async for m in db.product_matches.find({"offer_id": offer_id})}
    out = []
    for p in candidates:
        if decided.get(p["id"]) == "REJECTED":
            continue
        res = product_matching.score_match(offer, p)
        out.append({"product": {"id": p["id"], "name": p["name"], "category": p.get("category"),
                                "shop_name": p.get("shop_name"), "image": p.get("image")},
                    "match_status": decided.get(p["id"]), **res})
    out.sort(key=lambda r: r["score"], reverse=True)
    return {"suggestions": out[:max(1, min(limit, 50))]}


@router.post("/offers/{offer_id}/matches")
async def decide_match(offer_id: str, req: MatchReq, user: dict = Depends(reader)):
    offer = await _own_or_staff(offer_id, user)
    status = req.status.upper()
    if status not in MATCH_STATUSES:
        raise HTTPException(status_code=400, detail="Statut de rapprochement invalide.")
    product = await db.products.find_one({"id": req.product_id})
    if not product:
        raise HTTPException(status_code=404, detail="Produit introuvable")
    res = product_matching.score_match(offer, product)
    # An incompatible pair needs a deliberate human override, which only staff can give.
    if status == "CONFIRMED" and res["conflicts"] and not _staff_can(user):
        raise HTTPException(status_code=409, detail="Rapprochement impossible : " + ", ".join(res["conflicts"]) + ".")
    await db.product_matches.update_one(
        {"offer_id": offer_id, "product_id": req.product_id},
        {"$set": {"status": status, "score": res["score"], "conflicts": res["conflicts"], "decided_by": user["id"],
                  "updated_at": now_iso()},
         "$setOnInsert": {"id": new_id(), "offer_id": offer_id, "product_id": req.product_id, "created_at": now_iso()}},
        upsert=True)
    await audit_log(user, f"MATCH_{status}", "offer", offer_id, None, req.product_id)
    return {"offer_id": offer_id, "product_id": req.product_id, "status": status, "score": res["score"]}


@router.get("/products/{product_id}/offers")
async def product_offers(product_id: str, user: dict = Depends(reader)):
    """All confirmed supply offers for a catalogue product, cheapest first (the buyer-side comparison input)."""
    ids = [m["offer_id"] async for m in db.product_matches.find({"product_id": product_id, "status": "CONFIRMED"})]
    rows = await db.product_offers.find({"id": {"$in": ids}, "active": True, "available": True}).sort("unit_price", 1).to_list(200)
    out = await _attach_sale_points(rows)
    if not _staff_can(user):
        # Sellers only see the prices they recorded themselves.
        out = [o for o in out if o["seller_id"] == user["id"]]
    return {"offers": out}


async def setup_offers():
    await db.product_offers.create_index("id", unique=True)
    await db.product_offers.create_index([("seller_id", 1), ("sale_point_id", 1), ("label_norm", 1)])
    await db.product_offers.create_index("sale_point_id")
    await db.product_matches.create_index([("offer_id", 1), ("product_id", 1)], unique=True)
    await db.product_matches.create_index("product_id")
    await db.offer_price_history.create_index([("offer_id", 1), ("observed_at", -1)])
