"""Automatic online exchange-rate synchronisation.

Live USD-based rates (from `fx.get_rates`, the existing online source) are appended to the dated `fx_rates` history as
USD/<currency> pairs, with their source and date. Cross rates are triangulated through USD at conversion time
(`pricing_admin.convert_amount`), so every conversion stays traceable to stored, dated rates.
A rate is written only when it changed or when the last one is older than a day, which keeps the history compact.
"""
import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from fastapi import APIRouter, Depends

import admin_alerts
import fx
from business import audit_log
from db import db, now_iso
from rbac import require_module

router = APIRouter(prefix="/api")
logger = logging.getLogger("fx_sync")

MIN_RELATIVE_CHANGE = 1e-4
REFRESH_AFTER = timedelta(hours=24)
MANUAL_HOLD = timedelta(hours=float(os.environ.get("FX_MANUAL_HOLD_H", "24")))


def _source() -> str:
    return "AUTO:" + (urlparse(os.environ.get("FX_API_URL", "")).hostname or "online")


async def _last_usd_rates() -> dict:
    rows = await db.fx_rates.aggregate([
        {"$match": {"base": "USD"}},
        {"$sort": {"as_of": -1}},
        {"$group": {"_id": "$quote", "rate": {"$first": "$rate"}, "as_of": {"$first": "$as_of"}, "auto": {"$first": "$auto"}}},
    ]).to_list(1000)
    return {r["_id"]: r for r in rows}


async def sync_rates(actor: dict = None) -> dict:
    """One synchronisation run. Never raises: the outcome is stored and failures raise one admin alert."""
    started = datetime.now(timezone.utc)
    state = {"_id": "last", "at": now_iso(), "ok": False, "written": 0, "unchanged": 0, "held": 0, "error": None, "source": _source()}
    try:
        data = await fx.get_rates(force=True)
        as_of = started.isoformat()
        last = await _last_usd_rates()
        docs = []
        for cur, rate in (data.get("rates") or {}).items():
            if cur == "USD" or len(cur) != 3 or not isinstance(rate, (int, float)) or rate <= 0:
                continue
            prev = last.get(cur)
            if prev and not prev.get("auto") and prev["as_of"] > (started - MANUAL_HOLD).isoformat():
                state["held"] += 1  # a recent manual rate set by an admin is respected
                continue
            if prev and prev.get("auto") and abs(rate - prev["rate"]) / prev["rate"] < MIN_RELATIVE_CHANGE \
                    and prev["as_of"] > (started - REFRESH_AFTER).isoformat():
                state["unchanged"] += 1
                continue
            docs.append({"id": f"auto-{cur}-{as_of}", "base": "USD", "quote": cur, "rate": float(rate), "source": _source(),
                         "as_of": as_of, "auto": True, "provider_updated_at": data.get("updated_at"), "created_at": now_iso()})
        if docs:
            await db.fx_rates.insert_many(docs)
        state.update(ok=True, written=len(docs))
    except Exception as e:
        logger.warning("FX synchronisation failed: %s", e)
        state["error"] = str(e)[:300]
        await admin_alerts.raise_alert("FINANCIAL_ANOMALY", f"Synchronisation des taux de change en échec : {state['error']}",
                                       dedupe="fx-sync-failure")
    await db.fx_sync_state.replace_one({"_id": "last"}, state, upsert=True)
    return {k: v for k, v in state.items() if k != "_id"}


async def fx_sync_loop(interval_s: int = 3600):
    await asyncio.sleep(60)
    while True:
        try:
            await sync_rates()
        except Exception:
            logger.exception("FX sync loop error")
        await asyncio.sleep(max(300, interval_s))


@router.post("/admin/fx-rates/sync")
async def sync_now(user: dict = Depends(require_module("finance"))):
    result = await sync_rates(user)
    await audit_log(user, "FX_SYNC", "fx_rate", "auto", None, f"ok={result['ok']} written={result['written']}")
    return result


@router.get("/admin/fx-rates/status")
async def sync_status(user: dict = Depends(require_module("finance"))):
    state = await db.fx_sync_state.find_one({"_id": "last"}) or {}
    state.pop("_id", None)
    return {"status": state or None, "interval_s": int(os.environ.get("FX_SYNC_INTERVAL_S", "3600"))}
