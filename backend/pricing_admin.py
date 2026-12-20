"""Pricing administration (D4): per-country tariffs, dated FX rates, risk zones and seller risk reports."""
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import geo
import geo_rules
import pricing_rules
from business import audit_log, notify
from db import db, new_id, now_iso, serialize
from rbac import require_module
from sourcing_points import reader, require_sales_profile

router = APIRouter(prefix="/api")


class PointReq(BaseModel):
    lat: float
    lon: float


class ZoneReq(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    kind: str = "ZONE"
    shape: str = "CIRCLE"
    points: List[List[float]]
    radius_m: Optional[float] = None
    level: str = "MEDIUM"
    coef: Optional[float] = None
    country: str = Field(min_length=2, max_length=120)
    city: Optional[str] = ""
    periods: List[dict] = []
    active: bool = True


class FxReq(BaseModel):
    base: str
    quote: str
    rate: float
    source: str = Field(min_length=2, max_length=120)
    as_of: Optional[str] = None


class ReportReq(BaseModel):
    description: str = Field(min_length=5, max_length=600)
    lat: float
    lon: float
    country: str = Field(min_length=2, max_length=120)
    city: Optional[str] = ""
    suggested_level: str = "MEDIUM"


class ReviewReq(BaseModel):
    action: str  # VALIDATE | MODIFY | REJECT
    note: Optional[str] = Field(default="", max_length=400)
    zone: Optional[ZoneReq] = None


class QuoteReq(BaseModel):
    country: str
    points: List[PointReq] = Field(min_length=2, max_length=geo.MAX_ROUTE_POINTS)
    items: List[dict] = []
    eligible_amount: float = 0
    imported_amount: float = 0
    when: Optional[str] = None


def _bad(e: Exception):
    return HTTPException(status_code=400, detail=str(e))


def _clean_zone(z: dict) -> dict:
    if z["kind"] not in pricing_rules.ZONE_KINDS or z["shape"] not in pricing_rules.ZONE_SHAPES:
        raise ValueError("Type ou forme de zone invalide.")
    if z["level"] not in pricing_rules.RISK_LEVELS:
        raise ValueError("Niveau de risque invalide.")
    pts = [list(geo_rules.validate_coords(p[0], p[1])) for p in z["points"] if len(p) == 2]
    if len(pts) != len(z["points"]) or not pts:
        raise ValueError("Coordonnées de zone invalides.")
    if z["shape"] == "POLYGON" and len(pts) < 3:
        raise ValueError("Un polygone nécessite au moins 3 points.")
    if z["shape"] == "POLYLINE" and len(pts) < 2:
        raise ValueError("Une route nécessite au moins 2 points.")
    radius = z.get("radius_m")
    if z["shape"] in ("CIRCLE", "POLYLINE"):
        if not radius or radius <= 0 or radius > 50_000:
            raise ValueError("Le rayon (en mètres) est obligatoire.")
    else:
        radius = None
    if z["shape"] == "CIRCLE":
        pts = pts[:1]
    if z.get("coef") is not None and not (0.01 <= z["coef"] <= 100):
        raise ValueError("Coefficient invalide.")
    periods = pricing_rules.validate_config({"country": "x", "currency": "XXX", "base_km_rate": 0, "time_periods": [
        {**p, "coef": 1} for p in z.get("periods") or []]})["time_periods"]
    return {"name": z["name"].strip(), "kind": z["kind"], "shape": z["shape"], "points": pts, "radius_m": radius,
            "level": z["level"], "coef": z.get("coef"), "country": z["country"].strip(), "city": (z.get("city") or "").strip(),
            "periods": [{"start": p["start"], "end": p["end"]} for p in periods], "active": bool(z.get("active", True))}


# ---------------- services ----------------
async def get_active_config(country: str) -> dict:
    cfg = await db.pricing_configs.find_one({"country": country, "active": True})
    if not cfg:
        raise LookupError(f"Aucune configuration tarifaire active pour {country}.")
    return cfg


async def active_zones(country: str) -> list:
    return await db.risk_zones.find({"country": country, "active": True}).to_list(2000)


async def latest_rate(base: str, quote: str, at: Optional[str] = None) -> Optional[dict]:
    """Most recent stored rate (direct or inverse) at or before `at`."""
    q: dict = {"$or": [{"base": base, "quote": quote}, {"base": quote, "quote": base}]}
    if at:
        q["as_of"] = {"$lte": at}
    rows = await db.fx_rates.find(q).sort("as_of", -1).to_list(1)
    return rows[0] if rows else None


async def convert_amount(amount: float, src: str, dst: str, at: Optional[str] = None) -> dict:
    src, dst = src.upper(), dst.upper()
    rate = None if src == dst else await latest_rate(src, dst, at)
    if src != dst and not rate and "USD" not in (src, dst):
        # no direct pair: triangulate through USD with two stored, dated rates (the older date is reported)
        a, b = await latest_rate(src, "USD", at), await latest_rate("USD", dst, at)
        if a and b:
            ra = a["rate"] if a["base"] == src else 1 / a["rate"]
            rb = b["rate"] if b["base"] == "USD" else 1 / b["rate"]
            rate = {"base": src, "quote": dst, "rate": ra * rb, "source": f"{a.get('source')}+{b.get('source')}",
                    "as_of": min(a["as_of"], b["as_of"])}
    return pricing_rules.convert(amount, src, dst, rate)


async def compute_quote(country: str, points: list, items: list, eligible_amount: float, imported_amount: float,
                        when: Optional[datetime] = None) -> dict:
    cfg = await get_active_config(country)
    routed = await geo.route([tuple(p) for p in points])
    last = len(routed["segments"]) - 1
    segments = [{**s, "kind": "DELIVERY" if i == last else "SUPPLY"} for i, s in enumerate(routed["segments"])]
    quote = pricing_rules.quote_delivery(cfg, segments, when or datetime.now(timezone.utc), items,
                                         await active_zones(country), eligible_amount, imported_amount)
    quote["estimated_distance"] = routed["estimated"]
    quote["config_version"] = cfg.get("version")
    quote["snapshot"] = pricing_rules.snapshot_config(cfg)
    return quote


# ---------------- tariffs ----------------
@router.get("/admin/pricing/configs")
async def list_configs(country: Optional[str] = None, user: dict = Depends(require_module("finance"))):
    q = {"country": country} if country else {}
    rows = await db.pricing_configs.find(q).sort([("country", 1), ("version", -1)]).to_list(500)
    return {"configs": [serialize(r) for r in rows]}


@router.put("/admin/pricing/configs/{country}")
async def save_config(country: str, body: dict, user: dict = Depends(require_module("finance"))):
    """Each save creates a new version; older versions stay untouched for audit and snapshots."""
    try:
        cfg = pricing_rules.validate_config({**body, "country": country})
    except (ValueError, TypeError) as e:
        raise _bad(e)
    prev = await db.pricing_configs.find({"country": country}).sort("version", -1).to_list(1)
    cfg.update({"id": new_id(), "version": (prev[0]["version"] + 1) if prev else 1, "active": True,
                "created_by": user["id"], "created_at": now_iso()})
    await db.pricing_configs.insert_one(cfg)
    await db.pricing_configs.update_many({"country": country, "id": {"$ne": cfg["id"]}}, {"$set": {"active": False}})
    await audit_log(user, "SAVE_PRICING_CONFIG", "pricing_config", cfg["id"], prev[0]["id"] if prev else None, f"{country} v{cfg['version']}")
    return {"config": serialize(cfg)}


# ---------------- FX ----------------
@router.post("/admin/fx-rates")
async def add_rate(req: FxReq, user: dict = Depends(require_module("finance"))):
    base, quote = req.base.strip().upper(), req.quote.strip().upper()
    if not (len(base) == 3 and len(quote) == 3 and base.isalpha() and quote.isalpha()) or base == quote:
        raise HTTPException(status_code=400, detail="Devises invalides.")
    if not (req.rate > 0 and req.rate < 1e9):
        raise HTTPException(status_code=400, detail="Taux invalide.")
    try:
        as_of = datetime.fromisoformat(req.as_of).astimezone(timezone.utc).isoformat() if req.as_of else now_iso()
    except ValueError:
        raise HTTPException(status_code=400, detail="Date invalide.")
    doc = {"id": new_id(), "base": base, "quote": quote, "rate": req.rate, "source": req.source.strip(), "as_of": as_of,
           "created_by": user["id"], "created_at": now_iso()}
    await db.fx_rates.insert_one(doc)  # rates are append-only: a correction is a new, later rate
    await audit_log(user, "ADD_FX_RATE", "fx_rate", doc["id"], None, f"{base}/{quote}={req.rate}")
    return {"rate": serialize(doc)}


@router.get("/admin/fx-rates")
async def list_rates(base: Optional[str] = None, quote: Optional[str] = None, user: dict = Depends(require_module("finance"))):
    q = {k: v.upper() for k, v in (("base", base), ("quote", quote)) if v}
    rows = await db.fx_rates.find(q).sort("as_of", -1).to_list(300)
    return {"rates": [serialize(r) for r in rows]}


# ---------------- risk zones ----------------
@router.post("/admin/risk-zones")
async def create_zone(req: ZoneReq, user: dict = Depends(require_module("settings"))):
    try:
        doc = _clean_zone(req.model_dump())
    except ValueError as e:
        raise _bad(e)
    doc.update({"id": new_id(), "source": "ADMIN", "created_by": user["id"], "created_at": now_iso(), "updated_at": now_iso()})
    await db.risk_zones.insert_one(doc)
    await audit_log(user, "CREATE_RISK_ZONE", "risk_zone", doc["id"], None, doc["name"])
    return {"zone": serialize(doc)}


@router.get("/admin/risk-zones")
async def list_zones(country: Optional[str] = None, user: dict = Depends(require_module("settings"))):
    rows = await db.risk_zones.find({"country": country} if country else {}).sort("name", 1).to_list(1000)
    return {"zones": [serialize(r) for r in rows]}


@router.put("/admin/risk-zones/{zone_id}")
async def update_zone(zone_id: str, req: ZoneReq, user: dict = Depends(require_module("settings"))):
    old = await db.risk_zones.find_one({"id": zone_id})
    if not old:
        raise HTTPException(status_code=404, detail="Zone introuvable")
    try:
        doc = _clean_zone(req.model_dump())
    except ValueError as e:
        raise _bad(e)
    doc["updated_at"] = now_iso()
    await db.risk_zones.update_one({"id": zone_id}, {"$set": doc})
    await audit_log(user, "UPDATE_RISK_ZONE", "risk_zone", zone_id, {"level": old["level"], "coef": old.get("coef"), "active": old["active"]},
                    {"level": doc["level"], "coef": doc["coef"], "active": doc["active"]})
    return {"zone": serialize({**old, **doc})}


# ---------------- seller reports ----------------
@router.post("/risk-reports")
async def report_zone(req: ReportReq, user: dict = Depends(require_sales_profile())):
    try:
        lat, lon = geo_rules.validate_coords(req.lat, req.lon)
    except ValueError as e:
        raise _bad(e)
    if req.suggested_level not in pricing_rules.RISK_LEVELS:
        raise HTTPException(status_code=400, detail="Niveau de risque invalide.")
    doc = {"id": new_id(), "reporter_id": user["id"], "description": req.description.strip(), "lat": lat, "lon": lon,
           "country": req.country.strip(), "city": (req.city or "").strip(), "suggested_level": req.suggested_level,
           "status": "PENDING", "created_at": now_iso()}
    await db.risk_reports.insert_one(doc)
    # A report never touches tariffs: it only alerts the administrators.
    async for a in db.users.find({"role": {"$in": ["ADMIN", "SUPER_ADMIN"]}, "status": {"$in": ["ACTIVE", None]}}, {"_id": 1}):
        await notify(str(a["_id"]), "RISK_REPORT", "Signalement de zone dangereuse",
                     f"{doc['city'] or doc['country']} : {doc['description'][:120]}", "/admin/risk-zones")
    return {"report": serialize(doc)}


@router.get("/admin/risk-reports")
async def list_reports(status: Optional[str] = None, user: dict = Depends(require_module("settings"))):
    rows = await db.risk_reports.find({"status": status} if status else {}).sort("created_at", -1).to_list(300)
    return {"reports": [serialize(r) for r in rows]}


@router.post("/admin/risk-reports/{report_id}/review")
async def review_report(report_id: str, req: ReviewReq, user: dict = Depends(require_module("settings"))):
    action = req.action.upper()
    if action not in ("VALIDATE", "MODIFY", "REJECT"):
        raise HTTPException(status_code=400, detail="Action invalide.")
    zone_doc = None
    if action != "REJECT":
        if not req.zone:
            raise HTTPException(status_code=400, detail="La zone à créer doit être précisée.")
        try:
            zone_doc = _clean_zone(req.zone.model_dump())
        except ValueError as e:
            raise _bad(e)
    # Atomic claim: only one reviewer can process a pending report, so a zone is never created twice.
    claim = await db.risk_reports.update_one({"id": report_id, "status": "PENDING"}, {"$set": {"status": "REVIEWING"}})
    if not claim.modified_count:
        raise HTTPException(status_code=409, detail="Signalement introuvable ou déjà traité.")
    final = {"VALIDATE": "VALIDATED", "MODIFY": "MODIFIED", "REJECT": "REJECTED"}[action]
    zone_id = None
    if zone_doc:
        zone_doc.update({"id": new_id(), "source": "REPORT", "report_id": report_id, "created_by": user["id"],
                         "created_at": now_iso(), "updated_at": now_iso()})
        await db.risk_zones.insert_one(zone_doc)
        zone_id = zone_doc["id"]
    await db.risk_reports.update_one({"id": report_id}, {"$set": {"status": final, "reviewed_by": user["id"], "review_note": req.note or "",
                                                                  "zone_id": zone_id, "reviewed_at": now_iso()}})
    report = await db.risk_reports.find_one({"id": report_id})
    await audit_log(user, f"RISK_REPORT_{final}", "risk_report", report_id, None, zone_id)
    await notify(report["reporter_id"], "RISK_REPORT", "Votre signalement a été examiné",
                 {"VALIDATED": "Zone validée.", "MODIFIED": "Zone validée avec modifications.", "REJECTED": "Signalement rejeté."}[final],
                 "/merchant/sourcing")
    return {"report": serialize(report)}


# ---------------- quote preview ----------------
@router.post("/pricing/quote")
async def pricing_quote(req: QuoteReq, user: dict = Depends(reader)):
    geo._limited(user)
    try:
        when = datetime.fromisoformat(req.when).astimezone(timezone.utc) if req.when else None
        pts = [geo_rules.validate_coords(p.lat, p.lon) for p in req.points]
        return await compute_quote(req.country, pts, req.items, req.eligible_amount, req.imported_amount, when)
    except LookupError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise _bad(e)


async def setup_pricing():
    await db.pricing_configs.create_index([("country", 1), ("version", -1)], unique=True)
    await db.fx_rates.create_index([("base", 1), ("quote", 1), ("as_of", -1)])
    await db.risk_zones.create_index([("country", 1), ("active", 1)])
    await db.risk_reports.create_index([("status", 1), ("created_at", -1)])
