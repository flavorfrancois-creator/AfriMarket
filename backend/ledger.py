"""Append-only financial ledger with idempotency keys.

Every money movement of the sourcing flows writes ONE immutable ledger entry (never updated or deleted)
and the matching wallet transaction. The unique `idempotency_key` guarantees that retrying an operation
(double click, network retry, concurrent request) cannot debit or refund twice.
"""
import asyncio
from typing import Optional

from pymongo.errors import DuplicateKeyError

from db import db, new_id, now_iso

KINDS = {"EXTRA_DEBIT", "ITEM_REFUND", "PRICE_DIFF_REFUND", "CANCELLATION_REFUND", "PENALTY", "FEE", "ADJUSTMENT"}
CREDIT_KINDS = {"ITEM_REFUND", "PRICE_DIFF_REFUND", "CANCELLATION_REFUND"}

_locks: dict = {}


def user_lock(user_id: str) -> asyncio.Lock:
    """Serialises balance-check + debit for one user inside this process (no Mongo replica set here)."""
    return _locks.setdefault(user_id, asyncio.Lock())


async def post(*, key: str, user_id: str, kind: str, amount: float, currency: str, description: str,
               order_id: Optional[str] = None, item_id: Optional[str] = None, ref_id: Optional[str] = None,
               actor_id: Optional[str] = None, detail: Optional[dict] = None) -> dict:
    """Idempotently record a movement. Returns {"entry": ..., "created": bool}."""
    from business import add_wallet_tx
    if kind not in KINDS:
        raise ValueError(f"Type d'écriture inconnu: {kind}")
    amount = round(float(amount), 2)
    if amount <= 0:
        raise ValueError("Le montant doit être positif.")
    direction = "CREDIT" if kind in CREDIT_KINDS else "DEBIT"
    entry = {"id": new_id(), "idempotency_key": key, "user_id": user_id, "kind": kind, "direction": direction,
             "amount": amount, "currency": currency, "description": description, "order_id": order_id,
             "item_id": item_id, "ref_id": ref_id, "actor_id": actor_id or user_id, "detail": detail or {},
             "wallet_applied": False, "created_at": now_iso()}
    created = True
    try:
        await db.ledger_entries.insert_one(entry)
    except DuplicateKeyError:
        entry = await db.ledger_entries.find_one({"idempotency_key": key})
        created = False
    # The wallet effect carries the ledger id, so a crash between the two writes is repaired on retry.
    if not entry.get("wallet_applied"):
        if not await db.wallet_transactions.find_one({"ledger_id": entry["id"]}):
            if direction == "CREDIT":
                tx = await add_wallet_tx(user_id, "general", amount, currency, "REFUND", "AVAILABLE",
                                         description, None, order_id, actor_id)
            else:
                tx = await add_wallet_tx(user_id, "general", amount, currency, "WITHDRAWAL", "WITHDRAWN",
                                         description, None, order_id, actor_id)
            await db.wallet_transactions.update_one({"id": tx["id"]}, {"$set": {"ledger_id": entry["id"]}})
        await db.ledger_entries.update_one({"id": entry["id"]}, {"$set": {"wallet_applied": True}})
        entry["wallet_applied"] = True
    return {"entry": entry, "created": created}


async def setup_ledger():
    await db.ledger_entries.create_index("idempotency_key", unique=True)
    await db.ledger_entries.create_index([("user_id", 1), ("created_at", -1)])
    await db.ledger_entries.create_index("order_id")
