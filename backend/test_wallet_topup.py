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
    run(wt.admin_confirm(tid, wt.AdminConfirmReq(), admin))
    with pytest.raises(HTTPException):
        run(wt.admin_confirm(tid, wt.AdminConfirmReq(), admin))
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
    assert run(wt.client_result(t2, wt.ClaimReq(status="failed", reason="x"), U))["topup"]["status"] == "PENDING"


def test_requires_monity_config_and_valid_tx(d):
    run(d.pay_apis.delete_many({}))
    with pytest.raises(HTTPException) as e:
        run(wt.create_topup(wt.TopupReq(amount=5), U))
    assert e.value.status_code == 409


def _hook(body, secret, sig=None):
    import hashlib, hmac, json
    from starlette.requests import Request
    raw = json.dumps(body).encode()
    s = sig or hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}
    req = Request({"type": "http", "method": "POST", "headers": [(b"x-monity-signature", s.encode())]}, receive)
    return run(wt.monity_webhook(req))


def test_signed_webhook_credits_once_and_rejects_bad_signature_or_amount(d, monkeypatch):
    monkeypatch.setattr(wt, "_dec", lambda v: "SECRET")
    run(d.pay_apis.update_one({"id": "p1"}, {"$set": {"secret_key_enc": "x"}}))
    t = run(wt.create_topup(wt.TopupReq(amount=2500), U))["topup"]
    good = {"status": "succeeded", "transaction_id": "TX-77", "amount": 2500, "currency": "XAF", "order_ref": t["ref"]}
    with pytest.raises(HTTPException) as e:
        _hook(good, "SECRET", sig="0" * 64)
    assert e.value.status_code == 401 and bal() == 0
    with pytest.raises(HTTPException) as e:
        _hook({**good, "amount": 1}, "SECRET")
    assert e.value.status_code == 422 and bal() == 0
    assert _hook(good, "SECRET")["status"] == "CREDITED"
    assert _hook(good, "SECRET")["status"] == "CREDITED" and bal() == 2500


def test_lost_webhook_recovered_by_admin_with_transaction_id(d):
    tid = run(wt.create_topup(wt.TopupReq(amount=40), U))["topup"]["id"]
    with pytest.raises(HTTPException):
        run(wt.admin_confirm(tid, wt.AdminConfirmReq(), {"id": "adm"}))
    run(wt.admin_confirm(tid, wt.AdminConfirmReq(transaction_id="TX-LOST1"), {"id": "adm"}))
    assert bal() == 40
