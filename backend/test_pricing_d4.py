import os

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_pricing")

import asyncio
import zlib
from datetime import datetime, timezone

import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

import business
import geo
import pricing_admin
import pricing_rules as pr
import sourcing_points
from security import get_current_user


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


CFG_BODY = {
    "currency": "XAF", "base_km_rate": 100, "time_default_coef": 1.0,
    "time_periods": [{"name": "Nuit", "start": "22:00", "end": "05:00", "coef": 1.5}, {"name": "Soirée", "start": "18:00", "end": "22:00", "coef": 1.2}],
    "risk_coefs": {"LOW": 1.0, "MEDIUM": 1.3, "HIGH": 1.8, "EXTREME": 2.5},
    "weight_bands": [{"max_kg": 10, "coef": 1.0}, {"max_kg": 50, "coef": 1.4}],
    "volume_bands": [{"max_m3": 0.1, "coef": 1.0}, {"max_m3": 1, "coef": 1.3}],
    "default_load_coef": 1.1,
    "operation": {"pct": 5, "fixed": 500, "min": 800, "max": 5000},
    "cancellation": {"delivery_fee_pct": 30}, "import_fee_pct": 10,
}
NOON = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
NIGHT = datetime(2026, 1, 5, 23, 30, tzinfo=timezone.utc)


def cfg():
    return pr.validate_config({**CFG_BODY, "country": "Cameroun"})


def seg(a, b, km, kind="SUPPLY"):
    return {"from": list(a), "to": list(b), "km": km, "duration_min": km * 3, "geometry": [list(a), list(b)], "kind": kind}


# ---------------- rules ----------------
def test_travel_fee_formula():
    assert pr.travel_fee(10, 100, 1.2, 1.3, 1.1) == 1716.0


def test_time_periods_including_wrap_past_midnight():
    c = cfg()
    assert pr.time_coefficient(c, NIGHT)[0] == 1.5
    assert pr.time_coefficient(c, datetime(2026, 1, 5, 3, 0, tzinfo=timezone.utc))[0] == 1.5
    assert pr.time_coefficient(c, datetime(2026, 1, 5, 19, 0, tzinfo=timezone.utc))[1] == "Soirée"
    assert pr.time_coefficient(c, NOON) == (1.0, "Défaut")


def test_operation_fee_formula_and_bounds():
    c = cfg()
    assert pr.operation_fee(c, 20000)["fee"] == 1500          # 20000*5% + 500
    assert pr.operation_fee(c, 1000)["fee"] == 800            # raised to the minimum
    assert pr.operation_fee(c, 500000)["fee"] == 5000         # capped
    assert pr.operation_fee(c, 0)["fee"] == 0


@pytest.mark.parametrize("bad", [{"base_km_rate": -1}, {"currency": "FCFA"}, {"operation": {"pct": 150}},
                                 {"operation": {"pct": 5, "min": 10, "max": 5}}, {"time_periods": [{"start": "25:00", "end": "01:00", "coef": 1}]}])
def test_invalid_config_rejected(bad):
    with pytest.raises(ValueError):
        pr.validate_config({**CFG_BODY, "country": "Cameroun", **bad})


# Scenario 10: no weight or dimensions -> default load coefficient
def test_missing_measures_use_default_load_coefficient():
    load = pr.load_coefficient(cfg(), [{"qty": 2}])
    assert load["coef"] == 1.1 and load["defaulted"] is True
    q = pr.quote_delivery(cfg(), [seg((0, 0), (0, 0.1), 10, "DELIVERY")], NOON, [{"qty": 1}], [])
    assert q["delivery_travel_fee"] == pr.travel_fee(10, 100, 1.0, 1.0, 1.1)


def test_load_bands_and_partial_unknown_items():
    c = cfg()
    heavy = pr.load_coefficient(c, [{"qty": 1, "weight_kg": 25, "length_cm": 100, "width_cm": 50, "height_cm": 50}])
    assert heavy["coef"] == round(1.4 * 1.3, 4)  # 25 kg, 0.25 m3
    mixed = pr.load_coefficient(c, [{"qty": 1, "weight_kg": 2}, {"qty": 1}])
    assert mixed["coef"] == 1.1  # unknown item lifts the coefficient to the default


# Scenario 8: zones crossed by the route
ZONE = {"id": "z1", "name": "Quartier X", "level": "HIGH", "shape": "CIRCLE", "points": [[4.0, 9.7]], "radius_m": 500, "active": True, "periods": []}


def test_risk_zone_crossed_by_a_path_applies_its_coefficient():
    c = cfg()
    through = {"geometry": [[4.0, 9.65], [4.0, 9.75]]}  # passes through the circle between its endpoints
    assert pr.segment_risk(c, [ZONE], through["geometry"], NOON)["coef"] == 1.8
    far = [[4.2, 9.65], [4.2, 9.75]]
    assert pr.segment_risk(c, [ZONE], far, NOON)["coef"] == 1.0


def test_zone_override_coefficient_inactive_and_period_rules():
    c = cfg()
    path = [[4.0, 9.65], [4.0, 9.75]]
    assert pr.segment_risk(c, [{**ZONE, "coef": 3.0}], path, NOON)["coef"] == 3.0
    assert pr.segment_risk(c, [{**ZONE, "active": False}], path, NOON)["coef"] == 1.0
    night_only = {**ZONE, "periods": [{"start": "22:00", "end": "05:00"}]}
    assert pr.segment_risk(c, [night_only], path, NOON)["coef"] == 1.0
    assert pr.segment_risk(c, [night_only], path, NIGHT)["coef"] == 1.8


def test_polygon_and_road_zones():
    poly = {"id": "p", "name": "P", "level": "MEDIUM", "shape": "POLYGON", "points": [[0, 0], [0, 1], [1, 1], [1, 0]]}
    assert pr.point_in_zone(0.5, 0.5, poly) and not pr.point_in_zone(2, 2, poly)
    road = {"shape": "POLYLINE", "points": [[0, 0], [0, 1]], "radius_m": 100}
    assert pr.point_in_zone(0.0005, 0.5, road) and not pr.point_in_zone(0.5, 0.5, road)


def test_duplicate_segment_billed_once_and_supply_distinct_from_delivery():
    a, b, c_ = (4.0, 9.0), (4.1, 9.1), (4.2, 9.2)
    segs = [seg(a, b, 10, "SUPPLY"), seg(b, c_, 20, "DELIVERY"), seg(b, a, 10, "DELIVERY")]
    q = pr.quote_delivery(cfg(), segs, NOON, [], [], eligible_amount=20000)
    assert q["supply_travel_fee"] == pr.travel_fee(10, 100, 1, 1, 1.1)
    assert q["delivery_travel_fee"] == pr.travel_fee(20, 100, 1, 1, 1.1)
    assert q["segments"][2]["duplicate"] and q["segments"][2]["fee"] == 0 and q["km_total"] == 30
    assert q["total_fees"] == pr.money(q["delivery_fees"] + 1500)


def test_import_fee_and_snapshot_is_independent_copy():
    q = pr.quote_delivery(cfg(), [seg((0, 0), (0, 1), 5, "DELIVERY")], NOON, [], [], 0, imported_amount=10000)
    assert q["import_fee"] == 1000
    c = cfg()
    snap = pr.snapshot_config(c)
    c["base_km_rate"] = 999
    assert snap["base_km_rate"] == 100


# Scenario 9: currencies
def test_conversion_requires_explicit_rate():
    rate = {"base": "EUR", "quote": "XAF", "rate": 655.957, "source": "BCE", "as_of": "2026-01-01T00:00:00+00:00"}
    assert pr.convert(10, "EUR", "XAF", rate)["amount"] == 6559.57
    assert pr.convert(6559.57, "XAF", "EUR", rate)["amount"] == 10.0
    assert pr.convert(5, "XAF", "XAF", None)["amount"] == 5
    with pytest.raises(ValueError):
        pr.convert(10, "EUR", "XAF", None)
    with pytest.raises(ValueError):
        pr.convert(10, "USD", "XAF", rate)


# ---------------- API ----------------
@pytest.fixture
def api(monkeypatch):
    mock_db = AsyncMongoMockClient()["t"]
    for mod in (pricing_admin, sourcing_points, business):
        monkeypatch.setattr(mod, "db", mock_db)
    app = FastAPI()
    app.include_router(pricing_admin.router)
    current = {"user": None}

    async def fake_user():
        stored = await mock_db.users.find_one({"_id": ObjectId(current["user"]["id"])}) or {}
        return {**{k: v for k, v in stored.items() if k != "_id"}, **current["user"]}

    app.dependency_overrides[get_current_user] = fake_user

    def login(uid, role, **extra):
        oid = ObjectId(str(zlib.crc32(uid.encode())).zfill(24))
        run(mock_db.users.update_one({"_id": oid}, {"$setOnInsert": {"role": role}, "$set": extra}, upsert=True))
        current["user"] = {"id": str(oid), "email": f"{uid}@x.io", "role": role}
        return str(oid)

    return TestClient(app), login, mock_db


def test_config_versioning_and_permissions(api):
    client, login, _ = api
    login("seller", "MERCHANT", sales_profile="DEPENDENT")
    assert client.put("/api/admin/pricing/configs/Cameroun", json=CFG_BODY).status_code == 403
    login("admin", "ADMIN")
    assert client.put("/api/admin/pricing/configs/Cameroun", json={**CFG_BODY, "base_km_rate": -5}).status_code == 400
    assert client.put("/api/admin/pricing/configs/Cameroun", json=CFG_BODY).json()["config"]["version"] == 1
    assert client.put("/api/admin/pricing/configs/Cameroun", json={**CFG_BODY, "base_km_rate": 120}).json()["config"]["version"] == 2
    rows = client.get("/api/admin/pricing/configs?country=Cameroun").json()["configs"]
    assert [(r["version"], r["active"]) for r in rows] == [(2, True), (1, False)]


def test_fx_rates_are_append_only_with_source_and_date(api):
    client, login, mock_db = api
    login("admin", "ADMIN")
    assert client.post("/api/admin/fx-rates", json={"base": "EUR", "quote": "EUR", "rate": 1, "source": "BCE"}).status_code == 400
    assert client.post("/api/admin/fx-rates", json={"base": "EUR", "quote": "XAF", "rate": 0, "source": "BCE"}).status_code == 400
    client.post("/api/admin/fx-rates", json={"base": "EUR", "quote": "XAF", "rate": 650, "source": "BCE", "as_of": "2026-01-01T00:00:00+00:00"})
    client.post("/api/admin/fx-rates", json={"base": "EUR", "quote": "XAF", "rate": 660, "source": "BCE", "as_of": "2026-02-01T00:00:00+00:00"})
    assert run(pricing_admin.convert_amount(1, "EUR", "XAF", "2026-01-15T00:00:00+00:00"))["rate"] == 650
    assert run(pricing_admin.convert_amount(1, "EUR", "XAF"))["rate"] == 660
    with pytest.raises(ValueError):
        run(pricing_admin.convert_amount(1, "EUR", "GHS"))
    assert run(mock_db.fx_rates.count_documents({})) == 2


ZONE_BODY = {"name": "Carrefour X", "kind": "JUNCTION", "shape": "CIRCLE", "points": [[4.0, 9.7]], "radius_m": 300,
             "level": "HIGH", "country": "Cameroun"}


def test_report_flow_never_changes_zones_without_validation(api):
    client, login, mock_db = api
    admin_id = login("admin", "ADMIN")
    login("seller", "MERCHANT", sales_profile="INDEPENDENT")
    r = client.post("/api/risk-reports", json={"description": "Agressions fréquentes le soir", "lat": 4.0, "lon": 9.7, "country": "Cameroun"})
    rid = r.json()["report"]["id"]
    assert run(mock_db.risk_zones.count_documents({})) == 0
    assert run(mock_db.notifications.count_documents({"user_id": admin_id, "type": "RISK_REPORT"})) == 1
    assert client.post(f"/api/admin/risk-reports/{rid}/review", json={"action": "REJECT"}).status_code == 403
    login("admin", "ADMIN")
    assert client.post(f"/api/admin/risk-reports/{rid}/review", json={"action": "VALIDATE"}).status_code == 400
    ok = client.post(f"/api/admin/risk-reports/{rid}/review", json={"action": "MODIFY", "zone": {**ZONE_BODY, "level": "MEDIUM"}})
    assert ok.json()["report"]["status"] == "MODIFIED"
    assert client.post(f"/api/admin/risk-reports/{rid}/review", json={"action": "VALIDATE", "zone": ZONE_BODY}).status_code == 409
    assert run(mock_db.risk_zones.count_documents({"report_id": rid})) == 1


def test_quote_preview_applies_zone_and_snapshots_config(api, monkeypatch):
    client, login, _ = api
    login("admin", "ADMIN")
    client.put("/api/admin/pricing/configs/Cameroun", json=CFG_BODY)
    client.post("/api/admin/risk-zones", json=ZONE_BODY)
    assert client.post("/api/admin/risk-zones", json={**ZONE_BODY, "radius_m": None}).status_code == 400

    async def fake_route(points):
        segs = [{"from": list(points[i]), "to": list(points[i + 1]), "km": 10.0, "duration_min": 20, "estimated": False,
                 "geometry": [list(points[i]), list(points[i + 1])]} for i in range(len(points) - 1)]
        return {"km": 10.0 * len(segs), "duration_min": 20.0 * len(segs), "estimated": False, "segments": segs}

    monkeypatch.setattr(geo, "route", fake_route)
    login("seller", "MERCHANT", sales_profile="DEPENDENT")
    body = {"country": "Cameroun", "points": [{"lat": 4.0, "lon": 9.6}, {"lat": 4.0, "lon": 9.8}, {"lat": 4.3, "lon": 9.9}],
            "eligible_amount": 20000, "when": "2026-01-05T12:00:00+00:00"}
    q = client.post("/api/pricing/quote", json=body).json()
    by_kind = {s["kind"]: s for s in q["segments"]}
    assert by_kind["SUPPLY"]["risk_level"] == "HIGH" and by_kind["DELIVERY"]["risk_level"] is None
    assert by_kind["SUPPLY"]["fee"] == pr.travel_fee(10, 100, 1, 1.8, 1.1)
    assert q["snapshot"]["base_km_rate"] == 100 and q["config_version"] == 1
    assert client.post("/api/pricing/quote", json={**body, "country": "Ghana"}).status_code == 409
