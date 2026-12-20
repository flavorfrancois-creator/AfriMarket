"""Wallet top-up through the Monity World e-commerce widget.

The widget runs in the buyer's browser, so its result (`monity:result`) is only a CLAIM: it can be forged. The wallet is
credited exclusively on a server-side confirmation: `verify_with_provider` (to plug into Monity World's status check once
its API is documented) or an explicit finance-admin confirmation. Credit goes through `ledger.post` with the key
`topup:<id>` so it can never be applied twice, and a provider transaction id can back only one top-up.
The link code, URL and keys come from the per-country pay API (kind PAYMENT/BOTH, provider MONITY_WORLD, `merchant_id` =
widget link code, `api_url` = origin).
"""
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

import ledger
from business import audit_log, notify
from db import db, new_id, now_iso, serialize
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
        await db.wallet_topups.update_one({"id": tid, "status": "PENDING"}, {"$set": {
            "status": "FAILED", "reason": (req.reason or "")[:200], "closed_at": now_iso()}})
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


@router.get("/wallet/topups")
async def my_topups(user: dict = Depends(get_current_user)):
    rows = await db.wallet_topups.find({"user_id": user["id"]}).sort("created_at", -1).to_list(50)
    return {"topups": [serialize(r) for r in rows]}


@router.get("/admin/wallet-topups")
async def admin_list(status: Optional[str] = "AWAITING_CONFIRMATION", user: dict = Depends(require_module("finance"))):
    rows = await db.wallet_topups.find({"status": status} if status else {}).sort("created_at", -1).to_list(200)
    return {"topups": [serialize(r) for r in rows]}


@router.post("/admin/wallet-topups/{tid}/confirm")
async def admin_confirm(tid: str, user: dict = Depends(require_module("finance"))):
    t = await db.wallet_topups.find_one({"id": tid})
    if not t:
        raise HTTPException(status_code=404, detail="Rechargement introuvable")
    if t["status"] not in ("AWAITING_CONFIRMATION", "CREDITING") or not t.get("provider_tx"):
        raise HTTPException(status_code=409, detail="Seul un rechargement avec transaction déclarée peut être confirmé.")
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
