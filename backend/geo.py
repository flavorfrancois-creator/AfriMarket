"""Maps (D2): address geocoding, reverse geocoding and road routing on OpenStreetMap services
(Nominatim + OSRM, URLs configurable). Results are cached; routing falls back to a clearly
flagged estimate when the routing service is unreachable."""
import asyncio
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import geo_rules
from db import db
from sourcing_points import reader

router = APIRouter(prefix="/api/geo")
logger = logging.getLogger("geo")

NOMINATIM_URL = os.environ.get("NOMINATIM_URL", "https://nominatim.openstreetmap.org").rstrip("/")
OSRM_URL = os.environ.get("OSRM_URL", "https://router.project-osrm.org").rstrip("/")
USER_AGENT = os.environ.get("GEO_USER_AGENT", "AfriMarket/1.0 (marketplace logistics)")
TIMEOUT_S = float(os.environ.get("GEO_TIMEOUT_S", "8"))
GEOCODE_TTL = timedelta(days=30)
ROUTE_TTL = timedelta(days=7)
MAX_ROUTE_POINTS = 12
RATE_LIMIT = (40, 60)  # requests per window (seconds) per user
DETOUR_FACTOR = 1.4  # straight line -> road distance when routing is unavailable
FALLBACK_SPEED_KMH = 30.0

_nominatim_lock = asyncio.Lock()
_last_nominatim = 0.0
_hits: dict = {}


# ---------------- pure helpers ----------------
def parse_nominatim(item: dict) -> dict:
    a = item.get("address") or {}
    city = a.get("city") or a.get("town") or a.get("village") or a.get("municipality") or a.get("county") or ""
    district = a.get("suburb") or a.get("neighbourhood") or a.get("city_district") or a.get("quarter") or ""
    road = " ".join(x for x in (a.get("house_number"), a.get("road")) if x)
    return {
        "label": item.get("display_name", ""), "lat": round(float(item["lat"]), 6), "lon": round(float(item["lon"]), 6),
        "address": road, "district": district, "city": city, "country": a.get("country", ""),
        "country_code": (a.get("country_code") or "").upper(),
    }


def fallback_leg(a: tuple, b: tuple) -> dict:
    km = geo_rules.haversine_m(a[0], a[1], b[0], b[1]) / 1000 * DETOUR_FACTOR
    return {"km": round(km, 3), "duration_min": round(km / FALLBACK_SPEED_KMH * 60, 1),
            "geometry": [[a[0], a[1]], [b[0], b[1]]], "provider": "estimate", "estimated": True}


def parse_osrm_leg(data: dict) -> Optional[dict]:
    routes = (data or {}).get("routes") or []
    if (data or {}).get("code") != "Ok" or not routes:
        return None
    r = routes[0]
    coords = (r.get("geometry") or {}).get("coordinates") or []
    return {"km": round(r["distance"] / 1000, 3), "duration_min": round(r["duration"] / 60, 1),
            "geometry": [[c[1], c[0]] for c in coords], "provider": "osrm", "estimated": False}


def _key(a: tuple, b: tuple) -> str:
    return f"{a[0]:.5f},{a[1]:.5f}>{b[0]:.5f},{b[1]:.5f}"


def check_rate(user_id: str, now: Optional[float] = None) -> bool:
    now = time.monotonic() if now is None else now
    limit, window = RATE_LIMIT
    hits = [t for t in _hits.get(user_id, []) if now - t < window]
    if len(hits) >= limit:
        _hits[user_id] = hits
        return False
    hits.append(now)
    _hits[user_id] = hits
    return True


# ---------------- network ----------------
async def _http_get_json(url: str, params: Optional[dict] = None):
    async with httpx.AsyncClient(timeout=TIMEOUT_S, headers={"User-Agent": USER_AGENT}) as http:
        r = await http.get(url, params=params)
        r.raise_for_status()
        return r.json()


async def _nominatim(path: str, params: dict):
    """Public Nominatim allows 1 request/second: serialise and space calls."""
    global _last_nominatim
    async with _nominatim_lock:
        wait = 1.05 - (time.monotonic() - _last_nominatim)
        if wait > 0 and "openstreetmap.org" in NOMINATIM_URL:
            await asyncio.sleep(wait)
        try:
            return await _http_get_json(f"{NOMINATIM_URL}{path}", params)
        finally:
            _last_nominatim = time.monotonic()


async def _cached(coll: str, key: str):
    doc = await db[coll].find_one({"key": key})
    return doc["value"] if doc else None


async def _store(coll: str, key: str, value, ttl: timedelta):
    await db[coll].update_one({"key": key}, {"$set": {"key": key, "value": value,
                                                      "expires_at": datetime.now(timezone.utc) + ttl}}, upsert=True)


async def geocode(q: str, country_code: Optional[str] = None, limit: int = 5) -> List[dict]:
    q = " ".join(q.split())
    key = f"g|{geo_rules.norm_text(q)}|{(country_code or '').lower()}|{limit}"
    hit = await _cached("geo_cache", key)
    if hit is not None:
        return hit
    params = {"q": q, "format": "jsonv2", "addressdetails": 1, "limit": limit}
    if country_code:
        params["countrycodes"] = country_code.lower()
    try:
        raw = await _nominatim("/search", params)
    except Exception as e:  # noqa: BLE001
        logger.warning("geocode failed: %s", e)
        raise HTTPException(status_code=503, detail="Service de recherche d'adresses indisponible. Placez le marqueur manuellement.")
    results = [parse_nominatim(i) for i in raw if "lat" in i and "lon" in i]
    await _store("geo_cache", key, results, GEOCODE_TTL)
    return results


async def reverse(lat: float, lon: float) -> Optional[dict]:
    key = f"r|{lat:.5f}|{lon:.5f}"
    hit = await _cached("geo_cache", key)
    if hit is not None:
        return hit or None
    try:
        raw = await _nominatim("/reverse", {"lat": lat, "lon": lon, "format": "jsonv2", "addressdetails": 1})
    except Exception as e:  # noqa: BLE001
        logger.warning("reverse geocode failed: %s", e)
        raise HTTPException(status_code=503, detail="Service de recherche d'adresses indisponible.")
    result = parse_nominatim({**raw, "lat": lat, "lon": lon}) if raw and "error" not in raw else {}
    await _store("geo_cache", key, result, GEOCODE_TTL)
    return result or None


async def route_leg(a: tuple, b: tuple) -> dict:
    """Road distance/time between two points (cached); estimated fallback if OSRM is unreachable."""
    key = _key(a, b)
    hit = await _cached("route_segments", key)
    if hit:
        return {**hit, "cached": True}
    try:
        data = await _http_get_json(f"{OSRM_URL}/route/v1/driving/{a[1]},{a[0]};{b[1]},{b[0]}",
                                    {"overview": "simplified", "geometries": "geojson"})
        leg = parse_osrm_leg(data)
    except Exception as e:  # noqa: BLE001
        logger.warning("routing failed: %s", e)
        leg = None
    if not leg:
        return {**fallback_leg(a, b), "cached": False}
    await _store("route_segments", key, leg, ROUTE_TTL)
    return {**leg, "cached": False}


async def route(points: List[tuple]) -> dict:
    legs = await asyncio.gather(*[route_leg(points[i], points[i + 1]) for i in range(len(points) - 1)])
    segments = [{"from": list(points[i]), "to": list(points[i + 1]), **leg} for i, leg in enumerate(legs)]
    return {
        "km": round(sum(s["km"] for s in segments), 3),
        "duration_min": round(sum(s["duration_min"] for s in segments), 1),
        "estimated": any(s["estimated"] for s in segments),
        "segments": segments,
    }


# ---------------- API ----------------
class PointReq(BaseModel):
    lat: float
    lon: float


class RouteReq(BaseModel):
    points: List[PointReq] = Field(min_length=2, max_length=MAX_ROUTE_POINTS)


def _limited(user: dict):
    if not check_rate(user["id"]):
        raise HTTPException(status_code=429, detail="Trop de requêtes cartographiques. Réessayez dans une minute.")


@router.get("/geocode")
async def api_geocode(q: str, country_code: Optional[str] = None, user: dict = Depends(reader)):
    if len(q.strip()) < 3:
        raise HTTPException(status_code=400, detail="Saisissez au moins 3 caractères.")
    _limited(user)
    return {"results": await geocode(q[:200], country_code if country_code and len(country_code) == 2 else None)}


@router.get("/reverse")
async def api_reverse(lat: float, lon: float, user: dict = Depends(reader)):
    try:
        lat, lon = geo_rules.validate_coords(lat, lon)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    _limited(user)
    return {"result": await reverse(lat, lon)}


@router.post("/route")
async def api_route(req: RouteReq, user: dict = Depends(reader)):
    try:
        pts = [geo_rules.validate_coords(p.lat, p.lon) for p in req.points]
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    _limited(user)
    return await route(pts)


async def setup_geo():
    await db.geo_cache.create_index("key", unique=True)
    await db.geo_cache.create_index("expires_at", expireAfterSeconds=0)
    await db.route_segments.create_index("key", unique=True)
    await db.route_segments.create_index("expires_at", expireAfterSeconds=0)
