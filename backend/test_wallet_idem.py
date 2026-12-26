from mongomock_motor import AsyncMongoMockClient

import business
from test_sourcing_d6 import run


def test_idem_key_prevents_double_debit(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(business, "db", db)
    run(db.wallet_transactions.create_index("idem_key", unique=True, partialFilterExpression={"idem_key": {"$type": "string"}}))
    a = run(business.add_wallet_tx("u", "general", 10, "USD", "WITHDRAWAL", "WITHDRAWN", "x", idem_key="withdrawal-debit:1"))
    b = run(business.add_wallet_tx("u", "general", 10, "USD", "WITHDRAWAL", "WITHDRAWN", "x", idem_key="withdrawal-debit:1"))
    assert a["id"] == b["id"]
    assert run(db.wallet_transactions.count_documents({})) == 1
    run(business.add_wallet_tx("u", "general", 5, "USD", "CREDIT", "AVAILABLE", "no key"))
    run(business.add_wallet_tx("u", "general", 5, "USD", "CREDIT", "AVAILABLE", "no key"))
    assert run(db.wallet_transactions.count_documents({})) == 3
