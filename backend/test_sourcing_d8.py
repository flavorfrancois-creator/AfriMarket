import os

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_d8")

import pytest
from bson import ObjectId

import admin_alerts
import sourcing_admin
from test_sourcing_d6 import balance, env, run, start  # noqa: F401  (shared fixtures)


@pytest.fixture
def adm(env, monkeypatch):
    client, login, db_, ids = env
    for mod in (admin_alerts, sourcing_admin):
        monkeypatch.setattr(mod, "db", db_)
    client.app.include_router(sourcing_admin.router)
    run(admin_alerts.setup_alerts())
    admin = str(ObjectId())
    run(db_.users.insert_one({"_id": ObjectId(admin), "role": "ADMIN", "email": "a@x.io", "status": "ACTIVE"}))
    ids["admin"] = admin
    return env


def test_admin_lists_orders_by_status_and_reads_full_detail(adm):
    client, login, db_, ids = adm
    so, items = start(adm)
    client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Riz 25 kg']}/report-price", json={"observed_unit_price": 11000})
    login(ids["admin"])
    r = client.get("/api/admin/sourcing/orders").json()
    assert r["counts"] == {"AWAITING_CLIENT_APPROVAL": 1} and r["orders"][0]["order_ref"] == "AM-1"
    assert client.get("/api/admin/sourcing/orders?status=SOURCED").json()["orders"] == []
    d = client.get(f"/api/admin/sourcing/orders/{so['id']}").json()
    assert {e["kind"] for e in d["events"]} >= {"ACCEPTED", "PRICE_INCREASE_PROPOSED"} and len(d["sourcing_order"]["items"]) == 3


def test_admin_endpoints_forbidden_to_non_staff(adm):
    client, login, db_, ids = adm
    for uid in (ids["seller"], ids["client"]):
        login(uid)
        assert client.get("/api/admin/sourcing/orders").status_code == 403
        assert client.get("/api/admin/alerts").status_code == 403
        assert client.post("/api/admin/sourcing/reconcile").status_code == 403


def test_unavailable_item_raises_one_alert_and_notifies_admin(adm):
    client, login, db_, ids = adm
    so, items = start(adm)
    client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Lait']}/unavailable")
    login(ids["admin"])
    alerts = client.get("/api/admin/alerts?status=OPEN").json()["alerts"]
    assert [a["kind"] for a in alerts] == ["SOURCING_PROBLEM"]
    assert run(db_.notifications.count_documents({"user_id": ids["admin"], "type": "SOURCING_PROBLEM"})) == 1
    assert client.post(f"/api/admin/alerts/{alerts[0]['id']}/resolve", json={"note": "ok"}).status_code == 200
    assert client.post(f"/api/admin/alerts/{alerts[0]['id']}/resolve", json={}).status_code == 409


def test_dispute_by_participants_only_and_deduplicated(adm):
    client, login, db_, ids = adm
    so, _ = start(adm)
    login(ids["client"])
    assert client.post(f"/api/sourcing-orders/{so['id']}/dispute", json={"reason": "Article non conforme"}).status_code == 200
    assert client.post(f"/api/sourcing-orders/{so['id']}/dispute", json={"reason": "Article non conforme"}).status_code == 409
    login(ids["other"])
    assert client.post(f"/api/sourcing-orders/{so['id']}/dispute", json={"reason": "Je ne suis pas concerné"}).status_code == 404
    login(ids["admin"])
    assert [a["kind"] for a in client.get("/api/admin/alerts").json()["alerts"]] == ["DISPUTE"]


def test_failed_refund_raises_alert_and_reconcile_detects_missing_wallet_effect(adm, monkeypatch):
    import sourcing_cancellation as canc
    client, login, db_, ids = adm
    so, _ = start(adm)
    login(ids["client"])
    pv = client.get(f"/api/sourcing-orders-mine/{so['id']}/cancellation-preview").json()["preview"]

    async def boom(**kw):
        raise RuntimeError("db down")

    real = canc.ledger.post
    monkeypatch.setattr(canc.ledger, "post", boom)
    with pytest.raises(RuntimeError):
        client.post(f"/api/sourcing-orders-mine/{so['id']}/cancel", json={"expected_refund": pv["refund"]})
    monkeypatch.setattr(canc.ledger, "post", real)
    login(ids["admin"])
    assert [a["kind"] for a in client.get("/api/admin/alerts?status=OPEN").json()["alerts"]] == ["REFUND_PROBLEM"]
    assert client.get("/api/admin/sourcing/refunds").json()["pending"][0]["status"] == "REFUND_PENDING"
    assert client.post(f"/api/admin/sourcing-cancellations/{so['id']}/resume").json()["cancellation"]["status"] == "REFUNDED"
    # a ledger entry whose wallet transaction vanished is reported as an anomaly, once
    run(db_.wallet_transactions.delete_many({"ledger_id": {"$exists": True}}))
    assert client.post("/api/admin/sourcing/reconcile").json()["anomalies"] == []  # still within the in-flight grace period
    monkeypatch.setattr("sourcing_admin.GRACE_S", 0)
    first = client.post("/api/admin/sourcing/reconcile").json()["anomalies"]
    assert first and all("sans effet" in a["message"] for a in first)
    client.post("/api/admin/sourcing/reconcile")
    anomalies = [a for a in client.get("/api/admin/alerts?status=OPEN").json()["alerts"] if a["kind"] == "FINANCIAL_ANOMALY"]
    assert len(anomalies) == len(first)


def test_refund_report_totals(adm):
    client, login, db_, ids = adm
    so, items = start(adm)
    client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Lait']}/report-price", json={"observed_unit_price": 400})
    login(ids["admin"])
    r = client.get("/api/admin/sourcing/refunds").json()
    assert r["totals"] == [{"currency": "XOF", "kind": "PRICE_DIFF_REFUND", "amount": 300.0}]
