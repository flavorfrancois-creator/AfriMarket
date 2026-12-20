"""Wallet top-up through the Monity World e-commerce widget.

The widget runs in the buyer's browser, so its result (`monity:result`) is only a CLAIM: it can be forged. The wallet is
credited exclusively on a server-side confirmation: `verify_with_provider` (to plug into Monity World's status check once
its API is documented) or an explicit finance-admin confirmation. Credit goes through `ledger.post` with the key
`topup:<id>` so it can never be applied twice, and a provider transaction id can back only one top-up.
The link code, URL and keys come from the per-country pay API (kind PAYMENT/BOTH, provider MONITY_WORLD, `merchant_id` =
widget link code, `api_url` = origin).
"""
import hashlib
import hmac
import json
import os
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

import admin_alerts
import ledger
from business import audit_log, notify
from db import db, new_id, now_iso, serialize
from messaging import _dec
from payapis import ensure_country_enabled
from rbac import require_module
from security import get_current_user

router = APIRouter(prefix="/api")
DEFAULT_ORIGIN = "https://monityworld.win"
MAX_TOPUP = 100000
TX_RE = re.compile(r"^[A-Za-z0-9_\-.:]{3,80}$")


class TopupReq(BaseModel):
    amount: float = Field(gt=0, lt=MAX_TOPUP)


class ClaimReq(BaseModel):
    status: str
    transaction_id: Optional[str] = None
    reason: Optional[str] = None


async def _monity_api(user: dict) -> dict:
    country = user.get("country") or ""
    rows = await db.pay_apis.find({"active": True, "kind": {"$in": ["PAYMENT", "BOTH"]}, "$or": [
        {"scope": "COUNTRY", "country": country}, {"scope": "GLOBAL", "countries": country}]}).to_list(50)
    api = next((a for a in rows if (a.get("provider") or "").upper() == "MONITY_WORLD" and a.get("merchant_id")), None)
    if not api:
        raise HTTPException(status_code=409, detail="Le rechargement Monity World n'est pas configuré pour votre pays.")
    return api


async def verify_with_provider(topup: dict, api: dict) -> Optional[bool]:
    """Server-side payment check. True = paid, False = failed, None = cannot verify (stays pending admin review).
    Not wired yet: Monity World's status endpoint is not documented."""
    return None


async def credit(topup: dict, actor_id: str, how: str) -> dict:
    """Atomic claim, then idempotent ledger credit (the claim is repaired on retry if we crash in between)."""
    await db.wallet_topups.update_one({"id": topup["id"], "status": {"$in": ["PENDING", "AWAITING_CONFIRMATION"]}},
                                      {"$set": {"status": "CREDITING", "confirmed_by": actor_id, "confirmed_how": how}})
    cur = await db.wallet_topups.find_one({"id": topup["id"]})  # CREDITING = retry after a crash
    if cur["status"] not in ("CREDITING", "CREDITED"):
        raise HTTPException(status_code=409, detail="Rechargement déjà traité.")
    await ledger.post(key=f"topup:{topup['id']}", user_id=topup["user_id"], kind="TOPUP", amount=topup["amount"],
                      currency=topup["currency"], description=f"Rechargement Monity World ({topup['ref']})",
                      ref_id=topup["id"], actor_id=actor_id, detail={"provider_tx": topup.get("provider_tx"), "how": how})
    await db.wallet_topups.update_one({"id": topup["id"]}, {"$set": {"status": "CREDITED", "credited_at": now_iso()}})
    await notify(topup["user_id"], "TOPUP_CREDITED", "Portefeuille rechargé",
                 f"{topup['amount']} {topup['currency']} ajoutés à votre portefeuille.", "/account/wallet")
    return await db.wallet_topups.find_one({"id": topup["id"]})


@router.post("/wallet/topups")
async def create_topup(req: TopupReq, user: dict = Depends(get_current_user)):
    await ensure_country_enabled(user)
    api = await _monity_api(user)
    tid = new_id()
    doc = {"id": tid, "ref": f"TOPUP-{tid[:8].upper()}", "user_id": user["id"], "amount": round(req.amount, 2),
           "currency": user.get("currency") or "USD", "status": "PENDING", "provider": "MONITY_WORLD",
           "api_id": api["id"], "created_at": now_iso()}
    await db.wallet_topups.insert_one(doc)
    return {"topup": serialize(doc), "widget": {
        "origin": (api.get("api_url") or DEFAULT_ORIGIN).rstrip("/"), "link": api["merchant_id"],
        "phone": user.get("phone") or "", "email": user.get("email") or ""}}


@router.post("/wallet/topups/{tid}/result")
async def client_result(tid: str, req: ClaimReq, user: dict = Depends(get_current_user)):
    t = await db.wallet_topups.find_one({"id": tid, "user_id": user["id"]})
    if not t:
        raise HTTPException(status_code=404, detail="Rechargement introuvable")
    if t["status"] not in ("PENDING", "AWAITING_CONFIRMATION"):
        return {"topup": serialize(t)}
    if req.status != "succeeded":
        # an unsigned "failed" claim must not close the top-up: only the signed webhook is authoritative
        await db.wallet_topups.update_one({"id": tid, "status": "PENDING"}, {"$set": {"reason": (req.reason or "")[:200]}})
        return {"topup": serialize(await db.wallet_topups.find_one({"id": tid}))}
    tx = (req.transaction_id or "").strip()
    if not TX_RE.match(tx):
        raise HTTPException(status_code=400, detail="Identifiant de transaction invalide.")
    try:
        await db.wallet_topups.update_one({"id": tid, "status": {"$in": ["PENDING", "AWAITING_CONFIRMATION"]}},
                                          {"$set": {"status": "AWAITING_CONFIRMATION", "provider_tx": tx, "claimed_at": now_iso()}})
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Cette transaction est déjà associée à un autre rechargement.")
    t = await db.wallet_topups.find_one({"id": tid})
    api = await db.pay_apis.find_one({"id": t["api_id"]})
    verdict = await verify_with_provider(t, api) if api else None
    if verdict is True:
        t = await credit(t, user["id"], "PROVIDER_VERIFIED")
    elif verdict is False:
        await db.wallet_topups.update_one({"id": tid}, {"$set": {"status": "FAILED", "closed_at": now_iso()}})
        t = await db.wallet_topups.find_one({"id": tid})
    return {"topup": serialize(t)}


def signature_ok(secret: str, raw: bytes, header: str) -> bool:
    """HMAC-SHA256 (hex) of the raw body with the shop secret key; an optional `sha256=` prefix is accepted."""
    given = (header or "").strip().lower().removeprefix("sha256=")
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return bool(given) and hmac.compare_digest(given, expected)


@router.post("/payments/monity/webhook")
async def monity_webhook(request: Request):
    """Server-to-server notification from Monity World. Trusted only after the signature is verified with the secret
    key of the pay API that created the top-up (one URL serves every country)."""
    raw = await request.body()
    try:
        body = json.loads(raw)
        ref = str(body.get("order_ref") or body.get("ref") or "")
    except (ValueError, AttributeError):
        raise HTTPException(status_code=400, detail="Corps invalide")
    t = await db.wallet_topups.find_one({"ref": ref}) if ref.startswith("TOPUP-") else None
    api = await db.pay_apis.find_one({"id": t["api_id"]}) if t else None
    if not t or not api or not api.get("secret_key_enc"):
        raise HTTPException(status_code=404, detail="Référence inconnue")
    header = request.headers.get(os.environ.get("MONITY_SIGNATURE_HEADER", "X-Monity-Signature"), "")
    if not signature_ok(_dec(api["secret_key_enc"]), raw, header):
        raise HTTPException(status_code=401, detail="Signature invalide")
    if t["status"] in ("CREDITED", "FAILED"):
        return {"ok": True, "status": t["status"]}
    if body.get("status") != "succeeded":
        await db.wallet_topups.update_one({"id": t["id"], "status": {"$in": ["PENDING", "AWAITING_CONFIRMATION"]}},
                                          {"$set": {"status": "FAILED", "reason": str(body.get("reason") or "")[:200], "closed_at": now_iso()}})
        return {"ok": True, "status": "FAILED"}
    tx = str(body.get("transaction_id") or "").strip()
    try:
        amount_ok = abs(float(body.get("amount")) - t["amount"]) < 0.01
    except (TypeError, ValueError):
        amount_ok = False
    if not TX_RE.match(tx) or not amount_ok or str(body.get("currency") or "").upper() != t["currency"].upper():
        await admin_alerts.raise_alert("FINANCIAL_ANOMALY", f"Webhook Monity World incohérent pour {ref} (montant, devise ou transaction).",
                                       ref=ref, dedupe=f"topup-mismatch:{t['id']}")
        raise HTTPException(status_code=422, detail="Montant, devise ou transaction incohérents")
    try:
        await db.wallet_topups.update_one({"id": t["id"], "status": {"$in": ["PENDING", "AWAITING_CONFIRMATION"]}},
                                          {"$set": {"provider_tx": tx, "claimed_at": now_iso(), "status": "AWAITING_CONFIRMATION"}})
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Transaction déjà utilisée")
    out = await credit(await db.wallet_topups.find_one({"id": t["id"]}), "monity-webhook", "WEBHOOK_SIGNED")
    return {"ok": True, "status": out["status"]}


@router.get("/wallet/topups")
async def my_topups(user: dict = Depends(get_current_user)):
    rows = await db.wallet_topups.find({"user_id": user["id"]}).sort("created_at", -1).to_list(50)
    return {"topups": [serialize(r) for r in rows]}


@router.get("/admin/wallet-topups")
async def admin_list(status: Optional[str] = None, user: dict = Depends(require_module("finance"))):
    rows = await db.wallet_topups.find({"status": status} if status else {"status": {"$in": ["PENDING", "AWAITING_CONFIRMATION"]}}).sort("created_at", -1).to_list(200)
    return {"topups": [serialize(r) for r in rows]}


class AdminConfirmReq(BaseModel):
    transaction_id: Optional[str] = None


@router.post("/admin/wallet-topups/{tid}/confirm")
async def admin_confirm(tid: str, req: AdminConfirmReq = AdminConfirmReq(), user: dict = Depends(require_module("finance"))):
    """Recovery path: Monity World sends the webhook only once, so a lost one is settled here after checking the
    transaction in the Monity World back office."""
    t = await db.wallet_topups.find_one({"id": tid})
    if not t:
        raise HTTPException(status_code=404, detail="Rechargement introuvable")
    if t["status"] not in ("PENDING", "AWAITING_CONFIRMATION", "CREDITING"):
        raise HTTPException(status_code=409, detail="Rechargement déjà traité.")
    tx = (req.transaction_id or "").strip() or t.get("provider_tx")
    if not tx or not TX_RE.match(tx):
        raise HTTPException(status_code=400, detail="Identifiant de transaction Monity World requis.")
    if tx != t.get("provider_tx"):
        try:
            await db.wallet_topups.update_one({"id": tid}, {"$set": {"provider_tx": tx}})
        except DuplicateKeyError:
            raise HTTPException(status_code=409, detail="Cette transaction est déjà associée à un autre rechargement.")
        t["provider_tx"] = tx
    out = await credit(t, user["id"], "ADMIN_CONFIRMED")
    await audit_log(user, "TOPUP_CONFIRM", "wallet_topup", tid, None, f"{t['amount']} {t['currency']} tx={t['provider_tx']}")
    return {"topup": serialize(out)}


@router.post("/admin/wallet-topups/{tid}/reject")
async def admin_reject(tid: str, user: dict = Depends(require_module("finance"))):
    res = await db.wallet_topups.update_one({"id": tid, "status": {"$in": ["PENDING", "AWAITING_CONFIRMATION"]}},
                                            {"$set": {"status": "FAILED", "reason": "Rejeté par l'administration", "closed_at": now_iso()}})
    if not res.modified_count:
        raise HTTPException(status_code=409, detail="Rechargement déjà traité.")
    await audit_log(user, "TOPUP_REJECT", "wallet_topup", tid, None, "")
    return {"ok": True}


async def setup_topups():
    await db.wallet_topups.create_index("id", unique=True)
    await db.wallet_topups.create_index("provider_tx", unique=True, partialFilterExpression={"provider_tx": {"$type": "string"}})
    await db.wallet_topups.create_index([("user_id", 1), ("created_at", -1)])
