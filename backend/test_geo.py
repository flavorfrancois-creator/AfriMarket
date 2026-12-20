import os

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_geo")

import zlib

import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

import business
import geo
import sourcing_points
from security import get_current_user

NOMINATIM_ITEM = {
    "lat": "4.0511", "lon": "9.7679", "display_name": "Akwa, Douala, Cameroun",
    "address": {"road": "Rue Joss", "house_number": "12", "suburb": "Akwa", "city": "Douala",
                "country": "Cameroun", "country_code": "cm"},
}
OSRM_OK = {"code": "Ok", "routes": [{"distance": 12345.0, "duration": 1500.0,
                                      "geometry": {"coordinates": [[9.76, 4.05], [9.70, 4.10]]}}]}


def test_parse_nominatim_extracts_address_parts():
    r = geo.parse_nominatim(NOMINATIM_ITEM)
    assert (r["city"], r["district"], r["address"], r["country_code"]) == ("Douala", "Akwa", "12 Rue Joss", "CM")
    assert (r["lat"], r["lon"]) == (4.0511, 9.7679)


def test_parse_osrm_swaps_to_lat_lon_and_rejects_errors():
    leg = geo.parse_osrm_leg(OSRM_OK)
    assert leg["km"] == 12.345 and leg["duration_min"] == 25.0 and leg["geometry"][0] == [4.05, 9.76]
    assert geo.parse_osrm_leg({"code": "NoRoute", "routes": []}) is None


def test_fallback_is_flagged_estimate_longer_than_straight_line():
    a, b = (4.05, 9.76), (4.15, 9.76)
    leg = geo.fallback_leg(a, b)
    straight_km = 11.1
    assert leg["estimated"] is True and leg["km"] > straight_km


def test_rate_limit():
    geo._hits.clear()
    assert all(geo.check_rate("u", now=100.0 + i * 0.01) for i in range(geo.RATE_LIMIT[0]))
    assert geo.check_rate("u", now=101.0) is False
    assert geo.check_rate("u", now=100.0 + geo.RATE_LIMIT[1] + 1) is True


@pytest.fixture
def api(monkeypatch):
    mock_db = AsyncMongoMockClient()["t"]
    for mod in (sourcing_points, business, geo):
        monkeypatch.setattr(mod, "db", mock_db)
    geo._hits.clear()
    calls = []
    state = {"osrm": OSRM_OK, "fail": False}

    async def fake_get(url, params=None):
        calls.append(url)
        if state["fail"]:
            raise RuntimeError("down")
        return [NOMINATIM_ITEM] if "/search" in url else (NOMINATIM_ITEM if "/reverse" in url else state["osrm"])

    monkeypatch.setattr(geo, "_http_get_json", fake_get)
    monkeypatch.setattr(geo, "NOMINATIM_URL", "http://local-nominatim")
    app = FastAPI()
    app.include_router(geo.router)
    who = {"role": "MERCHANT"}
    uid = str(ObjectId(str(zlib.crc32(b"u")).zfill(24)))

    async def fake_user():
        return {"id": uid, "role": who["role"], "email": "u@x.io"}

    app.dependency_overrides[get_current_user] = fake_user
    return TestClient(app), calls, state, who


def test_geocode_is_cached_and_validated(api):
    client, calls, _, _ = api
    assert client.get("/api/geo/geocode", params={"q": "ab"}).status_code == 400
    first = client.get("/api/geo/geocode", params={"q": "Akwa Douala", "country_code": "cm"}).json()["results"]
    assert first[0]["city"] == "Douala"
    client.get("/api/geo/geocode", params={"q": "  akwa   douala ", "country_code": "cm"})
    assert len(calls) == 1


def test_geocode_unavailable_returns_503(api):
    client, _, state, _ = api
    state["fail"] = True
    assert client.get("/api/geo/geocode", params={"q": "Akwa Douala"}).status_code == 503


def test_reverse_rejects_bad_coordinates(api):
    client, _, _, _ = api
    assert client.get("/api/geo/reverse", params={"lat": 120, "lon": 5}).status_code == 400
    assert client.get("/api/geo/reverse", params={"lat": 4.05, "lon": 9.76}).json()["result"]["city"] == "Douala"


def test_route_sums_segments_and_caches_each_leg(api):
    client, calls, _, _ = api
    pts = [{"lat": 4.05, "lon": 9.76}, {"lat": 4.10, "lon": 9.70}, {"lat": 4.20, "lon": 9.60}]
    r = client.post("/api/geo/route", json={"points": pts}).json()
    assert len(r["segments"]) == 2 and r["km"] == 24.69 and r["estimated"] is False
    n = len(calls)
    again = client.post("/api/geo/route", json={"points": pts[:2]}).json()
    assert len(calls) == n and again["segments"][0]["cached"] is True


def test_route_falls_back_to_estimate_when_osrm_down(api):
    client, _, state, _ = api
    state["fail"] = True
    r = client.post("/api/geo/route", json={"points": [{"lat": 4.05, "lon": 9.76}, {"lat": 4.15, "lon": 9.76}]}).json()
    assert r["estimated"] is True and r["km"] > 11


def test_route_limits_and_permissions(api):
    client, _, _, who = api
    assert client.post("/api/geo/route", json={"points": [{"lat": 1, "lon": 1}]}).status_code == 422
    assert client.post("/api/geo/route", json={"points": [{"lat": 99, "lon": 1}, {"lat": 1, "lon": 1}]}).status_code == 400
    who["role"] = "CLIENT"
    assert client.get("/api/geo/reverse", params={"lat": 1, "lon": 1}).status_code == 403
