"""Sourcing search and plans (D5): rank shop combinations for an order, then save the one the seller picks."""
import asyncio
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import geo
import geo_rules
import pricing_admin
import pricing_rules
import sourcing_optimizer as opt
from business import audit_log
from db import db, new_id, now_iso, serialize
from security import get_current_user
from sourcing_points import require_sales_profile

router = APIRouter(prefix="/api")

SEARCH_TTL = timedelta(hours=1)
REFINE_TOP = 5
MEASURE_KEYS = ("weight_kg", "length_cm", "width_cm", "height_cm")


class ItemReq(BaseModel):
    product_id: str
    qty: float = Field(gt=0, le=100000)


class PointReq(BaseModel):
    lat: float
    lon: float


class SearchReq(BaseModel):
    items: List[ItemReq] = Field(min_length=1, max_length=60)
    delivery: PointReq
    start: Optional[PointReq] = None
    country: str
    max_stops: int = Field(default=3, ge=1, le=5)
    stop_penalty: float = Field(default=0, ge=0, le=1_000_000)
    time_cost_per_min: float = Field(default=0, ge=0, le=100_000)
    when: Optional[str] = None


class PlanReq(BaseModel):
    search_id: str
    rank: int
    supersedes: Optional[str] = None


async def _load_offers(user: dict, items: list, currency: str, warnings: list) -> list:
    """The seller's own live offers whose product match was confirmed, with prices in the tariff currency."""
    out = []
    for it in items:
        ids = [m["offer_id"] async for m in db.product_matches.find({"product_id": it["id"], "status": "CONFIRMED"})]
        if not ids:
            continue
        rows = await db.product_offers.find({"id": {"$in": ids}, "seller_id": user["id"], "active": True, "available": True}).to_list(200)
        for o in rows:
            price = o["unit_price"]
            if o["currency"] != currency:
                try:
                    price = (await pricing_admin.convert_amount(price, o["currency"], currency))["amount"]
                except ValueError as e:
                    warnings.append(f"Offre « {o['label']} » ignorée : {e}")
                    continue
            out.append({"id": o["id"], "item_id": it["id"], "sale_point_id": o["sale_point_id"], "unit_price": price,
                        "native_price": o["unit_price"], "native_currency": o["currency"], "qty_available": o.get("qty_available"),
                        "stock_is_approx": o.get("stock_is_approx", False), "label": o["label"], "available": True})
    return out


async def _refine(cfg: dict, sol: dict, products: dict, points: dict, start, end, when, zones) -> dict:
    """Replace estimates by real road legs, risk zones and the configured fees."""
    path = ([start] if start else []) + [points[s["sale_point_id"]] for s in sol["stops"]] + [end]
    routed = await geo.route(path)
    last = len(routed["segments"]) - 1
    segments = [{**s, "kind": "DELIVERY" if i == last else "SUPPLY"} for i, s in enumerate(routed["segments"])]
    measures, imported = [], 0.0
    for stop in sol["stops"]:
        for line in stop["items"]:
            p = products.get(line["item_id"]) or {}
            measures.append({"qty": line["qty"], **{k: p.get(k) for k in MEASURE_KEYS}})
            if p.get("origin_type") == "INTERNATIONAL":
                imported += line["line_total"]
    quote = pricing_rules.quote_delivery(cfg, segments, when, measures, zones, eligible_amount=sol["goods_total"], imported_amount=imported)
    return {**sol, "km_total": quote["km_total"], "duration_min": quote["duration_min"], "distance_estimated": routed["estimated"],
            "quote": quote, "total_cost": pricing_rules.money(sol["goods_total"] + quote["total_fees"])}


@router.post("/sourcing/search")
async def search(req: SearchReq, user: dict = Depends(require_sales_profile("DEPENDENT"))):
    geo._limited(user)
    ids = [i.product_id for i in req.items]
    if len(set(ids)) != len(ids):
        raise HTTPException(status_code=400, detail="Un produit ne peut apparaître qu'une fois dans la commande.")
    try:
        end = geo_rules.validate_coords(req.delivery.lat, req.delivery.lon)
        start = geo_rules.validate_coords(req.start.lat, req.start.lon) if req.start else None
        when = datetime.fromisoformat(req.when).astimezone(timezone.utc) if req.when else datetime.now(timezone.utc)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    try:
        cfg = await pricing_admin.get_active_config(req.country)
    except LookupError as e:
        raise HTTPException(status_code=409, detail=str(e))

    products = {p["id"]: p async for p in db.products.find({"id": {"$in": ids}})}
    if len(products) != len(ids):
        raise HTTPException(status_code=404, detail="Produit introuvable")
    items = [{"id": i.product_id, "qty": i.qty} for i in req.items]
    warnings: list = []
    offers = await _load_offers(user, items, cfg["currency"], warnings)
    sp_ids = list({o["sale_point_id"] for o in offers})
    sps = {s["id"]: s async for s in db.sale_points.find({"id": {"$in": sp_ids}, "active": {"$ne": False}})}
    offers = [o for o in offers if o["sale_point_id"] in sps]
    points = {i: (s["lat"], s["lon"]) for i, s in sps.items()}

    # Coarse rate for the search stage; the real fees (risk, time, load, operation) are applied when refining.
    load = pricing_rules.load_coefficient(cfg, [{"qty": i["qty"], **{k: products[i["id"]].get(k) for k in MEASURE_KEYS}} for i in items])
    cost_per_km = cfg["base_km_rate"] * load["coef"] * pricing_rules.time_coefficient(cfg, when)[0]
    result = await asyncio.to_thread(opt.optimize, items, offers, points, end, start, cost_per_km, req.max_stops, 8, 8,
                                     req.stop_penalty, req.time_cost_per_min)

    zones = await pricing_admin.active_zones(req.country)
    offer_by_id = {o["id"]: o for o in offers}
    refined = [await _refine(cfg, sol, products, points, start, end, when, zones) for sol in result["solutions"][:REFINE_TOP]]
    # The estimate can be far off, so the final order comes from the refined totals.
    refined.sort(key=lambda s: (s["total_cost"], len(s["stops"]), s["km_total"]))
    for n, s in enumerate(refined, 1):
        s["rank"] = n
        s["tags"] = []
        for stop in s["stops"]:
            sp = sps[stop["sale_point_id"]]
            stop["sale_point"] = {k: sp.get(k) for k in ("id", "name", "kind", "address", "district", "city", "country", "lat", "lon")}
            for line in stop["items"]:
                o = offer_by_id[line["offer_id"]]
                line.update({"label": o["label"], "product_name": products[line["item_id"]]["name"], "qty_available": o["qty_available"],
                             "stock_is_approx": o["stock_is_approx"], "native_price": o["native_price"], "native_currency": o["native_currency"]})
    if refined:
        for tag, key in (("BEST_OVERALL", lambda s: s["total_cost"]), ("CHEAPEST_GOODS", lambda s: s["goods_total"]),
                         ("SHORTEST_ROUTE", lambda s: s["km_total"]), ("FEWEST_STOPS", lambda s: (len(s["stops"]), s["total_cost"]))):
            min(refined, key=key)["tags"].append(tag)

    if result["missing_items"]:
        warnings.append("Aucune offre disponible pour : " + ", ".join(products[i]["name"] for i in result["missing_items"]))
    search_doc = {"id": new_id(), "user_id": user["id"], "country": req.country, "currency": cfg["currency"], "delivery": list(end),
                  "start": list(start) if start else None, "solutions": refined, "missing_items": result["missing_items"],
                  "config_snapshot": pricing_rules.snapshot_config(cfg), "created_at": now_iso(),
                  "expires_at": datetime.now(timezone.utc) + SEARCH_TTL}
    await db.sourcing_searches.insert_one(search_doc)
    return {"search_id": search_doc["id"], "currency": cfg["currency"], "solutions": refined, "missing_items": result["missing_items"],
            "partial": result["partial"], "warnings": warnings, "evaluated": result["evaluated"],
            "expires_at": search_doc["expires_at"].isoformat()}


@router.post("/sourcing/plans")
async def create_plan(req: PlanReq, user: dict = Depends(require_sales_profile("DEPENDENT"))):
    """Save one of the ranked solutions as the sourcing plan. Re-checks live offers so stale prices are never locked in."""
    search_doc = await db.sourcing_searches.find_one({"id": req.search_id, "user_id": user["id"]})
    if not search_doc:
        raise HTTPException(status_code=404, detail="Recherche introuvable ou expirée.")
    sol = next((s for s in search_doc["solutions"] if s["rank"] == req.rank), None)
    if not sol:
        raise HTTPException(status_code=404, detail="Combinaison introuvable.")
    existing = await db.sourcing_plans.find_one({"search_id": req.search_id, "rank": req.rank, "status": "ACTIVE"})
    if existing:
        return {"plan": serialize(existing), "created": False}
    for stop in sol["stops"]:
        for line in stop["items"]:
            live = await db.product_offers.find_one({"id": line["offer_id"], "seller_id": user["id"], "active": True, "available": True})
            if not live or live["unit_price"] != line["native_price"]:
                raise HTTPException(status_code=409, detail=f"Le prix ou la disponibilité de « {line['label']} » a changé : relancez la recherche.")
    if req.supersedes:
        # Atomic claim: only one request can replace a given active plan.
        claimed = await db.sourcing_plans.update_one({"id": req.supersedes, "seller_id": user["id"], "status": "ACTIVE"},
                                                    {"$set": {"status": "SUPERSEDED", "superseded_at": now_iso()}})
        if not claimed.modified_count:
            raise HTTPException(status_code=409, detail="Le plan à remplacer est introuvable ou déjà remplacé.")
    plan = {"id": new_id(), "seller_id": user["id"], "search_id": req.search_id, "rank": req.rank, "status": "ACTIVE",
            "order_id": None, "supersedes": req.supersedes, "solution": sol, "currency": search_doc["currency"],
            "config_snapshot": search_doc["config_snapshot"], "created_at": now_iso()}
    await db.sourcing_plans.insert_one(plan)
    await audit_log(user, "CREATE_SOURCING_PLAN", "sourcing_plan", plan["id"], req.supersedes, f"rang {req.rank}, total {sol['total_cost']}")
    return {"plan": serialize(plan), "created": True}


@router.get("/sourcing/plans")
async def list_plans(user: dict = Depends(require_sales_profile("DEPENDENT"))):
    rows = await db.sourcing_plans.find({"seller_id": user["id"]}).sort("created_at", -1).to_list(100)
    return {"plans": [serialize(r) for r in rows]}


@router.get("/sourcing/plans/{plan_id}")
async def get_plan(plan_id: str, user: dict = Depends(get_current_user)):
    plan = await db.sourcing_plans.find_one({"id": plan_id})
    if not plan or plan["seller_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Plan introuvable")
    return {"plan": serialize(plan)}


async def setup_sourcing_search():
    await db.sourcing_searches.create_index("expires_at", expireAfterSeconds=0)
    await db.sourcing_searches.create_index("id", unique=True)
    await db.sourcing_plans.create_index("id", unique=True)
    await db.sourcing_plans.create_index([("seller_id", 1), ("created_at", -1)])
