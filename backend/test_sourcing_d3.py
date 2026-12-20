import os

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_offers")

import asyncio
import zlib

import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

import business
import product_matching as pm
import sourcing_offers
import sourcing_points
from security import get_current_user


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---------------- matching rules ----------------
RICE = {"name": "Riz parfumé sac de 25 kg", "category": "Alimentation", "attributes": {"marque": "Tasty"}}


@pytest.mark.parametrize("label", ["Riz parfumé 25 kg", "Riz parfumé sac de 25 kilogrammes", "Sac de riz parfumé 25 kg"])
def test_same_item_variants_score_high_but_need_confirmation(label):
    r = pm.score_match({"label": label, "category": "Alimentation", "brand": "Tasty"}, RICE)
    assert r["level"] == "HIGH" and not r["conflicts"] and r["auto_confirmable"] is False


def test_similar_name_with_other_size_is_incompatible():
    r = pm.score_match({"label": "Riz parfumé 5 kg", "category": "Alimentation"}, RICE)
    assert r["level"] == "INCOMPATIBLE" and "formats ou poids différents" in r["conflicts"]


def test_other_brand_is_incompatible():
    r = pm.score_match({"label": "Riz parfumé 25 kg", "brand": "Mama"}, RICE)
    assert r["level"] == "INCOMPATIBLE"


def test_weight_field_is_used_when_name_has_no_size():
    p = {"name": "Huile végétale", "weight_kg": 5}
    assert pm.score_match({"label": "Huile végétale", "weight_kg": 5}, p)["level"] != "INCOMPATIBLE"
    assert pm.score_match({"label": "Huile végétale", "weight_kg": 1}, p)["level"] == "INCOMPATIBLE"


def test_name_alone_cannot_reach_high_score():
    assert pm.score_match({"label": "Savon"}, {"name": "Savon"})["score"] <= 0.5


# ---------------- API ----------------
@pytest.fixture
def api(monkeypatch):
    mock_db = AsyncMongoMockClient()["t"]
    for mod in (sourcing_offers, sourcing_points, business):
        monkeypatch.setattr(mod, "db", mock_db)
    app = FastAPI()
    app.include_router(sourcing_points.router)
    app.include_router(sourcing_offers.router)
    current = {"user": None}

    async def fake_user():
        stored = await mock_db.users.find_one({"_id": ObjectId(current["user"]["id"])}) or {}
        return {**{k: v for k, v in stored.items() if k != "_id"}, **current["user"]}

    app.dependency_overrides[get_current_user] = fake_user

    def login(uid="u1", role="MERCHANT", **extra):
        oid = ObjectId(str(zlib.crc32(uid.encode())).zfill(24))
        run(mock_db.users.update_one({"_id": oid}, {"$setOnInsert": {"role": role}, "$set": extra}, upsert=True))
        current["user"] = {"id": str(oid), "email": f"{uid}@x.io", "role": role}
        return str(oid)

    return TestClient(app), login, mock_db


def seed(mock_db):
    run(mock_db.sale_points.insert_many([
        {"id": "spA", "name": "Boutique A", "kind": "SHOP", "city": "Douala", "country": "Cameroun", "lat": 4.05, "lon": 9.7, "active": True},
        {"id": "spB", "name": "Marché B", "kind": "MARKET", "city": "Douala", "country": "Cameroun", "lat": 4.06, "lon": 9.71, "active": True}]))
    run(mock_db.products.insert_one({"id": "p1", "name": "Riz parfumé sac de 25 kg", "category": "Alimentation",
                                     "status": "ACTIVE", "moderation_status": "APPROVED", "shop_name": "S"}))


OFFER = {"sale_point_id": "spA", "label": "Riz parfumé 25 kg", "unit_price": 18000, "qty_available": 40,
         "category": "Alimentation"}


def dependent(login, uid="dep1"):
    login(uid, sales_profile="DEPENDENT")


def test_offer_requires_profile_and_valid_data(api):
    client, login, mock_db = api
    seed(mock_db)
    login("nobody")
    assert client.post("/api/offers", json=OFFER).status_code == 403
    dependent(login)
    assert client.post("/api/offers", json={**OFFER, "unit_price": 0}).status_code == 400
    assert client.post("/api/offers", json={**OFFER, "qty_available": -1}).status_code == 400
    assert client.post("/api/offers", json={**OFFER, "sale_point_id": "zz"}).status_code == 404
    r = client.post("/api/offers", json=OFFER)
    assert r.status_code == 200 and r.json()["offer"]["currency"] == "XAF"
    assert client.post("/api/offers", json=OFFER).status_code == 409


def test_same_item_in_several_sale_points_with_different_prices(api):
    client, login, mock_db = api
    seed(mock_db)
    dependent(login)
    client.post("/api/offers", json=OFFER)
    client.post("/api/offers", json={**OFFER, "sale_point_id": "spB", "unit_price": 17000})
    rows = client.get("/api/offers?mine=true").json()["offers"]
    assert [o["unit_price"] for o in rows] == [17000, 18000]
    assert rows[0]["sale_point"]["name"] == "Marché B"


def test_price_update_is_logged_append_only_and_owner_only(api):
    client, login, mock_db = api
    seed(mock_db)
    dependent(login)
    oid = client.post("/api/offers", json=OFFER).json()["offer"]["id"]
    assert client.put(f"/api/offers/{oid}", json={"unit_price": 19000}).status_code == 200
    assert [h["price"] for h in client.get(f"/api/offers/{oid}/history").json()["history"]] == [19000, 18000]
    dependent(login, "dep2")
    assert client.put(f"/api/offers/{oid}", json={"unit_price": 1}).status_code == 403
    assert client.get(f"/api/offers/{oid}/history").status_code == 403


def test_matching_flow_suggest_confirm_reject_and_conflict(api):
    client, login, mock_db = api
    seed(mock_db)
    run(mock_db.products.insert_one({"id": "p2", "name": "Riz parfumé sac de 5 kg", "category": "Alimentation",
                                     "status": "ACTIVE", "moderation_status": "APPROVED"}))
    dependent(login)
    oid = client.post("/api/offers", json=OFFER).json()["offer"]["id"]
    sug = client.get(f"/api/offers/{oid}/suggestions").json()["suggestions"]
    assert sug[0]["product"]["id"] == "p1" and sug[0]["level"] == "HIGH"
    assert [s for s in sug if s["product"]["id"] == "p2"][0]["level"] == "INCOMPATIBLE"
    assert client.post(f"/api/offers/{oid}/matches", json={"product_id": "p2", "status": "CONFIRMED"}).status_code == 409
    assert client.post(f"/api/offers/{oid}/matches", json={"product_id": "p1", "status": "CONFIRMED"}).status_code == 200
    assert client.post(f"/api/offers/{oid}/matches", json={"product_id": "p1", "status": "MAYBE"}).status_code == 400
    assert [o["id"] for o in client.get("/api/products/p1/offers").json()["offers"]] == [oid]
    client.post(f"/api/offers/{oid}/matches", json={"product_id": "p2", "status": "REJECTED"})
    assert all(s["product"]["id"] != "p2" for s in client.get(f"/api/offers/{oid}/suggestions").json()["suggestions"])
    assert run(mock_db.product_matches.count_documents({"offer_id": oid})) == 2


def test_changing_label_invalidates_confirmed_matches(api):
    client, login, mock_db = api
    seed(mock_db)
    dependent(login)
    oid = client.post("/api/offers", json=OFFER).json()["offer"]["id"]
    client.post(f"/api/offers/{oid}/matches", json={"product_id": "p1", "status": "CONFIRMED"})
    client.put(f"/api/offers/{oid}", json={"label": "Riz brisé 25 kg"})
    assert client.get("/api/products/p1/offers").json()["offers"] == []


def test_unavailable_offers_excluded_from_product_offers_and_sellers_see_only_own(api):
    client, login, mock_db = api
    seed(mock_db)
    dependent(login)
    oid = client.post("/api/offers", json=OFFER).json()["offer"]["id"]
    client.post(f"/api/offers/{oid}/matches", json={"product_id": "p1", "status": "CONFIRMED"})
    dependent(login, "dep2")
    assert client.get("/api/products/p1/offers").json()["offers"] == []
    assert client.get("/api/offers").json()["offers"] == []
    dependent(login, "dep1")
    client.put(f"/api/offers/{oid}", json={"available": False})
    assert client.get("/api/products/p1/offers").json()["offers"] == []
