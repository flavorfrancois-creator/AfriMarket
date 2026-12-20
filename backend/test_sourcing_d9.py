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
