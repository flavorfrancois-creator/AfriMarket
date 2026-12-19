"""LIVE SHOPPING: live video sessions (LiveKit), daily product lists, server-validated auctions,
chat/moderation, reports, notifications, orders (reusing the platform's `orders`/`products`) and admin tools.

Realtime model: clients poll `/live/{id}/poll` (~1 s). All state lives in MongoDB, so it works with several
uvicorn workers. Auction integrity relies on atomic single-document `find_one_and_update` conditions
(MongoDB runs standalone here, so multi-document transactions are not available)."""
import asyncio
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import jwt
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from pymongo import ReturnDocument

import fx
from business import audit_log, notify, process_payment
from db import db, gen_order_ref, gen_tracking, new_id, now_iso
from messaging import send_message
from rbac import get_settings, require_module, resolve_commission_rate
from security import get_current_user, require_roles

router = APIRouter(prefix="/api/live")

LIVEKIT_URL = os.environ.get("LIVEKIT_URL", "")
LIVEKIT_API_KEY = os.environ.get("LIVEKIT_API_KEY", "")
LIVEKIT_API_SECRET = os.environ.get("LIVEKIT_API_SECRET", "")

DEFAULT_LIVE_SETTINGS = {
    "enabled": True,
    "commission_percent": None,        # None => platform/shop/category commission
    "max_live_minutes": 240,
    "max_auction_seconds": 3600,
    "min_auction_seconds": 15,
    "default_payment_deadline_minutes": 60,
    "max_payment_deadline_minutes": 1440,
    "categories": ["Mode", "Électronique", "Beauté", "Maison", "Alimentation", "Autres"],
    "blocked_shops": [],
    "rules": "Toute enchère est ferme et définitive. Le gagnant doit payer dans le délai imparti.",
}


# ---------------- helpers ----------------
def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse(s: str) -> Optional[datetime]:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


async def live_settings() -> dict:
    s = await db.platform_settings.find_one({"_id": "live"}) or {}
    s.pop("_id", None)
    return {**DEFAULT_LIVE_SETTINGS, **s}


async def _next_seq(live_id: str) -> int:
    d = await db.live_counters.find_one_and_update({"_id": live_id}, {"$inc": {"seq": 1}}, upsert=True,
                                                   return_document=ReturnDocument.AFTER)
    return d["seq"]


async def _event(live_id: str, kind: str, data: dict):
    await db.live_events.insert_one({"id": new_id(), "live_id": live_id, "seq": await _next_seq(live_id),
                                     "kind": kind, "data": data, "at": now_iso()})


_last_action: dict = {}


def _throttle(key: str, seconds: float):
    t = time.monotonic()
    if t - _last_action.get(key, 0) < seconds:
        raise HTTPException(status_code=429, detail="Trop de requêtes, patientez un instant")
    _last_action[key] = t
    if len(_last_action) > 20000:
        for k in list(_last_action)[:10000]:
            _last_action.pop(k, None)


async def _optional_user(request: Request) -> Optional[dict]:
    try:
        return await get_current_user(request)
    except HTTPException:
        return None


async def _my_shop(user: dict, shop_id: str) -> dict:
    shop = await db.shops.find_one({"id": shop_id})
    if not shop or shop.get("owner_id") != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé à cette boutique")
    return shop


async def _check_shop_can_live(shop: dict):
    s = await live_settings()
    if not s["enabled"]:
        raise HTTPException(status_code=403, detail="Le Live Shopping est désactivé")
    if shop.get("status") != "APPROVED" or shop.get("suspended"):
        raise HTTPException(status_code=403, detail="Boutique non validée ou suspendue")
    if shop["id"] in s["blocked_shops"]:
        raise HTTPException(status_code=403, detail="Cette boutique n'est pas autorisée à diffuser en direct")


async def _live_or_404(live_id: str) -> dict:
    live = await db.live_sessions.find_one({"id": live_id}, {"_id": 0})
    if not live:
        raise HTTPException(status_code=404, detail="Live introuvable")
    return live


async def _is_moderator(live_id: str, user_id: str) -> bool:
    return bool(await db.live_moderators.find_one({"live_id": live_id, "user_id": user_id}))


async def _owner_live(user: dict, live_id: str) -> dict:
    live = await _live_or_404(live_id)
    await _my_shop(user, live["shop_id"])
    return live


def _alias(user: dict) -> str:
    n = (user.get("name") or "Client").strip().split(" ")
    return (n[0][:12] + (" " + n[1][0] + "." if len(n) > 1 and n[1] else "")) or "Client"


async def livekit_cfg() -> dict:
    d = await db.platform_settings.find_one({"_id": "livekit"}) or {}
    return {"url": (d.get("url") or LIVEKIT_URL or "").strip(), "key": (d.get("api_key") or LIVEKIT_API_KEY or "").strip(),
            "secret": (d.get("api_secret") or LIVEKIT_API_SECRET or "").strip()}


def _tok(identity: str, name: str, room: str, publish: bool, cfg: dict) -> str:
    LIVEKIT_API_KEY, LIVEKIT_API_SECRET, LIVEKIT_URL = cfg["key"], cfg["secret"], cfg["url"]
    if not (LIVEKIT_API_KEY and LIVEKIT_API_SECRET and LIVEKIT_URL):
        raise HTTPException(status_code=503, detail="Service vidéo non configuré (LIVEKIT_URL / LIVEKIT_API_KEY / LIVEKIT_API_SECRET)")
    now = int(time.time())
    grant = {"roomJoin": True, "room": room, "canSubscribe": True, "canPublish": publish,
             "canPublishData": publish}
    return jwt.encode({"iss": LIVEKIT_API_KEY, "sub": identity, "name": name, "nbf": now - 5,
                       "exp": now + 4 * 3600, "video": grant}, LIVEKIT_API_SECRET, algorithm="HS256")


def _increment(price: float, base: float, tiers: list) -> float:
    inc = base
    for t in sorted(tiers or [], key=lambda x: float(x.get("from", 0))):
        if price >= float(t.get("from", 0)):
            inc = float(t.get("increment", inc))
    return max(inc, 0.01)


# ---------------- models ----------------
class LiveIn(BaseModel):
    title: str = Field(min_length=3, max_length=120)
    description: str = Field("", max_length=2000)
    cover: str = ""
    category: str = ""
    scheduled_at: Optional[str] = None
    item_ids: List[str] = []
    sale_mode: str = "MIXED"            # DIRECT / AUCTION / MIXED
    visibility: str = "PUBLIC"          # PUBLIC / UNLISTED
    payment_deadline_minutes: Optional[int] = None
    quality: str = "auto"               # auto / 720p / 480p


class ItemIn(BaseModel):
    date: str
    product_id: Optional[str] = None    # vide = article libre (hors boutique en ligne)
    currency: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    image: Optional[str] = None
    images: List[str] = []
    price: Optional[float] = None
    qty: int = Field(1, ge=1)
    sale_type: str = "DIRECT"           # DIRECT / AUCTION
    start_price: Optional[float] = None
    reserve_price: Optional[float] = None
    increment: Optional[float] = None
    tiers: List[dict] = []
    duration_seconds: int = 120
    extension_seconds: int = 20
    buy_now_price: Optional[float] = None
    order: Optional[int] = None
    active: bool = True
    available_from: Optional[str] = None
    available_to: Optional[str] = None


class ItemPatch(BaseModel):
    currency: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    image: Optional[str] = None
    images: Optional[List[str]] = None
    price: Optional[float] = None
    qty: Optional[int] = Field(None, ge=0)
    sale_type: Optional[str] = None
    start_price: Optional[float] = None
    reserve_price: Optional[float] = None
    increment: Optional[float] = None
    tiers: Optional[List[dict]] = None
    duration_seconds: Optional[int] = None
    extension_seconds: Optional[int] = None
    buy_now_price: Optional[float] = None
    order: Optional[int] = None
    active: Optional[bool] = None
    available_from: Optional[str] = None
    available_to: Optional[str] = None


class AuctionStartReq(BaseModel):
    item_id: str
    start_price: Optional[float] = None
    reserve_price: Optional[float] = None
    increment: Optional[float] = None
    duration_seconds: Optional[int] = None
    extension_seconds: Optional[int] = None
    buy_now_price: Optional[float] = None


class BidReq(BaseModel):
    amount: Optional[float] = Field(None, gt=0)   # vide = bouton « + » : montant minimum suivant


class ChatReq(BaseModel):
    text: str = Field(min_length=1, max_length=300)


class PayReq(BaseModel):
    address: str = Field(min_length=3, max_length=300)
    payment_method: str = "MOBILE_MONEY"


class ReportReq(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    target_type: str = "LIVE"           # LIVE / MESSAGE / USER / AUCTION
    target_id: Optional[str] = None


# ---------------- items / snapshot ----------------
def _item_available(it: dict) -> bool:
    n = now_iso()
    if it.get("available_from") and it["available_from"] > n:
        return False
    if it.get("available_to") and it["available_to"] < n:
        return False
    return bool(it.get("active", True))


def _pub_item(it: dict, auction: Optional[dict]) -> dict:
    state = "AVAILABLE"
    if it.get("qty", 0) <= 0:
        state = "SOLD"
    elif not _item_available(it):
        state = "UNAVAILABLE"
    if auction and auction["status"] == "RUNNING":
        state = "AUCTION_RUNNING"
    return {
        "id": it["id"], "product_id": it["product_id"], "name": it["name"], "image": it.get("image", ""),
        "images": it.get("images") or [], "description": it.get("description", ""), "price": it.get("price"),
        "qty": it.get("qty", 0), "sale_type": it["sale_type"], "start_price": it.get("start_price"),
        "current_price": auction["current_price"] if auction and auction["status"] == "RUNNING" else None,
        "buy_now_price": it.get("buy_now_price"), "currency": it.get("currency"), "state": state,
        "auction_id": auction["id"] if auction and auction["status"] == "RUNNING" else None,
    }


def _pub_auction(a: dict, viewer_id: Optional[str]) -> dict:
    return {
        "id": a["id"], "item_id": a["item_id"], "status": a["status"], "name": a["name"], "image": a.get("image", ""),
        "description": a.get("description", ""), "start_price": a["start_price"], "current_price": a["current_price"],
        "min_next": a["min_next"], "ends_at": a["ends_at"], "bid_count": a["bid_count"],
        "bidders": len(a.get("bidder_ids", [])), "last_bidder": a.get("last_bidder_alias"),
        "buy_now_price": a.get("buy_now_price"), "currency": a["currency"],
        "reserve_met": (a.get("reserve_price") is None) or a["current_price"] >= a["reserve_price"],
        "has_reserve": a.get("reserve_price") is not None,
        "winner": a.get("winner_alias"), "result": a.get("result"),
        "you_lead": bool(viewer_id and a.get("last_bidder_id") == viewer_id),
        "you_in": bool(viewer_id and viewer_id in a.get("bidder_ids", [])),
        "you_withdrawn": bool(viewer_id and viewer_id in a.get("withdrawn_ids", [])),
        "you_won": bool(viewer_id and a.get("winner_id") == viewer_id),
        "order_id": a.get("order_id") if viewer_id and a.get("winner_id") == viewer_id else None,
    }


async def _live_items(live: dict) -> list:
    ids = live.get("item_ids") or []
    if ids:
        items = await db.live_items.find({"id": {"$in": ids}, "shop_id": live["shop_id"]}, {"_id": 0}).to_list(200)
        by = {i["id"]: i for i in items}
        items = [by[i] for i in ids if i in by]
    else:
        day = (live.get("scheduled_at") or live.get("started_at") or now_iso())[:10]
        items = await db.live_items.find({"shop_id": live["shop_id"], "date": day, "active": True},
                                         {"_id": 0}).sort("order", 1).to_list(200)
    return [i for i in items if i.get("active", True)]


# ---------------- LiveKit / config ----------------
@router.get("/config")
async def live_config():
    s = await live_settings()
    c = await livekit_cfg()
    return {"video_configured": bool(c["url"] and c["key"] and c["secret"]), "livekit_url": c["url"],
            "categories": s["categories"], "rules": s["rules"], "enabled": s["enabled"],
            "max_payment_deadline_minutes": s["max_payment_deadline_minutes"],
            "default_payment_deadline_minutes": s["default_payment_deadline_minutes"]}


@router.get("/{live_id}/token")
async def viewer_token(live_id: str, request: Request, vid: str = Query("", max_length=64)):
    live = await _live_or_404(live_id)
    if live["status"] != "LIVE":
        raise HTTPException(status_code=409, detail="Ce live n'est pas en direct")
    user = await _optional_user(request)
    if user:
        identity, name = f"u-{user['id']}", _alias(user)
    else:
        identity, name = f"v-{re.sub(r'[^a-zA-Z0-9]', '', vid)[:40] or new_id()[:12]}", "Visiteur"
    c = await livekit_cfg()
    return {"token": _tok(identity, name, live["room"], False, c), "url": c["url"]}


@router.post("/m/lives/{live_id}/publisher-token")
async def publisher_token(live_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    live = await _owner_live(user, live_id)
    if live["status"] not in ("LIVE", "SCHEDULED", "DRAFT"):
        raise HTTPException(status_code=409, detail="Live terminé ou suspendu")
    c = await livekit_cfg()
    return {"token": _tok(f"host-{user['id']}", user.get("name") or "Commerçant", live["room"], True, c), "url": c["url"]}


# ---------------- public listing ----------------
def _card(l: dict, shop: Optional[dict], viewers: int = 0, items: int = 0) -> dict:
    return {"id": l["id"], "title": l["title"], "description": l.get("description", ""), "cover": l.get("cover", ""),
            "category": l.get("category", ""), "status": l["status"], "scheduled_at": l.get("scheduled_at"),
            "started_at": l.get("started_at"), "shop_id": l["shop_id"], "sale_mode": l.get("sale_mode"),
            "shop_name": (shop or {}).get("name", ""), "shop_logo": (shop or {}).get("logo", ""),
            "merchant_name": l.get("merchant_name", ""), "viewers": viewers, "products": items,
            "reminders": l.get("reminders", 0)}


async def _viewers(live_id: str) -> int:
    return await db.live_viewers.count_documents({"live_id": live_id, "last_seen": {"$gt": _iso(_now() - timedelta(seconds=25))}})


@router.get("/home")
async def live_home(request: Request):
    user = await _optional_user(request)
    shops = {}

    async def shop_of(sid):
        if sid not in shops:
            shops[sid] = await db.shops.find_one({"id": sid}, {"_id": 0, "name": 1, "logo": 1, "id": 1})
        return shops[sid]

    live, sched = [], []
    for l in await db.live_sessions.find({"status": "LIVE", "visibility": "PUBLIC"}, {"_id": 0}).sort("started_at", -1).to_list(60):
        live.append(_card(l, await shop_of(l["shop_id"]), await _viewers(l["id"]), len(await _live_items(l))))
    mine = set()
    if user:
        mine = {r["live_id"] async for r in db.live_reminders.find({"user_id": user["id"]}, {"live_id": 1})}
    for l in await db.live_sessions.find({"status": "SCHEDULED", "visibility": "PUBLIC", "scheduled_at": {"$gt": _iso(_now() - timedelta(hours=2))}},
                                         {"_id": 0}).sort("scheduled_at", 1).to_list(60):
        c = _card(l, await shop_of(l["shop_id"]), 0, len(l.get("item_ids") or []))
        c["reminded"] = l["id"] in mine
        sched.append(c)
    pipe = [{"$match": {"status": "ENDED"}},
            {"$group": {"_id": "$shop_id", "lives": {"$sum": 1}, "viewers": {"$sum": "$total_viewers"},
                        "sold": {"$sum": "$sold_count"}}},
            {"$sort": {"sold": -1, "lives": -1}}, {"$limit": 12}]
    popular = []
    for g in await db.live_sessions.aggregate(pipe).to_list(12):
        sh = await shop_of(g["_id"])
        if sh:
            rating = None
            popular.append({"shop_id": g["_id"], "shop_name": sh["name"], "shop_logo": sh.get("logo", ""),
                            "lives": g["lives"], "viewers": g["viewers"], "sold": g["sold"], "rating": rating})
    return {"live": live, "scheduled": sched, "popular": popular}


@router.post("/{live_id}/remind")
async def toggle_reminder(live_id: str, user: dict = Depends(get_current_user)):
    live = await _live_or_404(live_id)
    r = await db.live_reminders.find_one({"live_id": live_id, "user_id": user["id"]})
    if r:
        await db.live_reminders.delete_one({"_id": r["_id"]})
        await db.live_sessions.update_one({"id": live_id}, {"$inc": {"reminders": -1}})
        return {"reminded": False}
    await db.live_reminders.insert_one({"live_id": live_id, "shop_id": live["shop_id"], "user_id": user["id"], "at": now_iso()})
    await db.live_sessions.update_one({"id": live_id}, {"$inc": {"reminders": 1}})
    return {"reminded": True}


# ---------------- room: state + poll ----------------
async def _snapshot(live: dict, viewer_id: Optional[str]) -> dict:
    items = await _live_items(live)
    running = await db.live_auctions.find({"live_id": live["id"], "status": "RUNNING"}, {"_id": 0}).to_list(30)
    by_item = {a["item_id"]: a for a in running}
    last = await db.live_auctions.find_one({"live_id": live["id"], "status": {"$in": ["ENDED", "UNSOLD"]}}, {"_id": 0},
                                           sort=[("closed_at", -1)])
    cur = running[0] if running else None
    viewers = await _viewers(live["id"])
    if viewers > live.get("peak_viewers", 0):
        await db.live_sessions.update_one({"id": live["id"]}, {"$max": {"peak_viewers": viewers}})
    auto = None
    if live.get("mode") == "AUTO":
        from live_auto_engine import public_state
        auto = await public_state(live, running)
        cur = next((a for a in running if a["item_id"] == auto.get("current_item_id")), cur)
    return {"status": live["status"], "viewers": viewers, "featured_item_id": live.get("featured_item_id"),
            "items": [_pub_item(i, by_item.get(i["id"])) for i in items],
            "auction": _pub_auction(cur, viewer_id) if cur else None,
            "auctions": [_pub_auction(a, viewer_id) for a in running] if auto else None, "auto": auto,
            "last_result": _pub_auction(last, viewer_id) if last and not cur and last.get("closed_at", "") > _iso(_now() - timedelta(seconds=30)) else None,
            "server_time": now_iso()}


@router.get("/{live_id}")
async def live_detail(live_id: str, request: Request):
    live = await _live_or_404(live_id)
    user = await _optional_user(request)
    shop = await db.shops.find_one({"id": live["shop_id"]}, {"_id": 0, "name": 1, "logo": 1, "currency": 1, "currency_symbol": 1})
    uid = user["id"] if user else None
    seq = (await db.live_counters.find_one({"_id": live_id}) or {}).get("seq", 0)
    recent = await db.live_chat.find({"live_id": live_id, "deleted": {"$ne": True}}, {"_id": 0}).sort("seq", -1).to_list(40)
    return {"live": _card(live, shop), "shop": shop, "quality": live.get("quality", "auto"), "seq": seq,
            "chat": list(reversed(recent)), "state": await _snapshot(live, uid),
            "is_owner": bool(user and live["owner_id"] == uid),
            "is_moderator": bool(uid and await _is_moderator(live_id, uid)),
            "blocked": bool(uid and await db.live_blocked.find_one({"live_id": live_id, "user_id": uid})),
            "rules": (await live_settings())["rules"]}


@router.get("/{live_id}/poll")
async def live_poll(live_id: str, request: Request, since: int = 0, vid: str = Query("", max_length=64)):
    live = await _live_or_404(live_id)
    user = await _optional_user(request)
    key = user["id"] if user else re.sub(r"[^a-zA-Z0-9]", "", vid)[:40]
    if key and live["status"] == "LIVE":
        res = await db.live_viewers.update_one({"live_id": live_id, "key": key},
                                               {"$set": {"last_seen": now_iso(), "user_id": user["id"] if user else None},
                                                "$setOnInsert": {"first_seen": now_iso()}}, upsert=True)
        if res.upserted_id:
            await db.live_sessions.update_one({"id": live_id}, {"$inc": {"total_viewers": 1}})
            if user and live.get("viewer_notified", 0) < 20 and user["id"] != live["owner_id"]:
                await db.live_sessions.update_one({"id": live_id}, {"$inc": {"viewer_notified": 1}})
                await notify(live["owner_id"], "LIVE", "Nouveau spectateur", f"{_alias(user)} a rejoint votre live.",
                             f"/merchant/lives/{live_id}/control")
    chat = await db.live_chat.find({"live_id": live_id, "seq": {"$gt": since}}, {"_id": 0}).sort("seq", 1).to_list(100)
    seq = max([since] + [m["seq"] for m in chat])
    return {"seq": seq, "chat": chat, "state": await _snapshot(live, user["id"] if user else None)}


# ---------------- chat & moderation ----------------
@router.post("/{live_id}/chat")
async def post_chat(live_id: str, req: ChatReq, user: dict = Depends(get_current_user)):
    live = await _live_or_404(live_id)
    if live["status"] != "LIVE":
        raise HTTPException(status_code=409, detail="Le live n'est pas en direct")
    if await db.live_blocked.find_one({"live_id": live_id, "user_id": user["id"]}):
        raise HTTPException(status_code=403, detail="Vous avez été bloqué de ce chat")
    _throttle(f"chat:{user['id']}", 1.0)
    text = re.sub(r"\s+", " ", req.text).strip()[:300]
    if not text:
        raise HTTPException(status_code=400, detail="Message vide")
    role = "HOST" if user["id"] == live["owner_id"] else ("MOD" if await _is_moderator(live_id, user["id"]) else "")
    msg = {"id": new_id(), "live_id": live_id, "seq": await _next_seq(live_id), "user_id": user["id"],
           "alias": _alias(user), "role": role, "text": text, "deleted": False, "at": now_iso()}
    await db.live_chat.insert_one(dict(msg))
    if "?" in text and not role and live.get("question_notified", 0) < 30:
        await db.live_sessions.update_one({"id": live_id}, {"$inc": {"question_notified": 1}})
        await notify(live["owner_id"], "LIVE", "Question d'un spectateur", f"{msg['alias']} : {text[:80]}",
                     f"/merchant/lives/{live_id}/control")
    msg.pop("_id", None)
    return msg


async def _can_moderate(user: dict, live: dict) -> bool:
    return user["id"] == live["owner_id"] or await _is_moderator(live["id"], user["id"]) or user.get("role") in ("ADMIN", "SUPER_ADMIN")


@router.delete("/{live_id}/chat/{msg_id}")
async def delete_chat(live_id: str, msg_id: str, user: dict = Depends(get_current_user)):
    live = await _live_or_404(live_id)
    if not await _can_moderate(user, live):
        raise HTTPException(status_code=403, detail="Accès refusé")
    r = await db.live_chat.update_one({"id": msg_id, "live_id": live_id},
                                      {"$set": {"deleted": True, "text": "", "seq": await _next_seq(live_id)}})
    return {"ok": bool(r.matched_count)}


class UserRef(BaseModel):
    user_id: str


@router.post("/{live_id}/block")
async def block_user(live_id: str, req: UserRef, user: dict = Depends(get_current_user)):
    live = await _live_or_404(live_id)
    if not await _can_moderate(user, live):
        raise HTTPException(status_code=403, detail="Accès refusé")
    if req.user_id == live["owner_id"]:
        raise HTTPException(status_code=400, detail="Impossible de bloquer le commerçant")
    await db.live_blocked.update_one({"live_id": live_id, "user_id": req.user_id},
                                     {"$set": {"by": user["id"], "at": now_iso()}}, upsert=True)
    return {"ok": True}


@router.post("/m/lives/{live_id}/moderators")
async def add_moderator(live_id: str, req: UserRef, user: dict = Depends(require_roles("MERCHANT"))):
    await _owner_live(user, live_id)
    try:
        u = await db.users.find_one({"_id": ObjectId(req.user_id)})
    except Exception:
        u = None
    if not u:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable")
    await db.live_moderators.update_one({"live_id": live_id, "user_id": req.user_id},
                                        {"$set": {"name": u.get("name", ""), "at": now_iso()}}, upsert=True)
    return {"ok": True}


@router.delete("/m/lives/{live_id}/moderators/{user_id}")
async def remove_moderator(live_id: str, user_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _owner_live(user, live_id)
    await db.live_moderators.delete_one({"live_id": live_id, "user_id": user_id})
    return {"ok": True}


@router.get("/m/lives/{live_id}/moderators")
async def list_moderators(live_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _owner_live(user, live_id)
    return await db.live_moderators.find({"live_id": live_id}, {"_id": 0}).to_list(50)


@router.get("/m/lives/{live_id}/chatters")
async def chatters(live_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _owner_live(user, live_id)
    rows = await db.live_chat.aggregate([{"$match": {"live_id": live_id, "role": ""}},
                                         {"$group": {"_id": "$user_id", "alias": {"$last": "$alias"}}}, {"$limit": 50}]).to_list(50)
    return [{"user_id": r["_id"], "alias": r["alias"]} for r in rows]


@router.post("/{live_id}/report")
async def report_live(live_id: str, req: ReportReq, user: dict = Depends(get_current_user)):
    live = await _live_or_404(live_id)
    _throttle(f"rep:{user['id']}", 5)
    await db.live_reports.insert_one({"id": new_id(), "live_id": live_id, "shop_id": live["shop_id"], "reporter_id": user["id"],
                                      "reporter_name": user.get("name", ""), "target_type": req.target_type,
                                      "target_id": req.target_id, "reason": req.reason, "status": "OPEN", "at": now_iso()})
    return {"message": "Signalement envoyé à l'équipe de modération"}


# ---------------- orders from live ----------------
async def _create_live_order(live: dict, item: dict, buyer_id: str, unit_price: float, source: str, auction_id: str = None) -> Optional[dict]:
    """Reserve catalog stock and create an unpaid order (payment is a separate, explicit step)."""
    shop = await db.shops.find_one({"id": item["shop_id"]})
    free = not item.get("product_id")
    product = {"id": None, "name": item["name"], "image": item.get("image", ""), "category": None, "shipping_fee": 0} if free \
        else await db.products.find_one({"id": item["product_id"]})
    buyer = await db.users.find_one({"_id": ObjectId(buyer_id)})
    if not shop or not product or not buyer:
        return None
    if not free:
        upd = await db.products.find_one_and_update({"id": product["id"], "stock": {"$gte": 1}}, {"$inc": {"stock": -1, "sold": 1}})
        if not upd:
            return None
    cur = item.get("currency") or shop["currency"]
    settings = await get_settings()
    ls = await live_settings()
    rate = ls["commission_percent"] if ls["commission_percent"] is not None else resolve_commission_rate(shop, product.get("category"), settings)
    rate = float(rate or 0)
    price = round(float(unit_price), 2)
    shipping = round(float(product.get("shipping_fee", 0) or 0), 2)
    bcur = fx.buyer_currency({**buyer, "id": buyer_id}) or cur
    try:
        r = await fx.rate(cur, bcur)
    except Exception:
        bcur, r = cur, 1.0
    minutes = live.get("payment_deadline_minutes") or ls["default_payment_deadline_minutes"]
    minutes = min(int(minutes), ls["max_payment_deadline_minutes"])
    deadline = _iso(_now() + timedelta(minutes=minutes))
    commission = round(price * rate / 100, 2)
    order = {
        "id": new_id(), "ref": gen_order_ref(), "tracking_number": gen_tracking(),
        "customer_id": buyer_id, "customer_name": buyer.get("name", ""), "customer_type": "SIMPLE", "reseller_type": None,
        "shop_id": shop["id"], "shop_name": shop["name"],
        "items": [{"product_id": product["id"], "name": item["name"], "image": item.get("image") or product.get("image", ""),
                   "variant_id": None, "variant_label": "", "qty": 1, "unit_price": price, "line_total": price,
                   "bonus": 0, "recette": 0, "margin": 0}],
        "subtotal": price, "shipping": shipping, "total": round(price + shipping, 2), "currency": cur,
        "currency_symbol": shop.get("currency_symbol", "") if cur == shop["currency"] else cur, "status": "EN_ATTENTE", "payment_method": None,
        "payment_provider": None, "payment_api": None, "payment_status": "PENDING_PAYMENT", "wallet_paid": 0, "provider_paid": 0,
        "buyer_currency": bcur, "fx_rate": r, "buyer_subtotal": round(price * r, 2), "buyer_shipping": round(shipping * r, 2),
        "buyer_total": round((price + shipping) * r, 2), "international": False, "distance_km": 0, "weight_kg": 0,
        "destination_country": buyer.get("country") or "", "customs_rate": 0, "customs_fee": 0, "customs_payment": None,
        "customs_status": None, "amount_paid_now": 0, "amount_due_on_delivery": 0, "address": None, "bonus_total": 0,
        "margin_total": 0, "commission": commission, "commission_rate": rate / 100 if rate else 0.0,
        "is_private": False, "private_client": None, "delivered_confirmed": False, "received_by": None,
        "status_history": [{"status": "EN_ATTENTE", "at": now_iso(), "by": buyer_id}], "created_at": now_iso(),
        "source": "LIVE", "live_id": live["id"], "live_item_id": item["id"], "live_auction_id": auction_id,
        "live_sale_type": source, "pay_deadline": deadline,
    }
    await db.orders.insert_one(order)
    await db.shop_customers.update_one({"shop_id": shop["id"], "user_id": buyer_id}, {"$setOnInsert": {"created_at": now_iso(), "type": "SIMPLE"}}, upsert=True)
    await db.live_sessions.update_one({"id": live["id"]}, {"$inc": {"sold_count": 1, "revenue": price}})
    await notify(buyer_id, "ORDER_UPDATE", "Commande créée",
                 f"Commande {order['ref']} : payez avant {deadline[:16].replace('T', ' ')} UTC.", f"/account/orders?order_id={order['id']}")
    await send_message(shop["owner_id"], "merchant_new_order", {"ref": order["ref"], "total": f"{order['total']:.2f} {shop['currency']}",
                                                               "customer": buyer.get("name", "")}, f"/merchant/orders?order_id={order['id']}", "NEW_ORDER")
    return order


@router.post("/orders/{order_id}/pay")
async def pay_live_order(order_id: str, req: PayReq, user: dict = Depends(get_current_user)):
    claimed = await db.orders.find_one_and_update(
        {"id": order_id, "customer_id": user["id"], "source": "LIVE", "payment_status": "PENDING_PAYMENT", "status": "EN_ATTENTE",
         "pay_deadline": {"$gt": now_iso()}}, {"$set": {"payment_status": "PAYING"}})
    if not claimed:
        raise HTTPException(status_code=400, detail="Commande introuvable, déjà payée ou délai de paiement expiré")
    try:
        payment = await process_payment(req.payment_method, claimed["buyer_total"], claimed["buyer_currency"])
    except Exception:
        await db.orders.update_one({"id": order_id}, {"$set": {"payment_status": "PENDING_PAYMENT"}})
        raise HTTPException(status_code=502, detail="Paiement impossible, réessayez")
    await db.orders.update_one({"id": order_id}, {
        "$set": {"payment_status": payment["status"], "status": "NOUVELLE", "address": req.address,
                 "payment_method": req.payment_method, "payment_provider": payment["provider"], "paid_at": now_iso(),
                 "provider_paid": claimed["buyer_total"], "amount_paid_now": claimed["buyer_total"]},
        "$push": {"status_history": {"status": "NOUVELLE", "at": now_iso(), "by": user["id"]}}})
    shop = await db.shops.find_one({"id": claimed["shop_id"]})
    await notify(user["id"], "PAYMENT", "Paiement confirmé", f"Votre paiement de la commande {claimed['ref']} est confirmé.",
                 f"/account/orders?order_id={order_id}")
    if shop:
        await send_message(shop["owner_id"], "merchant_payment_received",
                           {"ref": claimed["ref"], "amount": f"{claimed['total']:.2f} {claimed['currency']}"},
                           f"/merchant/orders?order_id={order_id}", "PAYMENT")
    return {"message": "Paiement confirmé", "ref": claimed["ref"]}


async def _expire_unpaid():
    while True:
        o = await db.orders.find_one_and_update({"source": "LIVE", "payment_status": "PENDING_PAYMENT", "status": "EN_ATTENTE",
                                                 "pay_deadline": {"$lte": now_iso()}},
                                                {"$set": {"payment_status": "EXPIRED", "status": "ANNULEE", "cancelled_at": now_iso(),
                                                          "cancelled_by_role": "SYSTEM"},
                                                 "$push": {"status_history": {"status": "ANNULEE", "at": now_iso(), "by": "system"}}})
        if not o:
            return
        if o["items"][0].get("product_id"):
            await db.products.update_one({"id": o["items"][0]["product_id"]}, {"$inc": {"stock": 1, "sold": -1}})
        await db.live_items.update_one({"id": o.get("live_item_id")}, {"$inc": {"qty": 1}})
        await db.live_sessions.update_one({"id": o["live_id"]}, {"$inc": {"sold_count": -1, "revenue": -o["subtotal"], "unpaid_count": 1}})
        if o.get("live_auction_id"):
            await db.live_auctions.update_one({"id": o["live_auction_id"]}, {"$set": {"result": "UNPAID"}})
        await notify(o["customer_id"], "ORDER_UPDATE", "Commande expirée", f"Commande {o['ref']} non payée : elle a été annulée.", None)
        shop = await db.shops.find_one({"id": o["shop_id"]})
        if shop:
            await notify(shop["owner_id"], "LIVE", "Commande live non payée",
                         f"{o['ref']} non payée à temps (stock remis). Vous pouvez remettre l'article en vente.", f"/merchant/lives/{o['live_id']}/control")


# ---------------- auctions ----------------
async def _start_auction(live: dict, item: dict, over: dict) -> dict:
    ls = await live_settings()
    dur = int(over.get("duration_seconds") or item.get("duration_seconds") or 120)
    dur = max(ls["min_auction_seconds"], min(dur, ls["max_auction_seconds"]))
    start = float(over.get("start_price") or item.get("start_price") or item.get("price") or 0)
    if start <= 0:
        raise HTTPException(status_code=400, detail="Prix de départ invalide")
    base_inc = float(over.get("increment") or item.get("increment") or max(1.0, round(start * 0.05, 2)))
    reserve = over.get("reserve_price", item.get("reserve_price"))
    buy_now = over.get("buy_now_price", item.get("buy_now_price"))
    if buy_now is not None and float(buy_now) <= start:
        raise HTTPException(status_code=400, detail="Le prix d'achat immédiat doit dépasser le prix de départ")
    if item.get("qty", 0) < 1 or not _item_available(item):
        raise HTTPException(status_code=400, detail="Article indisponible")
    ext = int(over.get("extension_seconds") if over.get("extension_seconds") is not None else item.get("extension_seconds", 20))
    a = {"id": new_id(), "live_id": live["id"], "shop_id": live["shop_id"], "owner_id": live["owner_id"], "item_id": item["id"],
         "product_id": item["product_id"], "name": item["name"], "image": item.get("image", ""), "description": item.get("description", ""),
         "currency": item.get("currency"), "start_price": start, "current_price": start, "min_next": start, "base_increment": base_inc,
         "tiers": item.get("tiers") or [], "reserve_price": float(reserve) if reserve else None,
         "buy_now_price": float(buy_now) if buy_now else None, "duration_seconds": dur, "extension_seconds": max(0, ext),
         "status": "RUNNING", "active_flag": not over.get("multi"), "started_at": now_iso(), "ends_at": _iso(_now() + timedelta(seconds=dur)), "bid_count": 0,
         "bidder_ids": [], "last_bidder_id": None, "last_bidder_alias": None, "created_at": now_iso()}
    # one running auction per live, enforced by a unique partial index
    try:
        await db.live_auctions.insert_one(a)
    except Exception:
        raise HTTPException(status_code=409, detail="Une enchère est déjà en cours sur ce live")
    a.pop("_id", None)
    await db.live_sessions.update_one({"id": live["id"]}, {"$inc": {"auction_count": 1}})
    await _notify_viewers(live, f"Enchère lancée : {a['name']} à {start:g} {a['currency'] or ''}")
    return a


async def _notify_viewers(live: dict, text: str):
    uids = {v["user_id"] async for v in db.live_viewers.find({"live_id": live["id"], "user_id": {"$ne": None},
                                                              "last_seen": {"$gt": _iso(_now() - timedelta(seconds=40))}}, {"user_id": 1}).limit(300)}
    for uid in uids - {live["owner_id"]}:
        await notify(uid, "LIVE", "Live Shopping", text, f"/live/{live['id']}")


@router.post("/{live_id}/auctions/{aid}/bid")
async def place_bid(live_id: str, aid: str, req: BidReq, user: dict = Depends(get_current_user)):
    if user.get("role") not in ("CLIENT", "MERCHANT", "ADMIN", "SUPER_ADMIN"):
        raise HTTPException(status_code=403, detail="Accès refusé")
    live = await _live_or_404(live_id)
    if live["status"] != "LIVE":
        raise HTTPException(status_code=409, detail="Le live n'est pas en direct")
    if user["id"] == live["owner_id"] or await _is_moderator(live_id, user["id"]):
        raise HTTPException(status_code=403, detail="Le commerçant et ses modérateurs ne peuvent pas enchérir sur cette vente")
    shop = await db.shops.find_one({"id": live["shop_id"]}, {"owner_id": 1})
    if shop and shop["owner_id"] == user["id"]:
        raise HTTPException(status_code=403, detail="Vous ne pouvez pas enchérir sur votre propre vente")
    if await db.live_blocked.find_one({"live_id": live_id, "user_id": user["id"]}):
        raise HTTPException(status_code=403, detail="Vous êtes bloqué sur ce live")
    _throttle(f"bid:{user['id']}", 0.8)
    a0 = await db.live_auctions.find_one({"id": aid, "live_id": live_id}, {"_id": 0})
    if not a0:
        raise HTTPException(status_code=404, detail="Enchère introuvable")
    if user["id"] in a0.get("withdrawn_ids", []):
        raise HTTPException(status_code=403, detail="Vous vous êtes retiré de cette enchère")
    amount = round(float(req.amount if req.amount is not None else a0["min_next"]), 2)
    if amount > max(a0["current_price"], a0["start_price"]) * 100:
        raise HTTPException(status_code=400, detail="Montant aberrant")
    n = _now()
    ext_to = _iso(n + timedelta(seconds=a0["extension_seconds"]))
    next_min = round(amount + _increment(amount, a0["base_increment"], a0.get("tiers")), 2)
    prev = await db.live_auctions.find_one_and_update(
        {"id": aid, "live_id": live_id, "status": "RUNNING", "ends_at": {"$gt": _iso(n)}, "min_next": {"$lte": amount},
         "last_bidder_id": {"$ne": user["id"]}, "withdrawn_ids": {"$ne": user["id"]}},
        [{"$set": {
            "prev_bidder_id": "$last_bidder_id", "prev_price": "$current_price",
            "current_price": amount, "min_next": next_min, "last_bidder_id": user["id"], "last_bidder_alias": _alias(user),
            "bid_count": {"$add": ["$bid_count", 1]},
            "bidder_ids": {"$setUnion": ["$bidder_ids", [user["id"]]]},
            "ends_at": {"$cond": [{"$lt": ["$ends_at", ext_to]}, {"$cond": [{"$gt": ["$extension_seconds", 0]}, ext_to, "$ends_at"]}, "$ends_at"]},
        }}], return_document=ReturnDocument.BEFORE)
    if not prev:
        cur = await db.live_auctions.find_one({"id": aid}, {"_id": 0})
        if not cur or cur["status"] != "RUNNING" or cur["ends_at"] <= _iso(_now()):
            raise HTTPException(status_code=409, detail="Enchère terminée")
        if cur.get("last_bidder_id") == user["id"]:
            raise HTTPException(status_code=409, detail="Vous êtes déjà le meilleur enchérisseur")
        raise HTTPException(status_code=409, detail=f"Enchère trop basse : minimum {cur['min_next']:g}")
    await db.live_bids.insert_one({"id": new_id(), "auction_id": aid, "live_id": live_id, "shop_id": live["shop_id"],
                                   "user_id": user["id"], "alias": _alias(user), "amount": amount, "at": now_iso(),
                                   "ip": None})
    await db.live_sessions.update_one({"id": live_id}, {"$inc": {"bid_count": 1}})
    if prev.get("last_bidder_id"):
        await notify(prev["last_bidder_id"], "LIVE", "Vous avez été surenchéri",
                     f"{prev['name']} : nouvelle enchère à {amount:g}. Surenchérissez !", f"/live/{live_id}")
    await notify(live["owner_id"], "LIVE", "Nouvelle enchère", f"{prev['name']} : {amount:g} par {_alias(user)}", f"/merchant/lives/{live_id}/control")
    return _pub_auction(await db.live_auctions.find_one({"id": aid}, {"_id": 0}), user["id"])


async def _close_auction(aid: str, buyer_id: str = None, due_only: bool = False, force: bool = False) -> Optional[dict]:
    flt = {"id": aid, "status": "RUNNING"}
    if due_only:
        flt["ends_at"] = {"$lte": now_iso()}
    claimed = await db.live_auctions.find_one_and_update(flt, {"$set": {"status": "CLOSING"}})
    if not claimed:
        return None
    live = await db.live_sessions.find_one({"id": claimed["live_id"]}, {"_id": 0})
    item = await db.live_items.find_one({"id": claimed["item_id"]}, {"_id": 0})
    winner_id, price = claimed.get("last_bidder_id"), claimed["current_price"]
    alias = claimed.get("last_bidder_alias")
    if buyer_id:
        winner_id, price = buyer_id, claimed["buy_now_price"]
        u = await db.users.find_one({"_id": ObjectId(buyer_id)})
        alias = _alias({"name": (u or {}).get("name", "")})
    result, order = "UNSOLD", None
    if winner_id and claimed["bid_count"] + (1 if buyer_id else 0) > 0 and (
            buyer_id or force or claimed.get("reserve_price") is None or price >= claimed["reserve_price"]):
        reserved = await db.live_items.find_one_and_update({"id": claimed["item_id"], "qty": {"$gte": 1}}, {"$inc": {"qty": -1}})
        if reserved and live:
            order = await _create_live_order(live, item or reserved, winner_id, price, "AUCTION", aid)
            if order:
                result = "SOLD"
            else:
                await db.live_items.update_one({"id": claimed["item_id"]}, {"$inc": {"qty": 1}})
                result = "NO_STOCK"
        else:
            result = "NO_STOCK"
    upd = {"status": "ENDED" if result == "SOLD" else "UNSOLD", "result": result, "closed_at": now_iso(), "active_flag": False}
    if result == "SOLD":
        upd.update({"winner_id": winner_id, "winner_alias": alias, "current_price": price, "order_id": order["id"], "order_ref": order["ref"]})
    done = await db.live_auctions.find_one_and_update({"id": aid}, {"$set": upd}, return_document=ReturnDocument.AFTER)
    if live:
        if result == "SOLD":
            await notify(winner_id, "LIVE", "Enchère remportée !", f"Vous avez remporté {claimed['name']} pour {price:g}. Payez pour valider la commande.",
                         f"/account/orders?order_id={order['id']}")
            await notify(live["owner_id"], "LIVE", "Enchère adjugée", f"{claimed['name']} adjugé à {alias} pour {price:g}.", f"/merchant/lives/{live['id']}/control")
            for uid in set(claimed.get("bidder_ids", [])) - {winner_id}:
                await notify(uid, "LIVE", "Enchère perdue", f"Vous n'avez pas remporté {claimed['name']}.", f"/live/{live['id']}")
        else:
            why = {"UNSOLD": "prix de réserve non atteint ou aucune enchère", "NO_STOCK": "stock insuffisant"}[result]
            await notify(live["owner_id"], "LIVE", "Article non vendu", f"{claimed['name']} : {why}.", f"/merchant/lives/{live['id']}/control")
            for uid in claimed.get("bidder_ids", []):
                await notify(uid, "LIVE", "Enchère terminée", f"{claimed['name']} n'a pas été vendu.", f"/live/{live['id']}")
    return done


@router.post("/{live_id}/auctions/{aid}/withdraw")
async def withdraw_bid(live_id: str, aid: str, user: dict = Depends(get_current_user)):
    a = await db.live_auctions.find_one({"id": aid, "live_id": live_id, "status": "RUNNING"}, {"_id": 0})
    if not a:
        raise HTTPException(status_code=409, detail="Enchère terminée")
    if user["id"] not in a.get("bidder_ids", []):
        raise HTTPException(status_code=400, detail="Vous ne participez pas à cette enchère")
    await db.live_bids.update_many({"auction_id": aid, "user_id": user["id"]}, {"$set": {"withdrawn": True}})
    await db.live_auctions.update_one({"id": aid}, {"$addToSet": {"withdrawn_ids": user["id"]}, "$pull": {"bidder_ids": user["id"]}})
    if a.get("last_bidder_id") == user["id"]:
        top = await db.live_bids.find({"auction_id": aid, "withdrawn": {"$ne": True}}, {"_id": 0}).sort("amount", -1).limit(1).to_list(1)
        if top:
            t = top[0]
            new = {"current_price": t["amount"], "last_bidder_id": t["user_id"], "last_bidder_alias": t["alias"],
                   "min_next": round(t["amount"] + _increment(t["amount"], a["base_increment"], a.get("tiers")), 2)}
        else:
            new = {"current_price": a["start_price"], "last_bidder_id": None, "last_bidder_alias": None, "min_next": a["start_price"]}
        await db.live_auctions.update_one({"id": aid, "status": "RUNNING", "last_bidder_id": user["id"], "bid_count": a["bid_count"]}, {"$set": new})
        live = await db.live_sessions.find_one({"id": live_id}, {"_id": 0})
        if live:
            await notify(live["owner_id"], "LIVE", "Enchérisseur retiré", f"{_alias(user)} s'est retiré de {a['name']}.", f"/merchant/lives/{live_id}/control")
    return _pub_auction(await db.live_auctions.find_one({"id": aid}, {"_id": 0}), user["id"])


@router.post("/{live_id}/auctions/{aid}/buy-now")
async def buy_now(live_id: str, aid: str, user: dict = Depends(get_current_user)):
    live = await _live_or_404(live_id)
    a = await db.live_auctions.find_one({"id": aid, "live_id": live_id}, {"_id": 0})
    if not a or a["status"] != "RUNNING" or not a.get("buy_now_price") or a["ends_at"] <= now_iso():
        raise HTTPException(status_code=409, detail="Achat immédiat indisponible")
    if user["id"] == live["owner_id"] or await _is_moderator(live_id, user["id"]):
        raise HTTPException(status_code=403, detail="Accès refusé")
    if a["current_price"] >= a["buy_now_price"]:
        raise HTTPException(status_code=409, detail="Le prix d'achat immédiat est dépassé")
    done = await _close_auction(aid, buyer_id=user["id"])
    if not done or done.get("result") != "SOLD":
        raise HTTPException(status_code=409, detail="Achat impossible (stock ou enchère terminée)")
    return _pub_auction(done, user["id"])


@router.post("/{live_id}/items/{item_id}/buy")
async def buy_direct(live_id: str, item_id: str, user: dict = Depends(get_current_user)):
    live = await _live_or_404(live_id)
    if live["status"] != "LIVE":
        raise HTTPException(status_code=409, detail="Le live n'est pas en direct")
    if user["id"] == live["owner_id"]:
        raise HTTPException(status_code=403, detail="Vous ne pouvez pas acheter votre propre article")
    if live.get("sale_mode") == "AUCTION":
        raise HTTPException(status_code=400, detail="Ce live ne propose que des enchères")
    _throttle(f"buy:{user['id']}", 1.0)
    now = now_iso()
    item = await db.live_items.find_one_and_update(
        {"id": item_id, "shop_id": live["shop_id"], "sale_type": "DIRECT", "active": True, "qty": {"$gte": 1},
         "$and": [{"$or": [{"available_from": None}, {"available_from": {"$lte": now}}]},
                  {"$or": [{"available_to": None}, {"available_to": {"$gte": now}}]}]},
        {"$inc": {"qty": -1}})
    if not item or (live.get("item_ids") and item_id not in live["item_ids"]):
        if item:
            await db.live_items.update_one({"id": item_id}, {"$inc": {"qty": 1}})
        raise HTTPException(status_code=409, detail="Article indisponible")
    order = await _create_live_order(live, item, user["id"], item["price"], "DIRECT")
    if not order:
        await db.live_items.update_one({"id": item_id}, {"$inc": {"qty": 1}})
        raise HTTPException(status_code=409, detail="Stock épuisé")
    return {"order_id": order["id"], "ref": order["ref"], "total": order["total"], "currency": order["currency"],
            "pay_deadline": order["pay_deadline"]}


@router.get("/my/bids")
async def my_bids(user: dict = Depends(get_current_user)):
    bids = await db.live_bids.find({"user_id": user["id"]}, {"_id": 0}).sort("at", -1).to_list(100)
    ids = list({b["auction_id"] for b in bids})
    auctions = {a["id"]: a for a in await db.live_auctions.find({"id": {"$in": ids}}, {"_id": 0}).to_list(200)}
    out = []
    for b in bids:
        a = auctions.get(b["auction_id"], {})
        out.append({**b, "name": a.get("name"), "status": a.get("status"), "current_price": a.get("current_price"),
                    "currency": a.get("currency"), "won": a.get("winner_id") == user["id"], "order_id": a.get("order_id") if a.get("winner_id") == user["id"] else None,
                    "live_id": b["live_id"]})
    return out


# ---------------- merchant: lives ----------------
def _live_doc(req: LiveIn, shop: dict, user: dict) -> dict:
    if req.sale_mode not in ("DIRECT", "AUCTION", "MIXED") or req.visibility not in ("PUBLIC", "UNLISTED"):
        raise HTTPException(status_code=400, detail="Paramètres invalides")
    sched = None
    if req.scheduled_at:
        d = _parse(req.scheduled_at)
        if not d:
            raise HTTPException(status_code=400, detail="Date invalide")
        sched = _iso(d)
    return {"title": req.title.strip(), "description": req.description, "cover": req.cover, "category": req.category,
            "scheduled_at": sched, "item_ids": req.item_ids, "sale_mode": req.sale_mode, "visibility": req.visibility,
            "payment_deadline_minutes": req.payment_deadline_minutes, "quality": req.quality}


@router.post("/m/lives")
async def create_live(req: LiveIn, shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _my_shop(user, shop_id)
    await _check_shop_can_live(shop)
    lid = new_id()
    doc = {"id": lid, "shop_id": shop_id, "owner_id": user["id"], "merchant_name": user.get("name", ""), "room": f"live-{lid}",
           "status": "SCHEDULED", "created_at": now_iso(), "viewers_peak": 0, "peak_viewers": 0, "total_viewers": 0, "sold_count": 0,
           "revenue": 0.0, "bid_count": 0, "auction_count": 0, "reminders": 0, **_live_doc(req, shop, user)}
    await db.live_sessions.insert_one(doc)
    return await _live_or_404(lid)


@router.get("/m/lives")
async def my_lives(shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_shop(user, shop_id)
    return await db.live_sessions.find({"shop_id": shop_id, "mode": {"$ne": "AUTO"}}, {"_id": 0}).sort("created_at", -1).to_list(300)


@router.get("/m/lives/{live_id}")
async def my_live(live_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    live = await _owner_live(user, live_id)
    live["items"] = await _live_items(live)
    live["auctions"] = await db.live_auctions.find({"live_id": live_id}, {"_id": 0}).sort("created_at", -1).to_list(100)
    live["orders"] = await db.orders.find({"live_id": live_id}, {"_id": 0, "ref": 1, "id": 1, "total": 1, "currency": 1, "status": 1,
                                                                "payment_status": 1, "customer_name": 1, "live_sale_type": 1, "pay_deadline": 1}).to_list(200)
    live["state"] = await _snapshot(live, None)
    return live


@router.put("/m/lives/{live_id}")
async def update_live(live_id: str, req: LiveIn, user: dict = Depends(require_roles("MERCHANT"))):
    live = await _owner_live(user, live_id)
    if live["status"] in ("ENDED", "CANCELLED"):
        raise HTTPException(status_code=409, detail="Ce live est terminé")
    shop = await _my_shop(user, live["shop_id"])
    upd = _live_doc(req, shop, user)
    await db.live_sessions.update_one({"id": live_id}, {"$set": upd})
    return await _live_or_404(live_id)


@router.put("/m/lives/{live_id}/items")
async def set_live_items(live_id: str, body: dict, user: dict = Depends(require_roles("MERCHANT"))):
    live = await _owner_live(user, live_id)
    ids = [str(i) for i in (body.get("item_ids") or [])][:200]
    valid = {i["id"] async for i in db.live_items.find({"id": {"$in": ids}, "shop_id": live["shop_id"]}, {"id": 1})}
    ids = [i for i in ids if i in valid]
    await db.live_sessions.update_one({"id": live_id}, {"$set": {"item_ids": ids}})
    return {"item_ids": ids}


@router.post("/m/lives/{live_id}/feature")
async def feature_item(live_id: str, body: dict, user: dict = Depends(require_roles("MERCHANT"))):
    await _owner_live(user, live_id)
    await db.live_sessions.update_one({"id": live_id}, {"$set": {"featured_item_id": body.get("item_id")}})
    return {"ok": True}


@router.post("/m/lives/{live_id}/start")
async def start_live(live_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    live = await _owner_live(user, live_id)
    if live.get("mode") == "AUTO":
        raise HTTPException(status_code=409, detail="Ce live automatique démarre à l'heure programmée")
    shop = await _my_shop(user, live["shop_id"])
    await _check_shop_can_live(shop)
    claimed = await db.live_sessions.find_one_and_update({"id": live_id, "status": "SCHEDULED"},
                                                         {"$set": {"status": "LIVE", "started_at": now_iso()}})
    if not claimed:
        raise HTTPException(status_code=409, detail="Ce live ne peut pas être démarré")
    for r in await db.live_reminders.find({"shop_id": live["shop_id"]}, {"user_id": 1}).to_list(2000):
        await notify(r["user_id"], "LIVE", "Live en direct", f"{shop['name']} est en direct : {live['title']}", f"/live/{live_id}")
    return {"ok": True}


async def _end_live(live_id: str, status: str = "ENDED", reason: str = ""):
    claimed = await db.live_sessions.find_one_and_update({"id": live_id, "status": {"$in": ["LIVE", "SCHEDULED"]}},
                                                         {"$set": {"status": status, "ended_at": now_iso(), "end_reason": reason}})
    if not claimed:
        return False
    async for a in db.live_auctions.find({"live_id": live_id, "status": "RUNNING"}, {"id": 1}):
        await _close_auction(a["id"])
    await _event(live_id, "live_ended", {"status": status})
    try:
        from live_cast import stop_for_live
        await stop_for_live(live_id)
    except Exception:
        pass
    return True


@router.post("/m/lives/{live_id}/end")
async def end_live(live_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _owner_live(user, live_id)
    if not await _end_live(live_id):
        raise HTTPException(status_code=409, detail="Live déjà terminé")
    return {"ok": True}


@router.post("/m/lives/{live_id}/cancel")
async def cancel_live(live_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    live = await _owner_live(user, live_id)
    if live["status"] != "SCHEDULED":
        raise HTTPException(status_code=409, detail="Seul un live programmé peut être annulé")
    await db.live_sessions.update_one({"id": live_id}, {"$set": {"status": "CANCELLED", "ended_at": now_iso()}})
    return {"ok": True}


@router.post("/m/lives/{live_id}/auctions")
async def merchant_start_auction(live_id: str, req: AuctionStartReq, user: dict = Depends(require_roles("MERCHANT"))):
    live = await _owner_live(user, live_id)
    if live["status"] != "LIVE":
        raise HTTPException(status_code=409, detail="Démarrez d'abord le live")
    if live.get("sale_mode") == "DIRECT":
        raise HTTPException(status_code=400, detail="Ce live est en vente directe uniquement")
    item = await db.live_items.find_one({"id": req.item_id, "shop_id": live["shop_id"]}, {"_id": 0})
    if not item:
        raise HTTPException(status_code=404, detail="Article introuvable")
    over = {k: v for k, v in req.dict().items() if k != "item_id" and v is not None}
    return await _start_auction(live, item, over)


@router.post("/m/lives/{live_id}/auctions/{aid}/stop")
async def merchant_stop_auction(live_id: str, aid: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _owner_live(user, live_id)
    done = await _close_auction(aid)
    if not done:
        raise HTTPException(status_code=409, detail="Enchère déjà terminée")
    return _pub_auction(done, None)


@router.post("/m/lives/{live_id}/auctions/{aid}/validate")
async def merchant_validate_bid(live_id: str, aid: str, user: dict = Depends(require_roles("MERCHANT"))):
    """Adjuge immédiatement l'article au meilleur enchérisseur (commande créée, il passe au paiement)."""
    await _owner_live(user, live_id)
    a = await db.live_auctions.find_one({"id": aid, "live_id": live_id}, {"_id": 0})
    if not a or a["status"] != "RUNNING":
        raise HTTPException(status_code=409, detail="Enchère déjà terminée")
    if not a.get("last_bidder_id"):
        raise HTTPException(status_code=400, detail="Aucune enchère à valider")
    done = await _close_auction(aid, force=True)
    if not done:
        raise HTTPException(status_code=409, detail="Enchère déjà terminée")
    return _pub_auction(done, None)


@router.get("/m/lives/{live_id}/auctions/{aid}/bids")
async def auction_bids(live_id: str, aid: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _owner_live(user, live_id)
    return await db.live_bids.find({"auction_id": aid}, {"_id": 0, "ip": 0}).sort("at", -1).to_list(200)


# ---------------- merchant: daily lists ----------------
def _cur(c: Optional[str], shop: dict) -> str:
    c = re.sub(r"[^A-Za-z]", "", c or "").upper()[:5]
    return c or shop["currency"]


async def _product_for_shop(shop: dict, product_id: str) -> dict:
    p = await db.products.find_one({"id": product_id, "shop_id": shop["id"]}, {"_id": 0})
    if not p:
        raise HTTPException(status_code=404, detail="Produit introuvable dans votre boutique")
    return p


@router.get("/m/daily")
async def daily_items(shop_id: str, date: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_shop(user, shop_id)
    return await db.live_items.find({"shop_id": shop_id, "date": date}, {"_id": 0}).sort("order", 1).to_list(300)


@router.get("/m/daily-dates")
async def daily_dates(shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_shop(user, shop_id)
    rows = await db.live_items.aggregate([{"$match": {"shop_id": shop_id}}, {"$group": {"_id": "$date", "count": {"$sum": 1}}},
                                          {"$sort": {"_id": -1}}, {"$limit": 90}]).to_list(90)
    return [{"date": r["_id"], "count": r["count"]} for r in rows]


@router.post("/m/daily")
async def add_daily_item(req: ItemIn, shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _my_shop(user, shop_id)
    if req.product_id:
        p = await _product_for_shop(shop, req.product_id)
    else:
        if not (req.name or "").strip():
            raise HTTPException(status_code=400, detail="Nom de l'article requis")
        p = {"id": None, "name": req.name.strip()[:150], "description": "", "image": "", "price_simple": 0}
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", req.date) or req.sale_type not in ("DIRECT", "AUCTION"):
        raise HTTPException(status_code=400, detail="Données invalides")
    price = req.price if req.price is not None else float(p.get("price_simple", 0) or 0)
    if req.sale_type == "AUCTION":
        if not (req.start_price or price):
            raise HTTPException(status_code=400, detail="Prix de départ requis")
    elif price <= 0:
        raise HTTPException(status_code=400, detail="Prix invalide")
    lst = await db.live_daily_lists.find_one_and_update({"shop_id": shop_id, "date": req.date}, {"$setOnInsert": {"id": new_id(), "created_at": now_iso()}},
                                                        upsert=True, return_document=ReturnDocument.AFTER)
    cnt = await db.live_items.count_documents({"shop_id": shop_id, "date": req.date})
    imgs = req.images or ([p["image"]] if p.get("image") else [])
    it = {"id": new_id(), "list_id": lst["id"], "shop_id": shop_id, "date": req.date, "product_id": p["id"],
          "name": req.name or p["name"], "description": req.description if req.description is not None else p.get("description", ""),
          "image": req.image or (imgs[0] if imgs else ""), "images": imgs, "price": round(float(price), 2), "qty": req.qty,
          "sale_type": req.sale_type, "start_price": req.start_price or (price if req.sale_type == "AUCTION" else None),
          "reserve_price": req.reserve_price, "increment": req.increment, "tiers": req.tiers, "duration_seconds": req.duration_seconds,
          "extension_seconds": req.extension_seconds, "buy_now_price": req.buy_now_price,
          "order": req.order if req.order is not None else cnt, "active": req.active, "available_from": req.available_from,
          "available_to": req.available_to, "currency": _cur(req.currency, shop), "created_at": now_iso()}
    await db.live_items.insert_one(it)
    it.pop("_id", None)
    return it


async def _item_of(user: dict, item_id: str) -> dict:
    it = await db.live_items.find_one({"id": item_id}, {"_id": 0})
    if not it:
        raise HTTPException(status_code=404, detail="Article introuvable")
    await _my_shop(user, it["shop_id"])
    return it


@router.post("/m/lives/{live_id}/quick-item")
async def quick_item(live_id: str, req: ItemIn, user: dict = Depends(require_roles("MERCHANT"))):
    """Ajoute un article pendant le live (produit de la boutique ou article libre) et l'ajoute au bandeau."""
    live = await _owner_live(user, live_id)
    req.date = now_iso()[:10]
    it = await add_daily_item(req, live["shop_id"], user)
    if live.get("item_ids"):
        await db.live_sessions.update_one({"id": live_id}, {"$addToSet": {"item_ids": it["id"]}})
    return it


@router.put("/m/daily/{item_id}")
async def edit_daily_item(item_id: str, req: ItemPatch, user: dict = Depends(require_roles("MERCHANT"))):
    await _item_of(user, item_id)
    upd = {k: v for k, v in req.dict().items() if v is not None}
    for k in ("available_from", "available_to"):
        if k in req.dict(exclude_unset=True) and req.dict(exclude_unset=True)[k] is None:
            upd[k] = None
    if "currency" in upd:
        upd["currency"] = re.sub(r"[^A-Za-z]", "", upd["currency"]).upper()[:5] or None
        if not upd["currency"]:
            del upd["currency"]
    if upd.get("sale_type") not in (None, "DIRECT", "AUCTION"):
        raise HTTPException(status_code=400, detail="Type invalide")
    if upd:
        await db.live_items.update_one({"id": item_id}, {"$set": upd})
    return await db.live_items.find_one({"id": item_id}, {"_id": 0})


@router.delete("/m/daily/{item_id}")
async def delete_daily_item(item_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _item_of(user, item_id)
    if await db.live_auctions.find_one({"item_id": item_id, "status": "RUNNING"}):
        raise HTTPException(status_code=409, detail="Une enchère est en cours sur cet article")
    await db.live_items.delete_one({"id": item_id})
    await db.live_sessions.update_many({"item_ids": item_id}, {"$pull": {"item_ids": item_id}})
    return {"ok": True}


@router.post("/m/daily-duplicate")
async def duplicate_day(body: dict, shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_shop(user, shop_id)
    src, dst = body.get("from_date", ""), body.get("to_date", "")
    if not (re.match(r"^\d{4}-\d{2}-\d{2}$", src) and re.match(r"^\d{4}-\d{2}-\d{2}$", dst)) or src == dst:
        raise HTTPException(status_code=400, detail="Dates invalides")
    items = await db.live_items.find({"shop_id": shop_id, "date": src}, {"_id": 0}).sort("order", 1).to_list(300)
    lst = await db.live_daily_lists.find_one_and_update({"shop_id": shop_id, "date": dst}, {"$setOnInsert": {"id": new_id(), "created_at": now_iso()}},
                                                        upsert=True, return_document=ReturnDocument.AFTER)
    base = await db.live_items.count_documents({"shop_id": shop_id, "date": dst})
    for n, it in enumerate(items):
        if it.get("product_id") and not await db.products.find_one({"id": it["product_id"], "shop_id": shop_id}, {"stock": 1}):
            continue
        it.update({"id": new_id(), "list_id": lst["id"], "date": dst, "order": base + n, "created_at": now_iso(),
                   "available_from": None, "available_to": None})
        await db.live_items.insert_one(it)
    return {"copied": len(items)}


# ---------------- merchant stats ----------------
async def _stats(match: dict) -> dict:
    lives = await db.live_sessions.find(match, {"_id": 0}).to_list(5000)
    ended = [l for l in lives if l["status"] == "ENDED"]
    total_v = sum(l.get("total_viewers", 0) for l in lives)
    secs = 0
    for l in ended:
        a, b = _parse(l.get("started_at")), _parse(l.get("ended_at"))
        if a and b:
            secs += int((b - a).total_seconds())
    ids = [l["id"] for l in lives]
    orders = await db.orders.find({"live_id": {"$in": ids}, "payment_status": {"$nin": ["EXPIRED"]}},
                                  {"_id": 0, "customer_id": 1, "customer_name": 1, "subtotal": 1, "payment_status": 1, "items": 1, "status": 1}).to_list(20000)
    paid = [o for o in orders if o["payment_status"] not in ("PENDING_PAYMENT", "PAYING")]
    top_p, top_c = {}, {}
    for o in orders:
        for i in o["items"]:
            top_p[i["name"]] = top_p.get(i["name"], 0) + i["qty"]
        c = top_c.setdefault(o["customer_id"], {"name": o.get("customer_name", ""), "total": 0.0, "orders": 0})
        c["total"] += o["subtotal"]
        c["orders"] += 1
    participants = len(await db.live_bids.distinct("user_id", {"live_id": {"$in": ids}}))
    return {"lives": len(lives), "ended": len(ended), "cancelled": sum(1 for l in lives if l["status"] == "CANCELLED"),
            "scheduled": sum(1 for l in lives if l["status"] == "SCHEDULED"), "live_now": sum(1 for l in lives if l["status"] == "LIVE"),
            "viewers_total": total_v, "viewers_avg": round(total_v / len(lives), 1) if lives else 0, "duration_seconds": secs,
            "bids": sum(l.get("bid_count", 0) for l in lives), "auctions": sum(l.get("auction_count", 0) for l in lives),
            "participants": participants, "sold": len(orders), "paid_orders": len(paid), "revenue": round(sum(o["subtotal"] for o in paid), 2),
            "conversion": round(100 * len(orders) / total_v, 1) if total_v else 0,
            "top_products": sorted(({"name": k, "qty": v} for k, v in top_p.items()), key=lambda x: -x["qty"])[:5],
            "top_customers": sorted(top_c.values(), key=lambda x: -x["total"])[:5]}


@router.get("/m/stats")
async def merchant_stats(shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_shop(user, shop_id)
    return await _stats({"shop_id": shop_id})


# ---------------- admin ----------------
@router.get("/admin/overview")
async def admin_overview(user: dict = Depends(require_module("live"))):
    ls = await live_settings()
    return {"stats": await _stats({}), "settings": ls,
            "open_reports": await db.live_reports.count_documents({"status": "OPEN"})}


@router.get("/admin/lives")
async def admin_lives(status: str = "", user: dict = Depends(require_module("live"))):
    q = {"status": status} if status else {}
    rows = await db.live_sessions.find(q, {"_id": 0}).sort("created_at", -1).to_list(300)
    shops = {s["id"]: s["name"] for s in await db.shops.find({"id": {"$in": list({r["shop_id"] for r in rows})}}, {"id": 1, "name": 1, "_id": 0}).to_list(500)}
    for r in rows:
        r["shop_name"] = shops.get(r["shop_id"], "")
        r["viewers"] = await _viewers(r["id"]) if r["status"] == "LIVE" else 0
    return rows


@router.post("/admin/lives/{live_id}/suspend")
async def admin_suspend(live_id: str, body: dict, user: dict = Depends(require_module("live"))):
    live = await _live_or_404(live_id)
    if not await _end_live(live_id, "SUSPENDED", body.get("reason", "")):
        raise HTTPException(status_code=409, detail="Live déjà terminé")
    await audit_log(user, "LIVE_SUSPEND", "live", live_id, live["status"], body.get("reason", ""))
    await notify(live["owner_id"], "LIVE", "Live interrompu", f"Votre live « {live['title']} » a été interrompu : {body.get('reason', 'violation des règles')}", None)
    return {"ok": True}


@router.post("/admin/shops/{shop_id}/live-block")
async def admin_block_shop(shop_id: str, body: dict, user: dict = Depends(require_module("live"))):
    block = bool(body.get("blocked", True))
    await db.platform_settings.update_one({"_id": "live"}, {"$pull" if not block else "$addToSet": {"blocked_shops": shop_id}}, upsert=True)
    if block:
        async for l in db.live_sessions.find({"shop_id": shop_id, "status": "LIVE"}, {"id": 1}):
            await _end_live(l["id"], "SUSPENDED", "Boutique bloquée")
    await audit_log(user, "LIVE_SHOP_BLOCK" if block else "LIVE_SHOP_UNBLOCK", "shop", shop_id, None, body.get("reason", ""))
    return {"ok": True}


@router.get("/admin/reports")
async def admin_reports(status: str = "OPEN", user: dict = Depends(require_module("live"))):
    return await db.live_reports.find({"status": status} if status else {}, {"_id": 0}).sort("at", -1).to_list(300)


@router.post("/admin/reports/{rid}/resolve")
async def admin_resolve_report(rid: str, body: dict, user: dict = Depends(require_module("live"))):
    await db.live_reports.update_one({"id": rid}, {"$set": {"status": "RESOLVED", "resolution": body.get("resolution", ""),
                                                            "resolved_by": user["id"], "resolved_at": now_iso()}})
    return {"ok": True}


@router.get("/admin/auctions")
async def admin_auctions(live_id: str = "", user: dict = Depends(require_module("live"))):
    q = {"live_id": live_id} if live_id else {}
    rows = await db.live_auctions.find(q, {"_id": 0, "bidder_ids": 0}).sort("created_at", -1).to_list(200)
    return rows


@router.get("/admin/auctions/{aid}/bids")
async def admin_bids(aid: str, user: dict = Depends(require_module("live"))):
    return await db.live_bids.find({"auction_id": aid}, {"_id": 0}).sort("at", 1).to_list(1000)


@router.get("/admin/livekit")
async def admin_livekit_get(user: dict = Depends(require_module("live"))):
    c = await livekit_cfg()
    return {"url": c["url"], "api_key": c["key"], "secret_set": bool(c["secret"]), "configured": bool(c["url"] and c["key"] and c["secret"])}


@router.put("/admin/livekit")
async def admin_livekit_put(body: dict, user: dict = Depends(require_module("live"))):
    url = str(body.get("url", "")).strip()
    if url and not re.match(r"^(wss?|https?)://[^\s]+$", url):
        raise HTTPException(status_code=400, detail="URL invalide (attendu : wss://votre-projet.livekit.cloud)")
    if url.startswith("http"):
        url = "ws" + url[4:]
    upd = {"url": url, "api_key": str(body.get("api_key", "")).strip()[:200]}
    secret = str(body.get("api_secret", "")).strip()
    if secret:
        upd["api_secret"] = secret[:300]
    await db.platform_settings.update_one({"_id": "livekit"}, {"$set": upd}, upsert=True)
    await audit_log(user, "LIVEKIT_CONFIG", "settings", "livekit", None, "url/key updated")
    return await admin_livekit_get(user)


@router.put("/admin/settings")
async def admin_settings(body: dict, user: dict = Depends(require_module("live"))):
    allowed = {k: body[k] for k in DEFAULT_LIVE_SETTINGS if k in body and k != "blocked_shops"}
    for k in ("max_live_minutes", "max_auction_seconds", "min_auction_seconds", "default_payment_deadline_minutes", "max_payment_deadline_minutes"):
        if k in allowed:
            allowed[k] = max(1, int(allowed[k]))
    if "commission_percent" in allowed and allowed["commission_percent"] in ("", None):
        allowed["commission_percent"] = None
    elif "commission_percent" in allowed:
        allowed["commission_percent"] = min(100.0, max(0.0, float(allowed["commission_percent"])))
    if "categories" in allowed:
        allowed["categories"] = [str(c).strip()[:40] for c in allowed["categories"] if str(c).strip()][:50]
    await db.platform_settings.update_one({"_id": "live"}, {"$set": allowed}, upsert=True)
    await audit_log(user, "LIVE_SETTINGS", "settings", "live", None, str(list(allowed)))
    return await live_settings()


# ---------------- background loop & indexes ----------------
async def live_loop():
    n = 0
    while True:
        try:
            for a in await db.live_auctions.find({"status": "RUNNING", "ends_at": {"$lte": now_iso()}}, {"id": 1}).to_list(50):
                await _close_auction(a["id"], due_only=True)
            soon = _iso(_now() + timedelta(seconds=30))
            a = await db.live_auctions.find_one_and_update({"status": "RUNNING", "ends_at": {"$lte": soon}, "low_time_notified": {"$ne": True}},
                                                           {"$set": {"low_time_notified": True}})
            while a:
                for uid in a.get("bidder_ids", []):
                    await notify(uid, "LIVE", "Dernières secondes", f"{a['name']} : il reste peu de temps pour enchérir !", f"/live/{a['live_id']}")
                a = await db.live_auctions.find_one_and_update({"status": "RUNNING", "ends_at": {"$lte": soon}, "low_time_notified": {"$ne": True}},
                                                               {"$set": {"low_time_notified": True}})
            n += 1
            if n % 15 == 0:
                await _expire_unpaid()
                ls = await live_settings()
                cutoff = _iso(_now() - timedelta(minutes=ls["max_live_minutes"]))
                for l in await db.live_sessions.find({"status": "LIVE", "started_at": {"$lte": cutoff}}, {"id": 1}).to_list(50):
                    await _end_live(l["id"], "ENDED", "Durée maximale atteinte")
                await db.live_viewers.delete_many({"last_seen": {"$lt": _iso(_now() - timedelta(hours=6))}})
        except Exception as e:  # keep the loop alive
            print("live_loop error:", e)
        await asyncio.sleep(1)


async def setup_live():
    await db.live_sessions.create_index([("status", 1), ("scheduled_at", 1)])
    await db.live_sessions.create_index("shop_id")
    await db.live_items.create_index([("shop_id", 1), ("date", 1)])
    await db.live_auctions.create_index([("live_id", 1), ("status", 1)])
    await db.live_auctions.create_index([("status", 1), ("ends_at", 1)])
    try:
        await db.live_auctions.create_index("live_id", unique=True, name="one_running_per_live",
                                            partialFilterExpression={"active_flag": True})
    except Exception as e:
        print("live index:", e)
    await db.live_bids.create_index([("auction_id", 1), ("at", 1)])
    await db.live_bids.create_index("user_id")
    await db.live_chat.create_index([("live_id", 1), ("seq", 1)])
    await db.live_viewers.create_index([("live_id", 1), ("key", 1)], unique=True)
    await db.live_events.create_index([("live_id", 1), ("seq", 1)])
    await db.live_reminders.create_index([("live_id", 1), ("user_id", 1)], unique=True)
    await db.live_blocked.create_index([("live_id", 1), ("user_id", 1)], unique=True)
    await db.live_moderators.create_index([("live_id", 1), ("user_id", 1)], unique=True)
    await db.orders.create_index([("live_id", 1)], sparse=True)
    asyncio.create_task(live_loop())
