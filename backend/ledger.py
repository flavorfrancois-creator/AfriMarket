"""Append-only financial ledger with idempotency keys.

Every money movement of the sourcing flows writes ONE immutable ledger entry (never updated or deleted)
and the matching wallet transaction. The unique `idempotency_key` guarantees that retrying an operation
(double click, network retry, concurrent request) cannot debit or refund twice.
"""
import asyncio
import contextlib
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from pymongo.errors import DuplicateKeyError

from db import db, new_id, now_iso

KINDS = {"TOPUP", "EXTRA_DEBIT", "ITEM_REFUND", "PRICE_DIFF_REFUND", "CANCELLATION_REFUND", "PENALTY", "FEE", "ADJUSTMENT"}
CREDIT_KINDS = {"TOPUP", "ITEM_REFUND", "PRICE_DIFF_REFUND", "CANCELLATION_REFUND"}

LOCK_TTL_S = 30
LOCK_WAIT_S = 15


@contextlib.asynccontextmanager
async def user_lock(user_id: str):
    """Per-user lease lock stored in MongoDB, so balance-check + debit is serialised across server processes.

    The lease expires after LOCK_TTL_S, so a crashed process cannot block a user forever.
    """
    owner = uuid.uuid4().hex
    deadline = asyncio.get_event_loop().time() + LOCK_WAIT_S
    while True:
        now = datetime.now(timezone.utc)
        lease = {"owner": owner, "expires_at": (now + timedelta(seconds=LOCK_TTL_S)).isoformat()}
        taken = await db.user_locks.update_one({"_id": user_id, "expires_at": {"$lt": now.isoformat()}}, {"$set": lease})
        if taken.modified_count:
            break
        try:
            await db.user_locks.insert_one({"_id": user_id, **lease})
            break
        except DuplicateKeyError:
            if asyncio.get_event_loop().time() > deadline:
                raise TimeoutError("Une autre opération financière est en cours pour cet utilisateur.")
            await asyncio.sleep(0.05)
    try:
        yield
    finally:
        await db.user_locks.delete_one({"_id": user_id, "owner": owner})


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
            kind_w, status_w = ("REFUND", "AVAILABLE") if direction == "CREDIT" else ("WITHDRAWAL", "WITHDRAWN")
            try:
                # ledger_id is set at insertion and unique: a replay after a crash can never apply the effect twice.
                await add_wallet_tx(user_id, "general", amount, currency, kind_w, status_w, description, None, order_id,
                                    actor_id, extra={"ledger_id": entry["id"]})
            except DuplicateKeyError:
                pass
        await db.ledger_entries.update_one({"id": entry["id"]}, {"$set": {"wallet_applied": True}})
        entry["wallet_applied"] = True
    return {"entry": entry, "created": created}


async def setup_ledger():
    await db.ledger_entries.create_index("idempotency_key", unique=True)
    await db.ledger_entries.create_index([("user_id", 1), ("created_at", -1)])
    await db.ledger_entries.create_index("order_id")
    await db.wallet_transactions.create_index("idem_key", unique=True, partialFilterExpression={"idem_key": {"$type": "string"}})
    await db.wallet_transactions.create_index("ledger_id", unique=True, partialFilterExpression={"ledger_id": {"$type": "string"}})
