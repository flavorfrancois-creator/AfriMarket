import os

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_d7")

import pytest

import business
import sourcing_cancellation as canc
from test_pricing_d4 import CFG_BODY
from test_sourcing_d6 import balance, env, run, start  # noqa: F401  (shared fixtures)


def setup_rules(db_, **over):
    cfg = {**CFG_BODY, "currency": "XOF", "country": "Cameroun", "id": "cfg1", "version": 1, "active": True,
           "operation": {"pct": 5, "fixed": 500, "min": 0, "max": None}, "cancellation": {"delivery_fee_pct": 30, "keep_operation_fee": True}, **over}
    import pricing_rules
    run(db_.pricing_configs.insert_one(pricing_rules.validate_config(cfg) | {"id": "cfg1", "active": True, "version": 1}))
    run(db_.orders.update_one({"id": "ord1"}, {"$set": {"buyer_shipping": 2000}}))


def test_pure_breakdown_caps_retention_and_ignores_cancelled_items():
    items = [{"status": "TO_SOURCE", "qty": 1, "unit_price": 1000, "initial_unit_price": 1000},
             {"status": "CANCELLED", "qty": 1, "unit_price": 5000, "initial_unit_price": 5000}]
    fin = {"currency": "XOF", "delivery_fee": 2000, "operation_fee": 9000, "config_snapshot": {"cancellation": {"delivery_fee_pct": 50, "keep_operation_fee": True}}}
    b = canc.compute_cancellation(items, fin)
    assert (b["initial_total"], b["goods_to_refund"], b["gross_refundable"]) == (8000, 1000, 3000)
    assert b["delivery_penalty"] == 1000 and b["operation_fee"] == 2000 and b["refund"] == 0   # never negative
    fin["config_snapshot"]["cancellation"]["keep_operation_fee"] = False
    assert canc.compute_cancellation(items, fin)["refund"] == 2000


# Scenario 7: full cancellation after acceptance applies the admin-configured penalties
def test_full_cancellation_applies_configured_penalties_once(env):
    client, login, db_, ids = env
    setup_rules(db_)
    so, items = start(env)
    fin = run(db_.sourcing_orders.find_one({"id": so["id"]}))["finance"]
    assert fin["operation_fee"] == 1775 and not fin["rules_missing"]      # 25500 x 5% + 500, frozen at acceptance
    login(ids["client"])
    pv = client.get(f"/api/sourcing-orders-mine/{so['id']}/cancellation-preview").json()["preview"]
    goods = 2 * 10000 + 4000 + 3 * 500
    assert pv["initial_total"] == goods + 2000 and pv["delivery_penalty"] == 600 and pv["operation_fee"] == fin["operation_fee"]
    assert pv["refund"] == goods + 2000 - 600 - fin["operation_fee"]
    assert client.post(f"/api/sourcing-orders-mine/{so['id']}/cancel", json={"expected_refund": pv["refund"] + 1}).status_code == 409
    assert balance(db_, ids["client"]) == 50000
    r = client.post(f"/api/sourcing-orders-mine/{so['id']}/cancel", json={"expected_refund": pv["refund"]})
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED" and r.json()["cancellation"]["status"] == "REFUNDED"
    assert balance(db_, ids["client"]) == 50000 + pv["refund"]
    again = client.post(f"/api/sourcing-orders-mine/{so['id']}/cancel", json={"expected_refund": pv["refund"]})
    assert again.status_code == 200 and balance(db_, ids["client"]) == 50000 + pv["refund"]
    kinds = sorted(e["kind"] for e in run(db_.ledger_entries.find({}).to_list(10)))
    assert kinds == ["CANCELLATION_REFUND", "FEE", "PENALTY"]
    assert run(db_.orders.find_one({"id": "ord1"}))["status"] == "ANNULEE"
    assert run(db_.notifications.count_documents({"type": "ORDER_CANCELLED"})) == 2


def test_tariff_change_after_acceptance_does_not_change_penalties(env):
    client, login, db_, ids = env
    setup_rules(db_)
    so, _ = start(env)
    run(db_.pricing_configs.update_one({"id": "cfg1"}, {"$set": {"cancellation.delivery_fee_pct": 100, "operation.pct": 90}}))
    login(ids["client"])
    pv = client.get(f"/api/sourcing-orders-mine/{so['id']}/cancellation-preview").json()["preview"]
    assert pv["delivery_penalty_pct"] == 30 and pv["delivery_penalty"] == 600


def test_cancellation_only_refunds_remaining_items_after_partial_refund(env):
    client, login, db_, ids = env
    setup_rules(db_)
    so, items = start(env)
    ch = client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Riz 25 kg']}/report-price", json={"observed_unit_price": 12000}).json()["price_change"]
    login(ids["client"])
    client.post(f"/api/price-changes/{ch['id']}/respond", json={"accept": False})        # rice refunded: +20000
    assert balance(db_, ids["client"]) == 70000
    pv = client.get(f"/api/sourcing-orders-mine/{so['id']}/cancellation-preview").json()["preview"]
    assert pv["goods_to_refund"] == 4000 + 1500
    client.post(f"/api/sourcing-orders-mine/{so['id']}/cancel", json={"expected_refund": pv["refund"]})
    assert balance(db_, ids["client"]) == 70000 + pv["refund"]
    login(ids["seller"])
    assert client.post(f"/api/sourcing-orders/{so['id']}/items/{items['Lait']}/purchase").status_code == 409


def test_interrupted_refund_is_resumed_without_double_credit(env, monkeypatch):
    client, login, db_, ids = env
    setup_rules(db_)
    so, _ = start(env)
    login(ids["client"])
    pv = client.get(f"/api/sourcing-orders-mine/{so['id']}/cancellation-preview").json()["preview"]
    real = canc.ledger.post
    calls = {"n": 0}

    async def flaky(**kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("crash")
        return await real(**kw)

    monkeypatch.setattr(canc.ledger, "post", flaky)
    with pytest.raises(RuntimeError):
        client.post(f"/api/sourcing-orders-mine/{so['id']}/cancel", json={"expected_refund": pv["refund"]})
    monkeypatch.setattr(canc.ledger, "post", real)
    assert run(db_.sourcing_orders.find_one({"id": so["id"]}))["cancellation"]["status"] == "REFUND_PENDING"
    assert client.post(f"/api/sourcing-orders-mine/{so['id']}/cancel", json={"expected_refund": pv["refund"]}).json()["cancellation"]["status"] == "REFUNDED"
    assert balance(db_, ids["client"]) == 50000 + pv["refund"]


def test_cancellation_access_control_and_no_rules_fallback(env):
    client, login, db_, ids = env
    so, _ = start(env)                                    # no pricing config: penalties cannot be invented
    login(ids["other"])
    assert client.get(f"/api/sourcing-orders-mine/{so['id']}/cancellation-preview").status_code == 404
    login(ids["client"])
    pv = client.get(f"/api/sourcing-orders-mine/{so['id']}/cancellation-preview").json()["preview"]
    assert pv["rules_missing"] is True and pv["total_retained"] == 0
    run(db_.orders.update_one({"id": "ord1"}, {"$set": {"status": "EXPEDIEE"}}))
    assert client.post(f"/api/sourcing-orders-mine/{so['id']}/cancel", json={"expected_refund": pv["refund"]}).status_code == 409
