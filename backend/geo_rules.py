"""Pure rules for product provenance, unit normalisation and sale-point matching (no I/O)."""
import math
import re
import unicodedata
from typing import Optional

ORIGIN_TYPES = ("LOCAL", "EXTERNAL", "INTERNATIONAL")
SALE_POINT_KINDS = ("SHOP", "SUPERMARKET", "MARKET", "WHOLESALER", "DEPOT", "OTHER")
SALES_PROFILES = ("INDEPENDENT", "DEPENDENT")

WEIGHT_TO_KG = {"kg": 1.0, "g": 0.001, "lb": 0.45359237}
DIM_TO_CM = {"cm": 1.0, "mm": 0.1, "m": 100.0, "in": 2.54}

# Two records closer than this with the same normalised name are the same sale point.
DUPLICATE_RADIUS_M = 150


def norm_text(value: Optional[str]) -> str:
    """Case/accent/punctuation-insensitive form used to compare names and cities."""
    s = unicodedata.normalize("NFKD", str(value or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def classify_origin(shop_country: str, shop_city: str, origin_country: str, origin_city: str) -> str:
    """LOCAL: same country and city as the shop; EXTERNAL: same country, other city;
    INTERNATIONAL: other country. Always derived from the locations, never declared."""
    if not norm_text(shop_country) or not norm_text(origin_country):
        raise ValueError("Le pays de la boutique et le pays d'origine sont obligatoires.")
    if norm_text(origin_country) != norm_text(shop_country):
        return "INTERNATIONAL"
    if not norm_text(origin_city) or not norm_text(shop_city):
        raise ValueError("La ville d'origine est obligatoire pour un produit du même pays que la boutique.")
    return "LOCAL" if norm_text(origin_city) == norm_text(shop_city) else "EXTERNAL"


def _non_negative(value, label: str) -> Optional[float]:
    if value in (None, ""):
        return None
    v = float(value)
    if not math.isfinite(v) or v < 0:
        raise ValueError(f"{label} doit être un nombre positif ou nul.")
    return v


def normalize_measures(weight, weight_unit: str, length, width, height, dim_unit: str) -> dict:
    """Validate optional weight/dimensions and return canonical kg / cm values (None when not given)."""
    weight_unit = (weight_unit or "kg").lower()
    dim_unit = (dim_unit or "cm").lower()
    if weight_unit not in WEIGHT_TO_KG:
        raise ValueError("Unité de poids invalide (kg, g, lb).")
    if dim_unit not in DIM_TO_CM:
        raise ValueError("Unité de dimension invalide (cm, mm, m, in).")
    w = _non_negative(weight, "Le poids")
    dims = [_non_negative(x, n) for x, n in ((length, "La longueur"), (width, "La largeur"), (height, "La hauteur"))]
    return {
        "weight_kg": round(w * WEIGHT_TO_KG[weight_unit], 4) if w else None,
        "length_cm": round(dims[0] * DIM_TO_CM[dim_unit], 3) if dims[0] else None,
        "width_cm": round(dims[1] * DIM_TO_CM[dim_unit], 3) if dims[1] else None,
        "height_cm": round(dims[2] * DIM_TO_CM[dim_unit], 3) if dims[2] else None,
    }


def validate_coords(lat, lon) -> tuple:
    if lat is None or lon is None:
        raise ValueError("La latitude et la longitude sont obligatoires.")
    lat, lon = float(lat), float(lon)
    if not (math.isfinite(lat) and math.isfinite(lon)) or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        raise ValueError("Coordonnées GPS invalides.")
    return round(lat, 6), round(lon, 6)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def is_duplicate_sale_point(a: dict, b: dict) -> bool:
    """Same country, city and normalised name, and within DUPLICATE_RADIUS_M of each other."""
    if norm_text(a.get("country")) != norm_text(b.get("country")):
        return False
    if norm_text(a.get("city")) != norm_text(b.get("city")):
        return False
    if norm_text(a.get("name")) != norm_text(b.get("name")):
        return False
    return haversine_m(a["lat"], a["lon"], b["lat"], b["lon"]) <= DUPLICATE_RADIUS_M


def build_provenance(data: dict, shop: dict) -> dict:
    """Origin classification plus normalised weight/dimensions for a product of `shop`.
    Without an explicit origin country the product is deemed to come from the shop's own city."""
    declared = bool((data.get("origin_country") or "").strip())
    country = (data.get("origin_country") or "").strip() or shop["country"]
    city = (data.get("origin_city") or "").strip() or ("" if declared else shop["city"])
    if data.get("purchase_price") is not None and float(data["purchase_price"]) < 0:
        raise ValueError("Le prix d'achat doit être positif ou nul.")
    if data.get("lead_time_days") is not None and int(data["lead_time_days"]) < 0:
        raise ValueError("Le délai d'approvisionnement doit être positif ou nul.")
    origin_type = classify_origin(shop["country"], shop["city"], country, city)
    measures = normalize_measures(data.get("weight"), data.get("weight_unit"), data.get("length"),
                                  data.get("width"), data.get("height"), data.get("dim_unit"))
    return {"origin_country": country, "origin_city": city, "origin_type": origin_type,
            "origin_declared": declared, **measures}
