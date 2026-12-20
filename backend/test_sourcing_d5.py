import os

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_search")

import asyncio
import zlib

import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

import business
import geo
import pricing_admin
import sourcing_offers
import sourcing_optimizer as opt
import sourcing_points
import sourcing_search
from security import get_current_user
from test_pricing_d4 import CFG_BODY


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


END = (0.0, 0.21)


def offer(oid, item, sp, price, qty=None, available=True):
    return {"id": oid, "item_id": item, "sale_point_id": sp, "unit_price": price, "qty_available": qty, "available": available}


def solve(items, offers, points, **kw):
    return opt.optimize([{"id": i, "qty": q} for i, q in items], offers, points, END, cost_per_km=kw.pop("cost_per_km", 100), **kw)


# Scenario 1: one product in three shops
def test_single_product_is_ranked_on_overall_cost_not_price_or_distance_alone():
    points = {"A": (0.0, 0.5), "B": (0.0, 0.25), "C": (0.0, 0.21)}
    offers = [offer("oa", "p", "A", 10000), offer("ob", "p", "B", 10500), offer("oc", "p", "C", 12000)]
    res = solve([("p", 1)], offers, points)
    sols = res["solutions"]
    assert len(sols) == 3
    by_tag = {t: s["stops"][0]["sale_point_id"] for s in sols for t in s["tags"]}
    assert by_tag["BEST_OVERALL"] == "B"          # neither cheapest (A) nor nearest (C)
    assert by_tag["CHEAPEST_GOODS"] == "A" and by_tag["SHORTEST_ROUTE"] == "C"
    assert sols[0]["stops"][0]["sale_point_id"] == "B"


# Scenario 2: five products, one shop has everything
ITEMS5 = [("i1", 1), ("i2", 2), ("i3", 1), ("i4", 3), ("i5", 1)]


def five_shop_data():
    points = {"F": (0.0, 0.2), "A": (0.0, 0.7), "B": (0.3, -0.2)}
    offers = [offer(f"f{i}", i, "F", 1100) for i, _ in ITEMS5]
    offers += [offer(f"a{i}", i, "A", 1000) for i in ("i1", "i2", "i3")]
    offers += [offer(f"b{i}", i, "B", 1000) for i in ("i4", "i5")]
    return points, offers


def test_full_coverage_shop_found_and_compared_with_combinations():
    points, offers = five_shop_data()
    sols = solve(ITEMS5, offers, points)["solutions"]
    assert sols[0]["stops"][0]["sale_point_id"] == "F" and len(sols[0]["stops"]) == 1
    assert any(len(s["stops"]) == 2 for s in sols)
    # The cheapest-per-item assignment (A + B) costs less in goods but more overall.
    two = next(s for s in sols if len(s["stops"]) == 2)
    assert two["goods_total"] < sols[0]["goods_total"] and two["total_est"] > sols[0]["total_est"]


# Scenario 3: no single shop has everything
def test_combination_of_shops_when_none_has_all_items():
    points = {"A": (0.0, 0.3), "B": (0.05, 0.25)}
    offers = [offer("a1", "i1", "A", 500), offer("a2", "i2", "A", 700),
              offer("b3", "i3", "B", 400), offer("b4", "i4", "B", 300), offer("b5", "i5", "B", 200)]
    res = solve([(i, 1) for i in ("i1", "i2", "i3", "i4", "i5")], offers, points)
    best = res["solutions"][0]
    assert {s["sale_point_id"] for s in best["stops"]} == {"A", "B"}
    assert sorted(l["item_id"] for s in best["stops"] for l in s["items"]) == ["i1", "i2", "i3", "i4", "i5"]
    assert best["goods_total"] == 2100 and not res["missing_items"]


def test_stock_availability_and_missing_items():
    points = {"A": (0.0, 0.3)}
    offers = [offer("a1", "i1", "A", 500, qty=1), offer("a2", "i2", "A", 700, available=False), offer("a3", "i3", "A", 100, qty=None)]
    res = solve([("i1", 5), ("i2", 1), ("i3", 1)], offers, points)
    assert sorted(res["missing_items"]) == ["i1", "i2"] and res["partial"]
    assert [l["item_id"] for l in res["solutions"][0]["stops"][0]["items"]] == ["i3"]


def test_more_shops_than_max_stops_falls_back_to_greedy():
    points = {f"S{i}": (0.0, 0.2 + i * 0.01) for i in range(4)}
    offers = [offer(f"o{i}", f"i{i}", f"S{i}", 100) for i in range(4)]
    res = solve([(f"i{i}", 1) for i in range(4)], offers, points, max_stops=2)
    assert len(res["solutions"][0]["stops"]) == 4


def test_large_order_stays_bounded():
    n = 40
    points = {f"S{i}": (i * 0.002, 0.2 + i * 0.003) for i in range(30)}
    offers = [offer(f"o{i}-{j}", f"i{i}", f"S{j}", 100 + (i * j) % 17) for i in range(n) for j in range(0, 30, 3)]
    res = solve([(f"i{i}", 1) for i in range(n)], offers, points)
    assert res["solutions"] and res["evaluated"] < 1000


def test_stop_penalty_discourages_extra_shops():
    points, offers = five_shop_data()
    base = solve(ITEMS5, offers, points)["solutions"]
    penalised = solve(ITEMS5, offers, points, stop_penalty=100000)["solutions"]
    assert len(penalised[0]["stops"]) == 1
    assert base[0]["total_est"] <= penalised[0]["total_est"]


# ---------------- API ----------------
@pytest.fixture
def api(monkeypatch):
    mock_db = AsyncMongoMockClient()["t"]
    for mod in (sourcing_search, pricing_admin, sourcing_points, sourcing_offers, business):
        monkeypatch.setattr(mod, "db", mock_db)

    async def fake_route(points):
        segs = [{"from": list(a), "to": list(b), **geo.fallback_leg(a, b)} for a, b in zip(points, points[1:])]
        return {"km": sum(s["km"] for s in segs), "duration_min": 1, "estimated": True, "segments": segs}

    monkeypatch.setattr(geo, "route", fake_route)
    app = FastAPI()
    app.include_router(sourcing_search.router)
    current = {"user": None}

    async def fake_user():
        stored = await mock_db.users.find_one({"_id": ObjectId(current["user"]["id"])}) or {}
        return {**{k: v for k, v in stored.items() if k != "_id"}, **current["user"]}

    app.dependency_overrides[get_current_user] = fake_user

    def login(uid, role="MERCHANT", **extra):
        oid = ObjectId(str(zlib.crc32(uid.encode())).zfill(24))
        run(mock_db.users.update_one({"_id": oid}, {"$setOnInsert": {"role": role}, "$set": extra}, upsert=True))
        current["user"] = {"id": str(oid), "email": f"{uid}@x.io", "role": role}
        return str(oid)

    uid = login("dep1", sales_profile="DEPENDENT")
    cfg = {**CFG_BODY, "country": "Cameroun", "id": "cfg1", "version": 1, "active": True}
    run(mock_db.pricing_configs.insert_one(cfg))
    run(mock_db.sale_points.insert_many([
        {"id": "spA", "name": "Boutique A", "city": "Douala", "country": "Cameroun", "lat": 0.0, "lon": 0.5, "active": True},
        {"id": "spB", "name": "Boutique B", "city": "Douala", "country": "Cameroun", "lat": 0.0, "lon": 0.25, "active": True}]))
    run(mock_db.products.insert_many([{"id": "p1", "name": "Riz 25 kg", "status": "ACTIVE"}, {"id": "p2", "name": "Huile 5 l", "status": "ACTIVE"}]))
    run(mock_db.product_offers.insert_many([
        {"id": "o1", "seller_id": uid, "sale_point_id": "spA", "label": "Riz", "unit_price": 10000, "currency": "XAF", "active": True, "available": True},
        {"id": "o2", "seller_id": uid, "sale_point_id": "spB", "label": "Riz", "unit_price": 10500, "currency": "XAF", "active": True, "available": True},
        {"id": "o3", "seller_id": uid, "sale_point_id": "spB", "label": "Huile", "unit_price": 4000, "currency": "XAF", "active": True, "available": True}]))
    run(mock_db.product_matches.insert_many([
        {"offer_id": "o1", "product_id": "p1", "status": "CONFIRMED"}, {"offer_id": "o2", "product_id": "p1", "status": "CONFIRMED"},
        {"offer_id": "o3", "product_id": "p2", "status": "CONFIRMED"}]))
    return TestClient(app), login, mock_db


BODY = {"country": "Cameroun", "delivery": {"lat": 0.0, "lon": 0.21}, "items": [{"product_id": "p1", "qty": 2}, {"product_id": "p2", "qty": 1}],
        "when": "2026-01-05T12:00:00+00:00"}


def test_search_returns_ranked_solutions_with_full_cost_details(api):
    client, login, _ = api
    r = client.post("/api/sourcing/search", json=BODY)
    assert r.status_code == 200, r.text
    data = r.json()
    best = data["solutions"][0]
    assert [s["sale_point"]["name"] for s in best["stops"]] == ["Boutique B"]  # one shop holds both items
    assert best["goods_total"] == 2 * 10500 + 4000
    assert best["total_cost"] == pytest_round(best["goods_total"] + best["quote"]["total_fees"])
    assert best["quote"]["supply_travel_fee"] >= 0 and best["quote"]["operation"]["fee"] > 0 and "BEST_OVERALL" in best["tags"]
    assert data["partial"] is False and data["currency"] == "XAF"


def pytest_round(v):
    return round(v, 2)


def test_search_requires_dependent_profile_tariffs_and_valid_input(api):
    client, login, mock_db = api
    assert client.post("/api/sourcing/search", json={**BODY, "items": [{"product_id": "p1", "qty": 1}, {"product_id": "p1", "qty": 1}]}).status_code == 400
    assert client.post("/api/sourcing/search", json={**BODY, "country": "Ghana"}).status_code == 409
    assert client.post("/api/sourcing/search", json={**BODY, "items": [{"product_id": "zz", "qty": 1}]}).status_code == 404
    login("indep", sales_profile="INDEPENDENT")
    assert client.post("/api/sourcing/search", json=BODY).status_code == 403


def test_foreign_currency_offer_without_rate_is_ignored_never_mixed(api):
    client, login, mock_db = api
    run(mock_db.product_offers.update_one({"id": "o2"}, {"$set": {"currency": "EUR"}}))
    data = client.post("/api/sourcing/search", json=BODY).json()
    assert any("Aucun taux de change" in w for w in data["warnings"])
    assert data["solutions"][0]["stops"][0]["sale_point"]["name"] == "Boutique A"
    run(mock_db.fx_rates.insert_one({"base": "EUR", "quote": "XAF", "rate": 700, "source": "BCE", "as_of": "2026-01-01T00:00:00+00:00"}))
    again = client.post("/api/sourcing/search", json=BODY).json()
    assert not again["warnings"] or all("Aucun taux" not in w for w in again["warnings"])


def test_plan_saved_idempotently_superseded_and_private(api):
    client, login, mock_db = api
    sid = client.post("/api/sourcing/search", json=BODY).json()["search_id"]
    p1 = client.post("/api/sourcing/plans", json={"search_id": sid, "rank": 1}).json()
    assert p1["created"] and p1["plan"]["status"] == "ACTIVE" and p1["plan"]["config_snapshot"]["base_km_rate"] == 100
    assert client.post("/api/sourcing/plans", json={"search_id": sid, "rank": 1}).json()["created"] is False
    p2 = client.post("/api/sourcing/plans", json={"search_id": sid, "rank": 2, "supersedes": p1["plan"]["id"]})
    assert p2.status_code == 200
    assert client.get(f"/api/sourcing/plans/{p1['plan']['id']}").json()["plan"]["status"] == "SUPERSEDED"
    assert client.post("/api/sourcing/plans", json={"search_id": sid, "rank": 2, "supersedes": p1["plan"]["id"]}).json()["created"] is False
    login("dep2", sales_profile="DEPENDENT")
    assert client.get(f"/api/sourcing/plans/{p1['plan']['id']}").status_code == 404
    assert client.post("/api/sourcing/plans", json={"search_id": sid, "rank": 1}).status_code == 404


def test_plan_refused_when_price_changed_since_search(api):
    client, login, mock_db = api
    sid = client.post("/api/sourcing/search", json=BODY).json()["search_id"]
    run(mock_db.product_offers.update_one({"id": "o2"}, {"$set": {"unit_price": 12000}}))
    assert client.post("/api/sourcing/plans", json={"search_id": sid, "rank": 1}).status_code == 409
    assert run(mock_db.sourcing_plans.count_documents({})) == 0
