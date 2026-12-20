import os

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_sourcing")

import asyncio
import zlib

import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

import business
import geo_rules
import sourcing_points
from security import get_current_user

def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


SHOP = {"country": "Cameroun", "city": "Douala"}


# ---------------- provenance rules ----------------
@pytest.mark.parametrize("origin_country,origin_city,expected", [
    ("Cameroun", "douala", "LOCAL"),
    ("cameroun", "  Douala ", "LOCAL"),
    ("Cameroun", "Yaoundé", "EXTERNAL"),
    ("Chine", "Guangzhou", "INTERNATIONAL"),
    ("Chine", "", "INTERNATIONAL"),
])
def test_origin_type_is_derived_from_locations(origin_country, origin_city, expected):
    assert geo_rules.classify_origin(SHOP["country"], SHOP["city"], origin_country, origin_city) == expected


def test_same_country_requires_origin_city():
    with pytest.raises(ValueError):
        geo_rules.classify_origin("Cameroun", "Douala", "Cameroun", "")


def test_default_origin_is_shop_city_and_not_declared():
    out = geo_rules.build_provenance({}, SHOP)
    assert (out["origin_type"], out["origin_declared"], out["origin_city"]) == ("LOCAL", False, "Douala")


def test_declared_origin_cannot_be_overridden_with_a_type():
    out = geo_rules.build_provenance({"origin_country": "Cameroun", "origin_city": "Yaoundé", "origin_type": "LOCAL"}, SHOP)
    assert out["origin_type"] == "EXTERNAL" and out["origin_declared"] is True


def test_measures_are_optional_and_normalised():
    assert geo_rules.build_provenance({}, SHOP)["weight_kg"] is None
    m = geo_rules.build_provenance({"weight": 500, "weight_unit": "g", "length": 1, "width": 20, "height": 3,
                                    "dim_unit": "m"}, SHOP)
    assert m["weight_kg"] == 0.5 and m["length_cm"] == 100 and m["width_cm"] == 2000


@pytest.mark.parametrize("bad", [{"weight": -1}, {"weight_unit": "tonne", "weight": 1}, {"dim_unit": "ft", "length": 1},
                                 {"purchase_price": -5}, {"lead_time_days": -2}])
def test_invalid_measures_rejected(bad):
    with pytest.raises(ValueError):
        geo_rules.build_provenance(bad, SHOP)


def test_duplicate_detection_uses_name_city_and_distance():
    a = {"name": "Marché Mokolo", "city": "Yaoundé", "country": "Cameroun", "lat": 3.8667, "lon": 11.5167}
    assert geo_rules.is_duplicate_sale_point(a, {**a, "name": "marche  mokolo", "lat": 3.8670})
    assert not geo_rules.is_duplicate_sale_point(a, {**a, "lat": 3.90})
    assert not geo_rules.is_duplicate_sale_point(a, {**a, "name": "Autre marché"})
    assert not geo_rules.is_duplicate_sale_point(a, {**a, "city": "Douala"})


# ---------------- API ----------------
@pytest.fixture
def api(monkeypatch):
    mock_db = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(sourcing_points, "db", mock_db)
    monkeypatch.setattr(business, "db", mock_db)
    app = FastAPI()
    app.include_router(sourcing_points.router)
    current = {"user": None}

    async def fake_user():
        stored = await mock_db.users.find_one({"_id": ObjectId(current["user"]["id"])}) or {}
        return {**{k: v for k, v in stored.items() if k != "_id"}, **current["user"]}

    app.dependency_overrides[get_current_user] = fake_user

    def login(uid="u1", role="MERCHANT", **extra):
        oid = ObjectId(str(zlib.crc32(uid.encode())).zfill(24)) if len(uid) != 24 else ObjectId(uid)
        run(mock_db.users.update_one({"_id": oid}, {"$setOnInsert": {"role": role}}, upsert=True))
        current["user"] = {"id": str(oid), "email": f"{uid}@x.io", "role": role}
        if extra:
            run(mock_db.users.update_one({"_id": oid}, {"$set": extra}))
        return str(oid)

    return TestClient(app), login, mock_db


SP = {"kind": "MARKET", "name": "Marché Mokolo", "address": "Rue 1", "district": "Mokolo", "city": "Yaoundé",
      "country": "Cameroun", "lat": 3.8667, "lon": 11.5167}


def test_sales_profile_set_and_required_for_sale_points(api):
    client, login, _ = api
    login()
    assert client.get("/api/seller/profile").json()["sales_profile"] is None
    assert client.post("/api/sale-points", json=SP).status_code == 403
    assert client.put("/api/seller/profile", json={"sales_profile": "BOSS"}).status_code == 400
    assert client.put("/api/seller/profile", json={"sales_profile": "DEPENDENT"}).json()["sales_profile"] == "DEPENDENT"
    assert client.post("/api/sale-points", json=SP).status_code == 200


def test_legacy_merchant_with_shop_is_independent(api):
    client, login, db = api
    uid = login()
    run(db.shops.insert_one({"id": "s1", "owner_id": uid}))
    assert client.get("/api/seller/profile").json()["sales_profile"] == "INDEPENDENT"


def test_non_merchant_cannot_use_seller_or_sale_point_routes(api):
    client, login, _ = api
    login(role="CLIENT")
    assert client.put("/api/seller/profile", json={"sales_profile": "DEPENDENT"}).status_code == 403
    assert client.get("/api/sale-points").status_code == 403


def test_sale_point_is_not_duplicated(api):
    client, login, db = api
    login("u1", sales_profile="DEPENDENT")
    first = client.post("/api/sale-points", json=SP).json()
    assert first["created"] is True
    login("u2", sales_profile="INDEPENDENT")
    again = client.post("/api/sale-points", json={**SP, "name": "MARCHE mokolo", "lat": 3.8668}).json()
    assert again["created"] is False and again["sale_point"]["id"] == first["sale_point"]["id"]
    assert len(client.get("/api/sale-points").json()["sale_points"]) == 1


def test_invalid_coordinates_and_kind_rejected(api):
    client, login, _ = api
    login("u1", sales_profile="DEPENDENT")
    assert client.post("/api/sale-points", json={**SP, "lat": 95}).status_code == 400
    assert client.post("/api/sale-points", json={**SP, "kind": "CASTLE"}).status_code == 400


def test_only_creator_or_staff_can_edit_sale_point(api):
    client, login, _ = api
    login("u1", sales_profile="DEPENDENT")
    spid = client.post("/api/sale-points", json=SP).json()["sale_point"]["id"]
    assert client.put(f"/api/sale-points/{spid}", json={"lat": 3.87, "lon": 11.52}).json()["sale_point"]["lat"] == 3.87
    login("u2", sales_profile="DEPENDENT")
    assert client.put(f"/api/sale-points/{spid}", json={"name": "Hack"}).status_code == 403
    login("u1", sales_profile="DEPENDENT")
    assert client.put(f"/api/sale-points/{spid}", json={"active": False}).status_code == 403
    login("a1", role="ADMIN")
    assert client.put(f"/api/sale-points/{spid}", json={"active": False}).status_code == 200
    assert client.get("/api/sale-points").json()["sale_points"] == []


def test_move_into_existing_sale_point_conflicts(api):
    client, login, _ = api
    login("u1", sales_profile="DEPENDENT")
    client.post("/api/sale-points", json=SP)
    other = client.post("/api/sale-points", json={**SP, "lat": 3.95, "lon": 11.6}).json()["sale_point"]["id"]
    assert client.put(f"/api/sale-points/{other}", json={"lat": 3.8667, "lon": 11.5167}).status_code == 409


def test_admin_sellers_listing_requires_shops_permission(api):
    client, login, _ = api
    login("u1", sales_profile="DEPENDENT")
    assert client.get("/api/admin/sellers").status_code == 403
    login("m1", role="MODERATOR")
    assert client.get("/api/admin/sellers").status_code == 403
    login("a1", role="ADMIN")
    assert client.get("/api/admin/sellers").status_code == 200
