"""Modes de livraison des produits locaux : 7 véhicules (hiérarchie de compatibilité), Fast et UltraFast.

- Les véhicules (MOTO … CAMION_BENNE) sont choisis par le vendeur par produit ; leur tarif est fixé par l'administrateur
  pour chaque pays (collection `delivery_tariffs`). Le client ne voit jamais leur nom : « Un à trois jours ouvrés ».
- Fast Delivery (24 h) : tarif administrateur par pays. UltraFast Delivery (immédiat) : tarif défini par le vendeur
  sur chaque produit (collection `product_delivery_config`).
- Un produit sans configuration (ancien produit) ou international conserve le calcul historique (`shipping_fee`,
  tarification internationale) : aucune donnée existante n'est modifiée.
"""
import hashlib
import math
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import fx
from business import audit_log
from config_data import COUNTRIES, currency_for_country
from db import db, new_id, now_iso
from rbac import require_module
from security import get_current_user, require_roles

router = APIRouter(prefix="/api", tags=["delivery"])

CLASSIC = ["MOTO", "TAXI", "FOURGONNETTE", "CAMIONNETTE", "PICKUP", "CAMION", "CAMION_BENNE"]
CLASSIC_LABELS = {"MOTO": "Moto", "TAXI": "Taxi", "FOURGONNETTE": "Fourgonnette", "CAMIONNETTE": "Camionnette",
                  "PICKUP": "Pickup", "CAMION": "Camion", "CAMION_BENNE": "Camion-benne"}
FAST = "FAST_DELIVERY"
ULTRA = "ULTRAFAST_DELIVERY"
CLIENT_CLASSIC_LABEL = "Un à trois jours ouvrés"
HELP = {FAST: "Votre article sera livré sous 24 heures.", ULTRA: "Votre article sera livré immédiatement."}
DEFAULT_DELAY = {"CLASSIC": "1 à 3 jours ouvrés", FAST: "24 heures", ULTRA: "Immédiat"}
MAX_AMOUNT = 1_000_000_000


# ---------------- hiérarchie ----------------
def can_carry(vehicle: str, needed: str) -> bool:
    """Un véhicule peut transporter un produit conçu pour `needed` s'il est ce véhicule ou le suivant immédiat."""
    if vehicle not in CLASSIC or needed not in CLASSIC:
        return False
    return CLASSIC.index(vehicle) - CLASSIC.index(needed) in (0, 1)


def validate_modes(modes) -> List[str]:
    """Modes classiques cohérents : valeurs connues, sans doublon, au plus deux niveaux consécutifs.
    Un produit adapté au niveau N peut aussi passer au niveau N+1 seulement ; jamais d'ajout automatique."""
    if modes is None:
        return []
    if not isinstance(modes, (list, tuple)):
        raise HTTPException(status_code=400, detail="Modes de livraison invalides")
    cleaned = []
    for m in modes:
        key = str(m or "").strip().upper()
        if key not in CLASSIC:
            raise HTTPException(status_code=400, detail=f"Mode de livraison inconnu : {m}")
        if key in cleaned:
            raise HTTPException(status_code=400, detail=f"Mode de livraison en double : {CLASSIC_LABELS[key]}")
        cleaned.append(key)
    cleaned.sort(key=CLASSIC.index)
    if len(cleaned) > 2:
        raise HTTPException(status_code=400, detail="Sélection incohérente : un produit est adapté à un véhicule et, au plus, au véhicule immédiatement supérieur.")
    if len(cleaned) == 2 and not can_carry(cleaned[1], cleaned[0]):
        raise HTTPException(status_code=400, detail=f"Sélection incohérente : {CLASSIC_LABELS[cleaned[0]]} n'est compatible qu'avec {CLASSIC_LABELS[CLASSIC[CLASSIC.index(cleaned[0]) + 1]]}.")
    return cleaned


def _amount(value, label: str) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{label} invalide")
    if not math.isfinite(v) or v < 0 or v > MAX_AMOUNT:
        raise HTTPException(status_code=400, detail=f"{label} invalide (montant positif ou nul requis)")
    return round(v, 2)


def is_local_capable(product: dict) -> bool:
    return product.get("origin_type") != "INTERNATIONAL"


# ---------------- configuration produit ----------------
async def get_config(product_id: str) -> Optional[dict]:
    return await db.product_delivery_config.find_one({"product_id": product_id}, {"_id": 0})


def prepare(origin_type: str, modes, ultrafast_fee, existing: Optional[dict]) -> Optional[dict]:
    """Valide les champs de livraison reçus avec le produit. None = rien à enregistrer.
    Le tarif UltraFast est facultatif : sans tarif, l'option n'est pas proposée.
    Quand la liste de modes est envoyée (formulaire complet), le tarif reçu remplace l'ancien (vide = retiré)."""
    if modes is None and ultrafast_fee is None:
        return None
    full = modes is not None
    final_modes = validate_modes(modes if full else (existing or {}).get("modes", []))
    fee = ultrafast_fee if (full or ultrafast_fee is not None) else (existing or {}).get("ultrafast_fee")
    fee = None if fee is None or fee == "" else _amount(fee, "Tarif UltraFast Delivery")
    if not final_modes and fee is None and not existing:
        return None
    return {"modes": final_modes, "ultrafast_fee": fee}


async def save_config(product: dict, shop: dict, user: dict, cfg: dict, ip: str = None):
    old = await get_config(product["id"])
    doc = {"product_id": product["id"], "shop_id": shop["id"], "seller_id": shop["owner_id"],
           "delivery_type": "LOCAL_MODES", "modes": cfg["modes"], "ultrafast_fee": cfg["ultrafast_fee"],
           "ultrafast_currency": shop.get("currency", ""), "updated_at": now_iso(), "updated_by": user["id"]}
    await db.product_delivery_config.update_one(
        {"product_id": product["id"]},
        {"$set": doc, "$setOnInsert": {"id": new_id(), "created_at": now_iso()}}, upsert=True)
    await audit_log(user, "SET_PRODUCT_DELIVERY", "product", product["id"],
                    {"modes": old["modes"], "ultrafast_fee": old["ultrafast_fee"]} if old else None,
                    {"modes": cfg["modes"], "ultrafast_fee": cfg["ultrafast_fee"]}, ip)


# ---------------- tarifs par pays ----------------
async def country_tariffs(country: str) -> dict:
    rows = await db.delivery_tariffs.find({"country": country}, {"_id": 0}).to_list(20)
    return {r["mode_id"]: r for r in rows}


def option_id(product_id: str, key: str) -> str:
    return hashlib.sha1(f"{product_id}:{key}".encode()).hexdigest()[:10]


async def build_options(product: dict, shop: dict, dest: str, cfg: Optional[dict] = None,
                        tariffs: Optional[dict] = None) -> dict:
    """Options de livraison d'une ligne, en devise de la boutique. Les clés techniques restent côté serveur."""
    dest = dest or shop.get("country", "")
    if dest != shop.get("country") or not is_local_capable(product):
        return {"applicable": False, "options": []}
    cfg = cfg if cfg is not None else await get_config(product["id"])
    pid = product["id"]
    if cfg:
        cfg_has_option = bool(cfg.get("ultrafast_fee") is not None or cfg.get("modes"))
    if not cfg or not cfg_has_option:
        fee = max(0.0, float(product.get("shipping_fee") or 0))
        return {"applicable": True, "legacy": True, "options": [
            {"id": option_id(pid, "LEGACY"), "key": "LEGACY", "kind": "CLASSIC", "label": CLIENT_CLASSIC_LABEL,
             "fee": fee, "per_unit": True, "delay": DEFAULT_DELAY["CLASSIC"], "tariff_fee": fee,
             "tariff_currency": shop.get("currency", "")}]}
    tariffs = tariffs if tariffs is not None else await country_tariffs(shop["country"])
    options = []

    async def tariff_fee(row):
        return round(float(row["fee"]) * await fx.rate(row.get("currency") or shop["currency"], shop["currency"]), 2)

    for mode in cfg.get("modes", []):
        row = tariffs.get(mode)
        if row and row.get("active"):
            options.append({"id": option_id(pid, mode), "key": mode, "kind": "CLASSIC", "label": CLIENT_CLASSIC_LABEL,
                            "fee": await tariff_fee(row), "per_unit": False,
                            "delay": row.get("delay_label") or DEFAULT_DELAY["CLASSIC"],
                            "tariff_fee": float(row["fee"]), "tariff_currency": row.get("currency")})
    row = tariffs.get(FAST)
    if row and row.get("active"):
        options.append({"id": option_id(pid, FAST), "key": FAST, "kind": "FAST", "label": "Fast Delivery",
                        "help": HELP[FAST], "fee": await tariff_fee(row), "per_unit": False,
                        "delay": row.get("delay_label") or DEFAULT_DELAY[FAST],
                        "tariff_fee": float(row["fee"]), "tariff_currency": row.get("currency")})
    if cfg.get("ultrafast_fee") is not None:
        options.append({"id": option_id(pid, ULTRA), "key": ULTRA, "kind": "ULTRAFAST", "label": "UltraFast Delivery",
                        "help": HELP[ULTRA], "fee": float(cfg["ultrafast_fee"]), "per_unit": False,
                        "delay": DEFAULT_DELAY[ULTRA], "tariff_fee": float(cfg["ultrafast_fee"]),
                        "tariff_currency": shop["currency"]})
    if not options:  # rien de proposable (tarifs admin non configurés) : ancien calcul, le produit reste achetable
        fee = max(0.0, float(product.get("shipping_fee") or 0))
        options.append({"id": option_id(pid, "LEGACY"), "key": "LEGACY", "kind": "CLASSIC", "label": CLIENT_CLASSIC_LABEL,
                        "fee": fee, "per_unit": True, "delay": DEFAULT_DELAY["CLASSIC"], "tariff_fee": fee,
                        "tariff_currency": shop.get("currency", "")})
        return {"applicable": True, "legacy": True, "options": options}
    return {"applicable": True, "legacy": False, "options": options}


async def local_shipping(shop: dict, entries: list, dest: str, choices: Optional[dict]) -> tuple:
    """Frais de livraison locaux recalculés côté serveur + instantané par ligne. entries = (produit, qté, variante)."""
    choices = choices or {}
    tariffs = await country_tariffs(shop["country"])
    total, lines = 0.0, []
    for product, qty, variant_id in entries:
        built = await build_options(product, shop, dest, tariffs=tariffs)
        options = built["options"]
        choice = choices.get((product["id"], variant_id)) or choices.get((product["id"], None))
        if not options:
            if not built["applicable"]:
                fee = float(product.get("shipping_fee") or 0) * qty
                lines.append(_line(product, variant_id, qty, {"key": "LEGACY", "kind": "CLASSIC", "label": CLIENT_CLASSIC_LABEL,
                                                              "tariff_fee": float(product.get("shipping_fee") or 0),
                                                              "tariff_currency": shop["currency"], "delay": ""}, fee, shop, dest))
                total += fee
                continue
            raise HTTPException(status_code=400, detail=f"Aucun mode de livraison disponible pour « {product['name']} » dans ce pays")
        if choice:
            opt = next((o for o in options if o["id"] == choice), None)
            if not opt:
                raise HTTPException(status_code=400, detail=f"Mode de livraison indisponible pour « {product['name']} »")
        else:
            opt = min(options, key=lambda o: o["fee"])
        fee = round(opt["fee"] * (qty if opt["per_unit"] else 1), 2)
        lines.append(_line(product, variant_id, qty, opt, fee, shop, dest))
        total += fee
    return round(total, 2), lines


def _line(product, variant_id, qty, opt, fee, shop, dest) -> dict:
    return {"product_id": product["id"], "variant_id": variant_id, "product_name": product.get("name", ""),
            "mode": opt["key"], "kind": opt["kind"], "label": opt["label"], "qty": qty,
            "fee": round(fee, 2), "currency": shop["currency"],
            "tariff_fee": opt.get("tariff_fee"), "tariff_currency": opt.get("tariff_currency"),
            "country": dest or shop.get("country", ""), "announced_delay": opt.get("delay", ""),
            "validated_at": now_iso()}


def public_lines(lines: list) -> list:
    """Vue client : jamais de nom de véhicule."""
    return [{k: v for k, v in l.items() if k not in ("mode", "tariff_fee", "tariff_currency")} for l in (lines or [])]


def strip_order_for_customer(order: dict) -> dict:
    if order.get("delivery_lines"):
        order["delivery_lines"] = public_lines(order["delivery_lines"])
    return order


# ---------------- API client ----------------
class OptionsReq(BaseModel):
    product_ids: List[str]


async def _options_for(product_id: str, country: Optional[str], buyer_currency: Optional[str]) -> dict:
    product = await db.products.find_one({"id": product_id, "status": "ACTIVE"})
    if not product:
        raise HTTPException(status_code=404, detail="Produit introuvable")
    shop = await db.shops.find_one({"id": product["shop_id"]})
    built = await build_options(product, shop, country or shop.get("country"))
    cur = buyer_currency or shop["currency"]
    try:
        r = await fx.rate(shop["currency"], cur)
    except Exception:
        cur, r = shop["currency"], 1.0
    opts = [{"id": o["id"], "kind": o["kind"], "label": o["label"], "help": o.get("help"),
             "fee": round(o["fee"] * r, 2),
             "per_unit": o["per_unit"]} for o in built["options"]]
    return {"product_id": product_id, "applicable": built["applicable"], "currency": cur, "options": opts}


@router.post("/delivery/options")
async def delivery_options(req: OptionsReq, user: dict = Depends(get_current_user)):
    cur = fx.buyer_currency(user) or None
    out = {}
    for pid in req.product_ids[:50]:
        try:
            out[pid] = await _options_for(pid, user.get("country"), cur)
        except HTTPException:
            out[pid] = {"product_id": pid, "applicable": False, "options": []}
    return {"products": out}


@router.get("/delivery/product/{product_id}")
async def product_delivery_public(product_id: str, country: Optional[str] = None):
    """Aperçu public (fiche produit) : options du pays indiqué, par défaut celui de la boutique."""
    return await _options_for(product_id, country, None)


# ---------------- API vendeur ----------------
class ProductDeliveryReq(BaseModel):
    modes: List[str] = []
    ultrafast_fee: Optional[float] = None


async def _owned_product(product_id: str, user: dict):
    product = await db.products.find_one({"id": product_id, "status": {"$ne": "DELETED"}})
    shop = await db.shops.find_one({"id": product["shop_id"]}) if product else None
    if not product or not shop or shop.get("owner_id") != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    return product, shop


@router.get("/products/{product_id}/delivery")
async def get_product_delivery(product_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    product, shop = await _owned_product(product_id, user)
    cfg = await get_config(product_id)
    return {"config": cfg, "local": is_local_capable(product), "currency": shop["currency"],
            "modes": [{"id": m, "label": CLASSIC_LABELS[m]} for m in CLASSIC]}


@router.put("/products/{product_id}/delivery")
async def set_product_delivery(product_id: str, req: ProductDeliveryReq, user: dict = Depends(require_roles("MERCHANT"))):
    product, shop = await _owned_product(product_id, user)
    existing = await get_config(product_id)
    cfg = prepare(product.get("origin_type", "LOCAL"), req.modes, req.ultrafast_fee, existing)
    if cfg:
        await save_config(product, shop, user, cfg)
    return {"config": await get_config(product_id)}


# ---------------- API administrateur ----------------
class TariffRow(BaseModel):
    mode_id: str
    fee: float = 0
    active: bool = False
    delay_label: Optional[str] = ""
    conditions: Optional[str] = ""


class TariffsReq(BaseModel):
    currency: Optional[str] = None
    rows: List[TariffRow]


def _country(name: str) -> dict:
    c = next((c for c in COUNTRIES if c["name"] == name), None)
    if not c:
        raise HTTPException(status_code=404, detail="Pays inconnu")
    return c


@router.get("/admin/delivery-tariffs/{country}")
async def admin_get_tariffs(country: str, user: dict = Depends(require_module("settings"))):
    c = _country(country)
    tariffs = await country_tariffs(country)
    cur = next((t["currency"] for t in tariffs.values()), None) or currency_for_country(country)["code"]
    rows = []
    for mode in CLASSIC + [FAST]:
        t = tariffs.get(mode) or {}
        rows.append({"mode_id": mode, "label": CLASSIC_LABELS.get(mode, "Fast Delivery"), "owner": "Administrateur",
                     "fee": t.get("fee", 0), "active": bool(t.get("active", False)), "currency": t.get("currency", cur),
                     "delay_label": t.get("delay_label", ""), "conditions": t.get("conditions", ""),
                     "updated_at": t.get("updated_at"), "configured": bool(t)})
    rows.append({"mode_id": ULTRA, "label": "UltraFast Delivery", "owner": "Vendeur", "fee": None, "active": True,
                 "currency": cur, "delay_label": DEFAULT_DELAY[ULTRA], "conditions": "", "locked": True})
    configs = await db.product_delivery_config.count_documents({})
    return {"country": country, "country_code": c["iso2"], "currency": cur, "rows": rows,
            "configured_products": configs}


@router.put("/admin/delivery-tariffs/{country}")
async def admin_set_tariffs(country: str, req: TariffsReq, user: dict = Depends(require_module("settings"))):
    c = _country(country)
    cur = (req.currency or "").strip().upper() or None
    if cur:
        try:
            supported = cur in (await fx.get_rates())["rates"]
        except Exception:
            supported = True
        if not supported:
            raise HTTPException(status_code=400, detail="Devise non supportée")
    old = await country_tariffs(country)
    cur = cur or next((t["currency"] for t in old.values()), None) or currency_for_country(country)["code"]
    seen = set()
    for row in req.rows:
        if row.mode_id == ULTRA:
            raise HTTPException(status_code=400, detail="Le tarif UltraFast Delivery est défini par le vendeur pour chaque produit")
        if row.mode_id not in CLASSIC + [FAST] or row.mode_id in seen:
            raise HTTPException(status_code=400, detail=f"Mode invalide : {row.mode_id}")
        seen.add(row.mode_id)
        fee = _amount(row.fee, "Tarif")
        await db.delivery_tariffs.update_one(
            {"country": country, "mode_id": row.mode_id},
            {"$set": {"country_code": c["iso2"], "currency": cur, "fee": fee, "active": bool(row.active),
                      "delay_label": (row.delay_label or "").strip()[:80],
                      "conditions": (row.conditions or "").strip()[:500],
                      "updated_at": now_iso(), "updated_by": user["id"]},
             "$setOnInsert": {"id": new_id(), "created_at": now_iso()}}, upsert=True)
    if cur:
        await db.delivery_tariffs.update_many({"country": country}, {"$set": {"currency": cur}})
    await audit_log(user, "SET_DELIVERY_TARIFFS", "country", country,
                    {k: {"fee": v["fee"], "active": v["active"]} for k, v in old.items()},
                    {r.mode_id: {"fee": r.fee, "active": r.active} for r in req.rows})
    return await admin_get_tariffs(country, user)


async def setup_delivery():
    await db.delivery_tariffs.create_index([("country", 1), ("mode_id", 1)], unique=True)
    await db.product_delivery_config.create_index("product_id", unique=True)
