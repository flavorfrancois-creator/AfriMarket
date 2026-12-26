import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

import companies as co
from test_sourcing_d6 import run


def test_company_totals(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(co, "db", db)
    u = {"id": "a"}
    c = run(co.create_company(co.CompanyReq(name="Acme"), u))
    run(db.shops.insert_one({"id": "s1", "name": "S1"}))
    run(db.orders.insert_many([{"shop_id": "s1", "status": "LIVREE", "subtotal": 10, "currency": "USD"},
                               {"shop_id": "s1", "status": "ANNULEE", "subtotal": 99, "currency": "USD"}]))
    run(co.assign_shop("s1", co.AssignReq(company_id=c["id"]), u))
    out = run(co.list_companies(u))
    assert out[0]["sales_by_currency"] == {"USD": 10.0} and out[0]["shops"][0]["id"] == "s1"
    with pytest.raises(HTTPException):
        run(co.create_company(co.CompanyReq(name="Acme"), u))
    with pytest.raises(HTTPException):
        run(co.assign_shop("s1", co.AssignReq(company_id="nope"), u))
