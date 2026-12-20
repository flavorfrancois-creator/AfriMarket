import os

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_d6")

import asyncio
import zlib

import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

import business
import ledger
import pricing_admin
import sourcing_cancellation
import sourcing_orders as so_mod
import sourcing_points
from security import get_current_user
from sourcing_orders import derive_order_status


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_order_status_is_derived_from_items():
    d = derive_order_status
    assert d(["TO_SOURCE", "TO_SOURCE"], False) == "ACCEPTED"
    assert d(["TO_SOURCE"], True) == "SOURCING_PLANNED"
    assert d(["PURCHASED", "TO_SOURCE"], True) == "SOURCING_IN_PROGRESS"
    assert d(["PURCHASED", "CANCELLED"], True) == "SOURCED"           # a cancelled item does not block the rest
    assert d(["PENDING_PRICE_APPROVAL", "PURCHASED"], True) == "AWAITING_CLIENT_APPROVAL"
    assert d(["AWAITING_FUNDS", "PENDING_PRICE_APPROVAL"], True) == "AWAITING_EXTRA_PAYMENT"
    assert d(["CANCELLED", "CANCELLED"], True) == "CANCELLED"


@pytest.fixture
def env(monkeypatch):
    mock_db = AsyncMongoMockClient()["t"]
    for mod in (so_mod, ledger, business, sourcing_points, pricing_admin, sourcing_cancellation):
        monkeypatch.setattr(mod, "db", mock_db)
    run(ledger.setup_ledger())
    run(so_mod.setup_sourcing_orders())
    app = FastAPI()
    app.include_router(so_mod.router)
    app.include_router(sourcing_cancellation.router)
    cur = {"id": None}

    async def fake_user():
        u = await mock_db.users.find_one({"_id": ObjectId(cur["id"])})
        return {**{k: v for k, v in u.items() if k != "_id"}, "id": cur["id"]}

    app.dependency_overrides[get_current_user] = fake_user

    def mk(uid, role="MERCHANT", **extra):
        oid = ObjectId(str(zlib.crc32(uid.encode())).zfill(24))
        run(mock_db.users.update_one({"_id": oid}, {"$set": {"role": role, "email": f"{uid}@x.io", **extra}}, upsert=True))
        return str(oid)

    def login(uid):
        cur["id"] = uid

    seller = mk("dep", sales_profile="DEPENDENT")
    other = mk("dep2", sales_profile="DEPENDENT")
    client = mk("cli", role="CLIENT")
    run(mock_db.shops.insert_many([{"id": "shop1", "owner_id": seller, "status": "APPROVED", "country": "Cameroun"}, {"id": "shop2", "owner_id": other}]))
    run(mock_db.orders.insert_one({
        "id": "ord1", "ref": "AM-1", "shop_id": "shop1", "customer_id": client, "status": "NOUVELLE", "currency": "XOF",
        "buyer_currency": "XOF", "fx_rate": 1,
        "items": [{"product_id": "p1", "name": "Riz 25 kg", "qty": 2, "unit_price": 10000},
                  {"product_id": "p2", "name": "Huile 5 l", "qty": 1, "unit_price": 4000},
                  {"product_id": "p3", "name": "Lait", "qty": 3, "unit_price": 500}]}))
    run(mock_db.sale_points.insert_many([{"id": "spA", "name": "A"}, {"id": "spB", "name": "B"}]))
    run(mock_db.wallet_transactions.insert_one({"id": "seed", "user_id": client, "wallet": "general", "amount": 50000, "currency": "XOF",
                                                "kind": "CREDIT", "status": "AVAILABLE", "created_at": "2026-01-01"}))
    return TestClient(app), login, mock_db, {"seller": seller, "other": other, "client": client}


def start(env):
    client, login, db_, ids = env
    login(ids["seller"])
    r = client.post("/api/sourcing-orders", json={"order_id": "ord1"})
    assert r.status_code == 200, r.text
    so = r.json()["sourcing_order"]
    return so, {i["name"]: i["id"] for i in so["items"]}


def balance(db_, uid):
    return run(business.wallet_balances(uid))["total_available"]


def test_workspace_creation_is_idempotent_and_owner_only(env):
    client, login, db_, ids = env
    so, items = start(env)
    assert so["status"] == "ACCEPTED" and len(items) == 3 and so["items"][0]["unit_price"] == 10000
    assert client.post("/api/sourcing-orders", json={"order_id": "ord1"}).json()["created"] is False
    assert run(db_.sourcing_orders.count_documents({})) == 1
    login(ids["other"])
    assert client.post("/api/sourcing-orders", json={"order_id": "ord1"}).status_code == 404
    assert client.get(f"/api/sourcing-orders/{so['id']}").status_code == 404
    login(ids["client"])
    assert client.post("/api/sourcing-orders", json={"order_id": "ord1"}).status_code == 403


# Scenario 4: price increase -> only that item waits for client approval
def test_price_increase_puts_only_that_item_on_hold(env):
    client, login, db_, ids = env
    so, items = start(env)
    r = client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Riz 25 kg']}/report-price", json={"observed_unit_price": 11000})
    assert r.json()["result"] == "PENDING_APPROVAL" and r.json()["price_change"]["difference"] == 2000
    detail = client.get(f"/api/sourcing-orders/{so['id']}").json()["sourcing_order"]
    st = {i["name"]: i["status"] for i in detail["items"]}
    assert st == {"Riz 25 kg": "PENDING_PRICE_APPROVAL", "Huile 5 l": "TO_SOURCE", "Lait": "TO_SOURCE"}
    assert client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Huile 5 l']}/purchase").status_code == 200
    assert client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Riz 25 kg']}/purchase").status_code == 409
    login(ids["client"])
    mine = client.get("/api/sourcing-orders-mine").json()["sourcing_orders"][0]
    ch = next(i for i in mine["items"] if i["name"] == "Riz 25 kg")["price_changes"][0]
    assert (ch["old_unit_price"], ch["new_unit_price"], ch["difference"]) == (10000, 11000, 2000)
    assert run(db_.notifications.count_documents({"user_id": ids["client"], "type": "PRICE_CHANGE"})) == 1


def test_accept_debits_only_the_difference_once(env):
    client, login, db_, ids = env
    so, items = start(env)
    ch = client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Riz 25 kg']}/report-price", json={"observed_unit_price": 11000}).json()["price_change"]
    login(ids["client"])
    r = client.post(f"/api/price-changes/{ch['id']}/respond", json={"accept": True})
    assert r.json()["result"] == "ACCEPTED" and balance(db_, ids["client"]) == 48000
    assert client.post(f"/api/price-changes/{ch['id']}/respond", json={"accept": True}).status_code == 409
    assert balance(db_, ids["client"]) == 48000
    item = run(db_.sourcing_items.find_one({"name": "Riz 25 kg"}))
    assert item["status"] == "TO_SOURCE" and item["unit_price"] == 11000 and item["initial_unit_price"] == 10000
    # a retry with the same idempotency key never debits twice
    run(ledger.post(key=f"pricechange:{ch['id']}:debit", user_id=ids["client"], kind="EXTRA_DEBIT", amount=2000, currency="XOF", description="retry"))
    assert balance(db_, ids["client"]) == 48000 and run(db_.ledger_entries.count_documents({})) == 1


def test_insufficient_funds_keeps_item_waiting_then_accepts_after_topup(env):
    client, login, db_, ids = env
    so, items = start(env)
    run(db_.wallet_transactions.update_one({"id": "seed"}, {"$set": {"amount": 1000}}))
    ch = client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Riz 25 kg']}/report-price", json={"observed_unit_price": 11000}).json()["price_change"]
    login(ids["client"])
    r = client.post(f"/api/price-changes/{ch['id']}/respond", json={"accept": True}).json()
    assert r["result"] == "AWAITING_FUNDS" and r["missing"] == 1000 and balance(db_, ids["client"]) == 1000
    assert run(db_.sourcing_items.find_one({"name": "Riz 25 kg"}))["status"] == "AWAITING_FUNDS"
    assert client.get("/api/sourcing-orders-mine").json()["sourcing_orders"][0]["status"] == "AWAITING_EXTRA_PAYMENT"
    run(db_.wallet_transactions.update_one({"id": "seed"}, {"$set": {"amount": 5000}}))
    assert client.post(f"/api/price-changes/{ch['id']}/respond", json={"accept": True}).json()["result"] == "ACCEPTED"
    assert balance(db_, ids["client"]) == 3000


# Scenario 5: refusal refunds that item only, the others stay active
def test_refusal_refunds_only_that_item_and_keeps_others(env):
    client, login, db_, ids = env
    so, items = start(env)
    ch = client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Riz 25 kg']}/report-price", json={"observed_unit_price": 12000}).json()["price_change"]
    login(ids["client"])
    r = client.post(f"/api/price-changes/{ch['id']}/respond", json={"accept": False}).json()
    assert r["result"] == "REFUSED" and r["refunded"] == 20000          # old price x qty, nothing more
    assert balance(db_, ids["client"]) == 70000
    assert client.post(f"/api/price-changes/{ch['id']}/respond", json={"accept": False}).status_code == 409
    assert balance(db_, ids["client"]) == 70000
    st = {i["name"]: i["status"] for i in run(db_.sourcing_items.find({}).to_list(10))}
    assert st == {"Riz 25 kg": "CANCELLED", "Huile 5 l": "TO_SOURCE", "Lait": "TO_SOURCE"}
    entry = run(db_.ledger_entries.find_one({}))
    assert entry["kind"] == "ITEM_REFUND" and entry["direction"] == "CREDIT"
    login(ids["seller"])
    assert client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Huile 5 l']}/purchase").status_code == 200
    assert client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Lait']}/purchase").json()["status"] == "SOURCED"


def test_price_decrease_refunds_difference_automatically(env):
    client, login, db_, ids = env
    so, items = start(env)
    r = client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Lait']}/report-price", json={"observed_unit_price": 400}).json()
    assert r["result"] == "REFUNDED" and balance(db_, ids["client"]) == 50300
    assert run(db_.sourcing_items.find_one({"name": "Lait"}))["unit_price"] == 400


def test_only_the_client_concerned_can_answer(env):
    client, login, db_, ids = env
    so, items = start(env)
    ch = client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Riz 25 kg']}/report-price", json={"observed_unit_price": 11000}).json()["price_change"]
    assert client.post(f"/api/price-changes/{ch['id']}/respond", json={"accept": True}).status_code == 404  # the seller
    login(ids["other"])
    assert client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Riz 25 kg']}/report-price", json={"observed_unit_price": 1}).status_code == 404


# Scenario 6: transfer of the sourcing to a cheaper shop, recorded in the history
def test_transfer_to_another_shop_is_recorded(env):
    client, login, db_, ids = env
    so, items = start(env)
    iid = items["Riz 25 kg"]
    run(db_.product_offers.insert_one({"id": "of1", "seller_id": ids["seller"], "sale_point_id": "spB", "unit_price": 9000, "currency": "XOF",
                                       "active": True, "available": True}))
    base = f"/api/sourcing-orders/{so['id']}/items/{iid}"
    assert client.post(f"{base}/transfer", json={"sale_point_id": "spB", "offer_id": "of1"}).status_code == 400  # match not confirmed
    run(db_.product_matches.insert_one({"offer_id": "of1", "product_id": "p1", "status": "CONFIRMED"}))
    assert client.post(f"{base}/transfer", json={"sale_point_id": "spB", "offer_id": "of1", "reason": "moins cher"}).status_code == 200
    item = run(db_.sourcing_items.find_one({"id": iid}))
    assert item["sale_point_id"] == "spB" and item["offer_id"] == "of1"
    events = client.get(f"/api/sourcing-orders/{so['id']}").json()["events"]
    ev = next(e for e in events if e["kind"] == "SALE_POINT_CHANGED")
    assert ev["detail"]["to"]["sale_point_id"] == "spB" and ev["detail"]["offer_price"] == 9000 and ev["detail"]["reason"] == "moins cher"
    client.post(f"{base}/report-price", json={"observed_unit_price": 11000})
    assert client.post(f"{base}/transfer", json={"sale_point_id": "spA"}).status_code == 409  # not once a price is proposed


def test_unavailable_item_can_be_cancelled_and_refunded_once(env):
    client, login, db_, ids = env
    so, items = start(env)
    base = f"/api/sourcing-orders/{so['id']}/items/{items['Huile 5 l']}"
    assert client.post(f"{base}/cancel").status_code == 409                      # must be unavailable first
    assert client.post(f"{base}/unavailable").status_code == 200
    assert client.post(f"{base}/cancel").status_code == 200
    assert client.post(f"{base}/cancel").status_code == 409
    assert balance(db_, ids["client"]) == 54000
    assert client.get(f"/api/sourcing-orders/{so['id']}").json()["sourcing_order"]["partially_cancelled"] is True
