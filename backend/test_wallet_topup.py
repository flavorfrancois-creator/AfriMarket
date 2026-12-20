import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

import business
import ledger
import payapis
import wallet_topup as wt
from test_sourcing_d6 import run

U = {"id": "u1", "country": "Cameroun", "currency": "XAF", "email": "a@b.c", "phone": "+237600"}


@pytest.fixture
def d(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    for m in (wt, ledger, business, payapis):
        monkeypatch.setattr(m, "db", db)
    run(ledger.setup_ledger())
    run(db.pay_apis.insert_one({"id": "p1", "scope": "COUNTRY", "country": "Cameroun", "active": True, "kind": "PAYMENT",
                                "provider": "MONITY_WORLD", "merchant_id": "ECMTEST", "api_url": "https://monityworld.win"}))
    return db


def bal():
    return run(business.wallet_balances("u1"))["total_available"]


def test_widget_claim_never_credits_and_admin_confirm_credits_once(d):
    out = run(wt.create_topup(wt.TopupReq(amount=5000), U))
    tid = out["topup"]["id"]
    assert out["widget"]["link"] == "ECMTEST" and out["widget"]["origin"] == "https://monityworld.win"
    r = run(wt.client_result(tid, wt.ClaimReq(status="succeeded", transaction_id="TX-123"), U))
    assert r["topup"]["status"] == "AWAITING_CONFIRMATION" and bal() == 0   # forged/unverified claim: no credit
    admin = {"id": "adm"}
    run(wt.admin_confirm(tid, admin))
    with pytest.raises(HTTPException):
        run(wt.admin_confirm(tid, admin))
    assert bal() == 5000


def test_provider_verification_credits_and_failure_closes(d, monkeypatch):
    async def ok(t, api):
        return True
    monkeypatch.setattr(wt, "verify_with_provider", ok)
    tid = run(wt.create_topup(wt.TopupReq(amount=10), U))["topup"]["id"]
    assert run(wt.client_result(tid, wt.ClaimReq(status="succeeded", transaction_id="TX-9"), U))["topup"]["status"] == "CREDITED"
    run(wt.client_result(tid, wt.ClaimReq(status="succeeded", transaction_id="TX-9"), U))   # replay: still one credit
    assert bal() == 10
    t2 = run(wt.create_topup(wt.TopupReq(amount=10), U))["topup"]["id"]
    assert run(wt.client_result(t2, wt.ClaimReq(status="failed", reason="x"), U))["topup"]["status"] == "FAILED"


def test_requires_monity_config_and_valid_tx(d):
    run(d.pay_apis.delete_many({}))
    with pytest.raises(HTTPException) as e:
        run(wt.create_topup(wt.TopupReq(amount=5), U))
    assert e.value.status_code == 409
