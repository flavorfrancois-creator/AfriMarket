"""Sourcing foundations (D1): seller sales profiles and geolocated sale points (shops, markets, depots...)."""
from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import geo_rules
from business import audit_log
from db import db, new_id, now_iso, serialize
from rbac import effective_permissions, is_staff, require_module
from security import get_current_user, require_roles

router = APIRouter(prefix="/api")


class SalesProfileReq(BaseModel):
    sales_profile: str


class SalePointReq(BaseModel):
    kind: str = "SHOP"
    name: str = Field(min_length=2, max_length=160)
    address: Optional[str] = Field(default="", max_length=300)
    district: Optional[str] = Field(default="", max_length=120)
    city: str = Field(min_length=1, max_length=120)
    country: str = Field(min_length=2, max_length=120)
    lat: float
    lon: float
    phone: Optional[str] = Field(default="", max_length=40)
    owner_shop_id: Optional[str] = None


class SalePointUpdateReq(BaseModel):
    kind: Optional[str] = None
    name: Optional[str] = Field(default=None, min_length=2, max_length=160)
    address: Optional[str] = Field(default=None, max_length=300)
    district: Optional[str] = Field(default=None, max_length=120)
    city: Optional[str] = Field(default=None, min_length=1, max_length=120)
    country: Optional[str] = Field(default=None, min_length=2, max_length=120)
    lat: Optional[float] = None
    lon: Optional[float] = None
    phone: Optional[str] = Field(default=None, max_length=40)
    active: Optional[bool] = None


async def effective_sales_profile(user: dict) -> Optional[str]:
    """Explicit profile, else INDEPENDENT for legacy merchants who already own a shop."""
    if user.get("sales_profile") in geo_rules.SALES_PROFILES:
        return user["sales_profile"]
    if await db.shops.find_one({"owner_id": user["id"]}, {"id": 1}):
        return "INDEPENDENT"
    return None


def require_sales_profile(*profiles):
    """MERCHANT account whose effective sales profile is one of `profiles` (any when empty)."""
    async def dep(user: dict = Depends(require_roles("MERCHANT"))):
        current = await effective_sales_profile(user)
        if not current or (profiles and current not in profiles):
            raise HTTPException(status_code=403, detail="Profil commercial requis pour cette action.")
        user["effective_sales_profile"] = current
        return user
    return dep


def _staff_can(user: dict) -> bool:
    return is_staff(user) and (user.get("role") == "SUPER_ADMIN" or "shops" in effective_permissions(user))


async def reader(user: dict = Depends(get_current_user)) -> dict:
    if user.get("role") == "MERCHANT" or _staff_can(user):
        return user
    raise HTTPException(status_code=403, detail="Accès refusé")


def _bad(e: ValueError):
    return HTTPException(status_code=400, detail=str(e))


def _build_doc(data: dict) -> dict:
    kind = str(data.get("kind") or "SHOP").upper()
    if kind not in geo_rules.SALE_POINT_KINDS:
        raise ValueError("Type de point de vente invalide.")
    lat, lon = geo_rules.validate_coords(data.get("lat"), data.get("lon"))
    name, city, country = (data.get("name") or "").strip(), (data.get("city") or "").strip(), (data.get("country") or "").strip()
    if not name or not city or not country:
        raise ValueError("Nom, ville et pays sont obligatoires.")
    return {
        "kind": kind, "name": name, "address": (data.get("address") or "").strip(),
        "district": (data.get("district") or "").strip(), "city": city, "country": country,
        "phone": (data.get("phone") or "").strip(), "lat": lat, "lon": lon,
        "name_norm": geo_rules.norm_text(name), "city_norm": geo_rules.norm_text(city),
        "country_norm": geo_rules.norm_text(country),
    }


async def _find_duplicate(doc: dict, exclude_id: Optional[str] = None) -> Optional[dict]:
    cursor = db.sale_points.find({"country_norm": doc["country_norm"], "city_norm": doc["city_norm"],
                                  "name_norm": doc["name_norm"]})
    async for sp in cursor:
        if sp["id"] != exclude_id and geo_rules.is_duplicate_sale_point(doc, sp):
            return sp
    return None


async def resolve_sale_point(data: dict, creator_id: str, owner_shop_id: Optional[str] = None) -> tuple:
    """Return (sale_point, created). Reuses an existing sale point instead of creating a duplicate."""
    doc = _build_doc(data)
    existing = await _find_duplicate(doc)
    if existing:
        if owner_shop_id and not existing.get("owner_shop_id"):
            await db.sale_points.update_one({"id": existing["id"]}, {"$set": {"owner_shop_id": owner_shop_id}})
            existing["owner_shop_id"] = owner_shop_id
        return existing, False
    doc.update({"id": new_id(), "created_by": creator_id, "owner_shop_id": owner_shop_id, "active": True,
                "created_at": now_iso(), "updated_at": now_iso()})
    await db.sale_points.insert_one(doc)
    return doc, True


async def sync_shop_sale_point(shop: dict, actor: dict) -> Optional[dict]:
    """Keep a SHOP sale point in step with a shop that has GPS coordinates."""
    if shop.get("lat") is None or shop.get("lon") is None:
        return None
    data = {"kind": "SHOP", "name": shop["name"], "address": shop.get("street", ""),
            "district": shop.get("district", ""), "city": shop["city"], "country": shop["country"],
            "lat": shop["lat"], "lon": shop["lon"], "phone": shop.get("phone", "")}
    sp, _ = await resolve_sale_point(data, actor["id"], shop["id"])
    if shop.get("sale_point_id") != sp["id"]:
        await db.shops.update_one({"id": shop["id"]}, {"$set": {"sale_point_id": sp["id"]}})
    return sp


# ---------------- Sales profile ----------------
@router.get("/seller/profile")
async def get_seller_profile(user: dict = Depends(require_roles("MERCHANT"))):
    profile = await effective_sales_profile(user)
    return {
        "sales_profile": profile,
        "explicit": user.get("sales_profile") in geo_rules.SALES_PROFILES,
        "shop_count": await db.shops.count_documents({"owner_id": user["id"]}),
        "sale_point_count": await db.sale_points.count_documents({"created_by": user["id"]}),
    }


@router.put("/seller/profile")
async def set_seller_profile(req: SalesProfileReq, user: dict = Depends(require_roles("MERCHANT"))):
    profile = req.sales_profile.upper()
    if profile not in geo_rules.SALES_PROFILES:
        raise HTTPException(status_code=400, detail="Profil commercial invalide (INDEPENDENT ou DEPENDENT).")
    old = await effective_sales_profile(user)
    await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"sales_profile": profile}})
    if old != profile:
        await audit_log(user, "SET_SALES_PROFILE", "user", user["id"], old, profile)
    return {"sales_profile": profile}


@router.get("/admin/sellers")
async def admin_sellers(profile: Optional[str] = None, user: dict = Depends(require_module("shops"))):
    if profile and profile.upper() not in geo_rules.SALES_PROFILES:
        raise HTTPException(status_code=400, detail="Profil commercial invalide.")
    shop_counts = {}
    async for s in db.shops.find({}, {"owner_id": 1}):
        shop_counts[s["owner_id"]] = shop_counts.get(s["owner_id"], 0) + 1
    sp_counts = {}
    async for p in db.sale_points.find({}, {"created_by": 1}):
        sp_counts[p["created_by"]] = sp_counts.get(p["created_by"], 0) + 1
    out = []
    async for u in db.users.find({"profiles": "MERCHANT"}).limit(1000):
        uid = str(u["_id"])
        eff = u.get("sales_profile") if u.get("sales_profile") in geo_rules.SALES_PROFILES else (
            "INDEPENDENT" if shop_counts.get(uid) else None)
        if profile and eff != profile.upper():
            continue
        out.append({"id": uid, "name": u.get("name"), "email": u.get("email"), "country": u.get("country", ""),
                    "sales_profile": eff, "shop_count": shop_counts.get(uid, 0),
                    "sale_point_count": sp_counts.get(uid, 0)})
    return {"sellers": out}


# ---------------- Sale points ----------------
@router.post("/sale-points")
async def create_sale_point(req: SalePointReq, user: dict = Depends(require_sales_profile())):
    owner_shop = None
    if req.owner_shop_id:
        shop = await db.shops.find_one({"id": req.owner_shop_id, "owner_id": user["id"]})
        if not shop:
            raise HTTPException(status_code=403, detail="Cette boutique ne vous appartient pas.")
        owner_shop = shop["id"]
    try:
        sp, created = await resolve_sale_point(req.model_dump(), user["id"], owner_shop)
    except ValueError as e:
        raise _bad(e)
    if created:
        await audit_log(user, "CREATE_SALE_POINT", "sale_point", sp["id"], None, sp["name"])
    return {"sale_point": serialize(sp), "created": created}


@router.get("/sale-points")
async def list_sale_points(q: Optional[str] = None, country: Optional[str] = None, city: Optional[str] = None,
                           kind: Optional[str] = None, mine: bool = False, limit: int = 200,
                           user: dict = Depends(reader)):
    query: dict = {"active": {"$ne": False}}
    if q:
        query["name_norm"] = {"$regex": geo_rules.norm_text(q).replace(" ", ".*")}
    if country:
        query["country_norm"] = geo_rules.norm_text(country)
    if city:
        query["city_norm"] = geo_rules.norm_text(city)
    if kind:
        query["kind"] = kind.upper()
    if mine:
        query["created_by"] = user["id"]
    rows = await db.sale_points.find(query).sort("name_norm", 1).to_list(max(1, min(limit, 500)))
    return {"sale_points": [serialize(r) for r in rows]}


@router.get("/sale-points/{sp_id}")
async def get_sale_point(sp_id: str, user: dict = Depends(reader)):
    sp = await db.sale_points.find_one({"id": sp_id})
    if not sp:
        raise HTTPException(status_code=404, detail="Point de vente introuvable")
    return {"sale_point": serialize(sp)}


@router.put("/sale-points/{sp_id}")
async def update_sale_point(sp_id: str, req: SalePointUpdateReq, user: dict = Depends(reader)):
    sp = await db.sale_points.find_one({"id": sp_id})
    if not sp:
        raise HTTPException(status_code=404, detail="Point de vente introuvable")
    staff = _staff_can(user)
    owner = False
    if sp.get("owner_shop_id"):
        owner = bool(await db.shops.find_one({"id": sp["owner_shop_id"], "owner_id": user["id"]}, {"id": 1}))
    if not (staff or owner or sp.get("created_by") == user["id"]):
        raise HTTPException(status_code=403, detail="Accès refusé")
    changes = req.model_dump(exclude_none=True)
    if "active" in changes and not staff:
        raise HTTPException(status_code=403, detail="Seul un administrateur peut activer ou désactiver un point de vente.")
    try:
        doc = _build_doc({**sp, **changes})
    except ValueError as e:
        raise _bad(e)
    if await _find_duplicate(doc, exclude_id=sp_id):
        raise HTTPException(status_code=409, detail="Un point de vente identique existe déjà à cet endroit.")
    upd = {**doc, "updated_at": now_iso()}
    if "active" in changes:
        upd["active"] = changes["active"]
    await db.sale_points.update_one({"id": sp_id}, {"$set": upd})
    await audit_log(user, "UPDATE_SALE_POINT", "sale_point", sp_id,
                    {"lat": sp["lat"], "lon": sp["lon"], "name": sp["name"]},
                    {"lat": upd["lat"], "lon": upd["lon"], "name": upd["name"]})
    return {"sale_point": serialize({**sp, **upd})}


async def setup_sourcing():
    await db.sale_points.create_index([("country_norm", 1), ("city_norm", 1), ("name_norm", 1)])
    await db.sale_points.create_index("id", unique=True)
    await db.sale_points.create_index("created_by")
