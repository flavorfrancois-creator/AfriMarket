from test_sourcing_d6 import env, run, start  # noqa: F401
from test_pricing_d4 import CFG_BODY
import pricing_rules as pr


def _setup(db_, with_rate=True):
    run(db_.orders.update_one({"id": "ord1"}, {"$set": {"buyer_currency": "EUR", "fx_rate": 0.0015}}))
    run(db_.pricing_configs.insert_one({**pr.validate_config({**CFG_BODY, "country": "Cameroun"}), "id": "c1", "active": True, "version": 1}))
    if with_rate:
        run(db_.fx_rates.insert_one({"base": "EUR", "quote": "XAF", "rate": 655.957, "source": "BEAC", "as_of": "2026-01-01"}))


# Scenario 9: shop country and client currency differ -> explicit conversion, frozen finance
def test_cross_currency_order_uses_stored_rate_and_freezes_finance(env):
    _, _, db_, _ = env
    _setup(db_)
    so, _items = start(env)
    fin = so["finance"]
    assert so["currency"] == "EUR" and fin["currency"] == "EUR" and not fin["rules_missing"]
    # 25 500 XOF * 0.0015 = 38.25 EUR = 25 090.4 XAF -> 5 % + 500 = 1 754.52 XAF = 2.67 EUR
    assert abs(fin["operation_fee"] - 2.67) < 0.02
    assert fin["config_snapshot"]["currency"] == "XAF"
    assert so["items"][0]["initial_unit_price"] == 15.0
    # a later admin change must not alter the frozen copy
    run(db_.pricing_configs.update_one({"id": "c1"}, {"$set": {"operation.pct": 50}}))
    stored = run(db_.sourcing_orders.find_one({"id": so["id"]}))
    assert abs(stored["finance"]["operation_fee"] - 2.67) < 0.02


def test_missing_exchange_rate_never_mixes_currencies(env):
    _, _, db_, _ = env
    _setup(db_, with_rate=False)
    so, _items = start(env)
    fin = so["finance"]
    assert fin["rules_missing"] and fin["operation_fee"] == 0 and "taux" in (fin["warning"] or "").lower()


def _source_all(client, so, items):
    for iid in items.values():
        assert client.post(f"/api/sourcing-orders/{so['id']}/items/{iid}/purchase").status_code == 200


def test_delivery_cycle_notifies_client_and_blocks_cancellation(env):
    client, login, db_, ids = env
    so, items = start(env)
    assert client.post(f"/api/sourcing-orders/{so['id']}/start-delivery").status_code == 409  # nothing bought yet
    _source_all(client, so, items)
    assert client.post(f"/api/sourcing-orders/{so['id']}/complete-delivery").status_code == 409
    assert client.post(f"/api/sourcing-orders/{so['id']}/start-delivery").json()["status"] == "IN_DELIVERY"
    assert client.post(f"/api/sourcing-orders/{so['id']}/start-delivery").status_code == 409
    assert run(db_.orders.find_one({"id": "ord1"}))["status"] == "EXPEDIEE"
    login(ids["client"])
    r = client.post(f"/api/sourcing-orders-mine/{so['id']}/cancel", json={"expected_refund": 0})
    assert r.status_code == 409
    login(ids["seller"])
    assert client.post(f"/api/sourcing-orders/{so['id']}/complete-delivery").json()["status"] == "DELIVERED"
    assert client.get(f"/api/sourcing-orders/{so['id']}").json()["sourcing_order"]["status"] == "DELIVERED"
    kinds = {n["type"] for n in run(db_.notifications.find({"user_id": ids["client"]}).to_list(50))}
    assert {"DELIVERY_STARTED", "DELIVERED"} <= kinds


def test_delivery_only_for_the_owner_and_not_after_cancellation(env):
    client, login, db_, ids = env
    so, items = start(env)
    _source_all(client, so, items)
    login(ids["other"])
    assert client.post(f"/api/sourcing-orders/{so['id']}/start-delivery").status_code == 404
    login(ids["client"])
    prev = client.get(f"/api/sourcing-orders-mine/{so['id']}/cancellation-preview").json()["preview"]
    assert client.post(f"/api/sourcing-orders-mine/{so['id']}/cancel", json={"expected_refund": prev["refund"]}).status_code == 200
    login(ids["seller"])
    assert client.post(f"/api/sourcing-orders/{so['id']}/start-delivery").status_code == 409


def test_user_lock_serialises_and_recovers_from_expired_lease(env):
    import asyncio
    import ledger
    _, _, db_, _ = env
    order = []

    async def worker(tag):
        async with ledger.user_lock("u1"):
            order.append(f"{tag}-in")
            await asyncio.sleep(0.05)
            order.append(f"{tag}-out")

    async def scenario():
        await asyncio.gather(worker("a"), worker("b"))
        await db_.user_locks.insert_one({"_id": "u2", "owner": "dead", "expires_at": "2000-01-01T00:00:00+00:00"})
        async with ledger.user_lock("u2"):
            return True

    assert run(scenario()) is True
    assert order in (["a-in", "a-out", "b-in", "b-out"], ["b-in", "b-out", "a-in", "a-out"])
    assert run(db_.user_locks.count_documents({})) == 0


def test_stock_is_restored_once_per_cancelled_line(env):
    client, login, db_, ids = env
    run(db_.products.insert_many([{"id": "p1", "stock": 10, "sold": 5}, {"id": "p2", "stock": 3, "sold": 1}, {"id": "p3", "stock": 0, "sold": 3}]))
    so, items = start(env)
    iid = items["Huile 5 l"]
    client.post(f"/api/sourcing-orders/{so['id']}/items/{iid}/unavailable")
    assert client.post(f"/api/sourcing-orders/{so['id']}/items/{iid}/cancel").status_code == 200
    stock = lambda pid: run(db_.products.find_one({"id": pid}))["stock"]  # noqa: E731
    assert stock("p2") == 4
    login(ids["client"])
    prev = client.get(f"/api/sourcing-orders-mine/{so['id']}/cancellation-preview").json()["preview"]
    assert client.post(f"/api/sourcing-orders-mine/{so['id']}/cancel", json={"expected_refund": prev["refund"]}).status_code == 200
    client.post(f"/api/sourcing-orders-mine/{so['id']}/cancel", json={"expected_refund": prev["refund"]})
    assert (stock("p1"), stock("p2"), stock("p3")) == (12, 4, 3)
