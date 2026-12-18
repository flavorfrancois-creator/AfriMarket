"""Multidiffusion du Live Shopping (additif).

Architecture : le commerçant publie UNE source dans la salle LiveKit. LiveKit Egress (RoomComposite)
rend une page « overlay » Africashop (vidéo + bandeau d'enchère + QR code) et la pousse en RTMP(S)
vers chaque destination choisie (TikTok, Facebook, YouTube, RTMP perso). Les enchères restent sur Africashop.
WhatsApp Business (Cloud API) sert uniquement de canal de notification par modèles, avec consentement.
"""
import os
import re
import time
from datetime import datetime, timezone
from typing import List, Optional

import httpx
import jwt
from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from business import audit_log
from db import db, new_id, now_iso
from live import _live_or_404, _owner_live, livekit_cfg, live_settings
from messaging import send_message  # noqa: F401  (import kept for parity with other modules)
from rbac import require_module
from security import get_current_user, require_roles

router = APIRouter(prefix="/api/live-cast", tags=["live-cast"])
_cipher = Fernet(os.environ["EMAIL_ENCRYPTION_KEY"].encode())

PLATFORMS = {
    "tiktok": {"label": "TikTok LIVE", "url": "", "hint": "TikTok fournit l'URL du serveur et la clé de diffusion dans TikTok LIVE Studio / Live Center. L'accès RTMP est réservé aux comptes éligibles (≥ 1 000 abonnés, 18+ ans)."},
    "facebook": {"label": "Facebook LIVE", "url": "rtmps://live-api-s.facebook.com:443/rtmp/", "hint": "Facebook Live Producer > « Utiliser une clé de diffusion ». Copiez la clé (valable pour un seul direct)."},
    "youtube": {"label": "YouTube LIVE", "url": "rtmp://a.rtmp.youtube.com/live2", "hint": "YouTube Studio > Direct > Clé de stream. Le direct doit être activé sur la chaîne."},
    "custom": {"label": "RTMP personnalisé", "url": "", "hint": "Toute destination compatible RTMP/RTMPS."},
}
DEFAULT_CAST = {"enabled": True, "platforms": {"tiktok": True, "facebook": True, "youtube": True, "custom": True},
                "max_destinations": 4, "cost_per_minute_usd": 0.0, "provider": "livekit-egress",
                "whatsapp": {"enabled": False, "phone_number_id": "", "access_token": "", "language": "fr",
                             "templates": {"start": "", "reminder": "", "products": "", "results": ""}}}


def _enc(v: str) -> str:
    return _cipher.encrypt(v.encode()).decode()


def _dec(v: str) -> str:
    return _cipher.decrypt(v.encode()).decode()


async def cast_settings() -> dict:
    d = await db.platform_settings.find_one({"_id": "livecast"}) or {}
    d.pop("_id", None)
    out = {**DEFAULT_CAST, **d}
    out["platforms"] = {**DEFAULT_CAST["platforms"], **(d.get("platforms") or {})}
    out["whatsapp"] = {**DEFAULT_CAST["whatsapp"], **(d.get("whatsapp") or {})}
    out["whatsapp"]["templates"] = {**DEFAULT_CAST["whatsapp"]["templates"], **(out["whatsapp"].get("templates") or {})}
    return out


async def _log(live_id: Optional[str], kind: str, msg: str, **extra):
    await db.live_cast_logs.insert_one({"id": new_id(), "live_id": live_id, "kind": kind, "msg": msg[:500], "at": now_iso(), **extra})


# ---------------- LiveKit Egress (Twirp/HTTP) ----------------
async def _egress(method: str, body: dict) -> dict:
    c = await livekit_cfg()
    if not (c["url"] and c["key"] and c["secret"]):
        raise HTTPException(status_code=503, detail="LiveKit non configuré")
    now = int(time.time())
    tok = jwt.encode({"iss": c["key"], "nbf": now - 5, "exp": now + 600, "video": {"roomRecord": True}}, c["secret"], algorithm="HS256")
    base = re.sub(r"^ws", "http", c["url"]).rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=25) as cl:
            r = await cl.post(f"{base}/twirp/livekit.Egress/{method}", json=body, headers={"Authorization": f"Bearer {tok}"})
    except httpx.HTTPError as e:
        await _log(None, "egress_error", f"{method}: {e}")
        raise HTTPException(status_code=502, detail="Service de multidiffusion injoignable")
    if r.status_code >= 400:
        try:
            msg = r.json().get("msg") or r.text
        except Exception:
            msg = r.text
        await _log(None, "egress_error", f"{method}: {r.status_code} {msg}")
        raise HTTPException(status_code=502, detail=f"LiveKit Egress : {msg[:200]}")
    return r.json()


def _stream_url(d: dict) -> str:
    return d["rtmp_url"].rstrip("/") + "/" + _dec(d["stream_key"])


# ---------------- models ----------------
class DestIn(BaseModel):
    platform: str
    name: str = Field("", max_length=80)
    account: str = Field("", max_length=120)
    rtmp_url: str = Field("", max_length=300)
    stream_key: str = Field("", max_length=500)
    authorized: bool = True


def _pub(d: dict) -> dict:
    k = _dec(d["stream_key"]) if d.get("stream_key") else ""
    return {"id": d["id"], "platform": d["platform"], "label": PLATFORMS[d["platform"]]["label"], "name": d.get("name") or "",
            "account": d.get("account") or "", "rtmp_url": d["rtmp_url"], "key_hint": ("••••" + k[-4:]) if k else "",
            "connected": bool(k), "authorized": d.get("authorized", True), "key_rotated_at": d.get("key_rotated_at"),
            "created_at": d.get("created_at")}


def _check_url(u: str):
    if not re.match(r"^rtmps?://[^\s/]+(:\d+)?(/\S*)?$", u):
        raise HTTPException(status_code=400, detail="URL RTMP invalide (rtmp:// ou rtmps://)")


# ---------------- merchant: destinations ----------------
@router.get("/platforms")
async def platforms(user: dict = Depends(require_roles("MERCHANT"))):
    s = await cast_settings()
    return {"enabled": s["enabled"], "platforms": [{"id": k, **v, "allowed": bool(s["platforms"].get(k))} for k, v in PLATFORMS.items()],
            "whatsapp": s["whatsapp"]["enabled"]}


@router.get("/m/destinations")
async def my_destinations(user: dict = Depends(require_roles("MERCHANT"))):
    return [_pub(d) for d in await db.live_destinations.find({"owner_id": user["id"]}, {"_id": 0}).sort("created_at", 1).to_list(50)]


@router.post("/m/destinations")
async def add_destination(req: DestIn, user: dict = Depends(require_roles("MERCHANT"))):
    s = await cast_settings()
    if req.platform not in PLATFORMS or not s["platforms"].get(req.platform):
        raise HTTPException(status_code=400, detail="Plateforme indisponible")
    url = req.rtmp_url.strip() or PLATFORMS[req.platform]["url"]
    _check_url(url)
    if not req.stream_key.strip():
        raise HTTPException(status_code=400, detail="Clé de diffusion requise")
    if await db.live_destinations.count_documents({"owner_id": user["id"]}) >= 10:
        raise HTTPException(status_code=400, detail="10 destinations maximum")
    d = {"id": new_id(), "owner_id": user["id"], "platform": req.platform, "name": req.name.strip() or PLATFORMS[req.platform]["label"],
         "account": req.account.strip(), "rtmp_url": url, "stream_key": _enc(req.stream_key.strip()), "authorized": req.authorized,
         "created_at": now_iso(), "key_rotated_at": now_iso()}
    await db.live_destinations.insert_one(d)
    await audit_log(user, "LIVE_DEST_ADD", "live_destination", d["id"], None, req.platform)
    return _pub(d)


@router.put("/m/destinations/{did}")
async def edit_destination(did: str, req: DestIn, user: dict = Depends(require_roles("MERCHANT"))):
    d = await db.live_destinations.find_one({"id": did, "owner_id": user["id"]})
    if not d:
        raise HTTPException(status_code=404, detail="Destination introuvable")
    upd = {"name": req.name.strip() or d["name"], "account": req.account.strip(), "authorized": req.authorized}
    if req.rtmp_url.strip():
        _check_url(req.rtmp_url.strip())
        upd["rtmp_url"] = req.rtmp_url.strip()
    if req.stream_key.strip():  # rotation de clé
        upd.update({"stream_key": _enc(req.stream_key.strip()), "key_rotated_at": now_iso()})
    await db.live_destinations.update_one({"id": did}, {"$set": upd})
    return _pub(await db.live_destinations.find_one({"id": did}))


@router.delete("/m/destinations/{did}")
async def delete_destination(did: str, user: dict = Depends(require_roles("MERCHANT"))):
    r = await db.live_destinations.delete_one({"id": did, "owner_id": user["id"]})
    if not r.deleted_count:
        raise HTTPException(status_code=404, detail="Destination introuvable")
    return {"ok": True}


# ---------------- merchant: casting ----------------
class CastStart(BaseModel):
    destination_ids: List[str] = Field(min_length=1)
    layout: str = "horizontal"          # horizontal / vertical


async def _active_cast(live_id: str) -> Optional[dict]:
    return await db.live_casts.find_one({"live_id": live_id, "status": "ACTIVE"}, {"_id": 0})


@router.post("/m/lives/{live_id}/start")
async def start_cast(live_id: str, req: CastStart, user: dict = Depends(require_roles("MERCHANT"))):
    live = await _owner_live(user, live_id)
    s = await cast_settings()
    if not s["enabled"]:
        raise HTTPException(status_code=403, detail="La multidiffusion est désactivée par l'administrateur")
    if live["status"] != "LIVE":
        raise HTTPException(status_code=409, detail="Démarrez d'abord le live sur Africashop")
    if req.layout not in ("horizontal", "vertical"):
        raise HTTPException(status_code=400, detail="Format invalide")
    if await _active_cast(live_id):
        raise HTTPException(status_code=409, detail="Une multidiffusion est déjà active")
    ids = list(dict.fromkeys(req.destination_ids))[:s["max_destinations"]]
    dests = await db.live_destinations.find({"id": {"$in": ids}, "owner_id": user["id"]}, {"_id": 0}).to_list(20)
    dests = [d for d in dests if d.get("authorized", True) and s["platforms"].get(d["platform"])]
    if not dests:
        raise HTTPException(status_code=400, detail="Aucune destination autorisée sélectionnée")
    base = os.environ.get("FRONTEND_URL", "https://africashop.win").rstrip("/")
    res = await _egress("StartRoomCompositeEgress", {
        "room_name": live["room"], "custom_base_url": f"{base}/live-overlay/{live_id}?layout={req.layout}",
        "preset": "PORTRAIT_H264_720P_30" if req.layout == "vertical" else "H264_720P_30",
        "stream_outputs": [{"protocol": "RTMP", "urls": [_stream_url(d) for d in dests]}]})
    cast = {"id": new_id(), "live_id": live_id, "owner_id": user["id"], "shop_id": live["shop_id"], "egress_id": res.get("egressId") or res.get("egress_id"),
            "layout": req.layout, "status": "ACTIVE", "started_at": now_iso(), "order": [d["id"] for d in dests],
            "dests": {d["id"]: {"platform": d["platform"], "name": d["name"], "enabled": True} for d in dests},
            "cost_per_minute_usd": s["cost_per_minute_usd"]}
    await db.live_casts.insert_one(cast)
    await _log(live_id, "cast_start", f"{len(dests)} destination(s), {req.layout}", owner_id=user["id"])
    return await cast_status(live_id, user)


def _map_status(code: str) -> str:
    return {"STREAM_STARTING": "PENDING", "STREAM_ACTIVE": "ACTIVE", "STREAM_FINISHED": "ENDED", "STREAM_FAILED": "ERROR"}.get(code, "PENDING")


@router.get("/m/lives/{live_id}")
async def cast_status(live_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _owner_live(user, live_id)
    cast = await db.live_casts.find_one({"live_id": live_id}, {"_id": 0}, sort=[("started_at", -1)])
    if not cast:
        return {"cast": None}
    results = []
    if cast["status"] == "ACTIVE":
        try:
            info = (await _egress("ListEgress", {"egress_id": cast["egress_id"]})).get("items") or []
            if info:
                e = info[0]
                results = (e.get("streamResults") or e.get("stream_results") or [])
                if not results:
                    results = (((e.get("stream") or {}).get("info")) or [])
                if (e.get("status") or "").endswith(("COMPLETE", "FAILED", "ABORTED", "LIMIT_REACHED")):
                    await db.live_casts.update_one({"id": cast["id"]}, {"$set": {"status": "ENDED", "ended_at": now_iso()}})
                    cast["status"] = "ENDED"
        except HTTPException:
            pass
    latest = {}
    for i, did in enumerate(cast["order"]):
        if i < len(results):
            latest[did] = results[i]
    out = []
    for did, d in cast["dests"].items():
        r = latest.get(did)
        st = "ENDED" if cast["status"] != "ACTIVE" else ("DISABLED" if not d["enabled"] else _map_status((r or {}).get("status", "")))
        err = (r or {}).get("error") or ""
        if st == "ERROR" and err and not d.get("err_logged"):
            await _log(live_id, "dest_error", f"{d['platform']}: {err}", destination_id=did)
            await db.live_casts.update_one({"id": cast["id"]}, {"$set": {f"dests.{did}.err_logged": True}})
        out.append({"id": did, "platform": d["platform"], "name": d["name"], "status": st, "error": err})
    return {"cast": {"id": cast["id"], "status": cast["status"], "layout": cast["layout"], "started_at": cast["started_at"], "destinations": out}}


@router.post("/m/lives/{live_id}/destinations/{did}/{action}")
async def toggle_dest(live_id: str, did: str, action: str, user: dict = Depends(require_roles("MERCHANT"))):
    """Désactive/réactive une destination sans interrompre les autres."""
    await _owner_live(user, live_id)
    cast = await _active_cast(live_id)
    if not cast or did not in cast["dests"] or action not in ("disable", "enable"):
        raise HTTPException(status_code=404, detail="Destination introuvable")
    d = await db.live_destinations.find_one({"id": did, "owner_id": user["id"]})
    if not d:
        raise HTTPException(status_code=404, detail="Destination introuvable")
    if action == "disable":
        await _egress("UpdateStream", {"egress_id": cast["egress_id"], "remove_output_urls": [_stream_url(d)]})
        await db.live_casts.update_one({"id": cast["id"]}, {"$set": {f"dests.{did}.enabled": False}})
    else:
        await _egress("UpdateStream", {"egress_id": cast["egress_id"], "add_output_urls": [_stream_url(d)]})
        await db.live_casts.update_one({"id": cast["id"]}, {"$set": {f"dests.{did}.enabled": True, f"dests.{did}.err_logged": False},
                                                            "$push": {"order": did}})
    return await cast_status(live_id, user)


async def stop_for_live(live_id: str):
    cast = await _active_cast(live_id)
    if not cast:
        return
    try:
        await _egress("StopEgress", {"egress_id": cast["egress_id"]})
    except HTTPException:
        pass
    try:
        started = datetime.fromisoformat(cast["started_at"].replace("Z", "+00:00"))
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        minutes = max(0.0, (datetime.now(timezone.utc) - started).total_seconds() / 60)
    except Exception:
        minutes = 0.0
    await db.live_casts.update_one({"id": cast["id"]}, {"$set": {"status": "ENDED", "ended_at": now_iso(), "minutes": round(minutes, 1),
                                                                 "cost_usd": round(minutes * float(cast.get("cost_per_minute_usd") or 0), 2)}})
    await _log(live_id, "cast_stop", f"{minutes:.1f} min")


@router.post("/m/lives/{live_id}/stop")
async def stop_cast(live_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _owner_live(user, live_id)
    if not await _active_cast(live_id):
        raise HTTPException(status_code=409, detail="Aucune multidiffusion active")
    await stop_for_live(live_id)
    return {"ok": True}


# ---------------- WhatsApp Business (Cloud API, modèles + consentement) ----------------
class OptIn(BaseModel):
    live_id: str
    enabled: bool = True
    phone: str = Field("", max_length=30)


@router.post("/whatsapp/optin")
async def wa_optin(req: OptIn, user: dict = Depends(get_current_user)):
    live = await _live_or_404(req.live_id)
    phone = re.sub(r"[^\d]", "", req.phone or user.get("phone") or "")
    if req.enabled and not 8 <= len(phone) <= 15:
        raise HTTPException(status_code=400, detail="Numéro WhatsApp invalide (format international, ex. 243XXXXXXXXX)")
    await db.live_wa_optin.update_one({"user_id": user["id"], "shop_id": live["shop_id"]},
                                      {"$set": {"enabled": req.enabled, "phone": phone, "at": now_iso()}}, upsert=True)
    return {"enabled": req.enabled}


@router.get("/whatsapp/optin/{live_id}")
async def wa_optin_state(live_id: str, user: dict = Depends(get_current_user)):
    live = await _live_or_404(live_id)
    o = await db.live_wa_optin.find_one({"user_id": user["id"], "shop_id": live["shop_id"]})
    return {"enabled": bool(o and o.get("enabled"))}


class WaReq(BaseModel):
    kind: str   # start / reminder / products / results


@router.post("/m/lives/{live_id}/whatsapp")
async def wa_announce(live_id: str, req: WaReq, user: dict = Depends(require_roles("MERCHANT"))):
    live = await _owner_live(user, live_id)
    s = (await cast_settings())["whatsapp"]
    tpl = s["templates"].get(req.kind)
    if not (s["enabled"] and s["phone_number_id"] and s["access_token"] and tpl):
        raise HTTPException(status_code=503, detail="WhatsApp Business non configuré (ou modèle manquant) par l'administrateur")
    base = os.environ.get("FRONTEND_URL", "https://africashop.win").rstrip("/")
    shop = await db.shops.find_one({"id": live["shop_id"]}, {"name": 1}) or {}
    if req.kind == "results":
        sold = [a async for a in db.live_auctions.find({"live_id": live_id, "result": "SOLD"}, {"name": 1, "current_price": 1, "currency": 1})]
        detail = "; ".join(f"{a['name']} {a['current_price']:g} {a.get('currency') or ''}" for a in sold[:5]) or "Aucune vente"
    elif req.kind == "products":
        items = await db.live_items.find({"id": {"$in": live.get("item_ids") or []}}, {"name": 1}).to_list(5)
        detail = ", ".join(i["name"] for i in items) or "Articles du jour"
    else:
        detail = live.get("title", "")
    params = [shop.get("name", ""), live.get("title", ""), f"{base}/live/{live_id}", detail[:200]]
    sent = failed = 0
    month = now_iso()[:7]
    if await db.live_wa_log.count_documents({"live_id": live_id, "kind": req.kind, "month": month}) >= 5:
        raise HTTPException(status_code=429, detail="Trop d'envois pour ce live")
    recips = await db.live_wa_optin.find({"shop_id": live["shop_id"], "enabled": True}, {"phone": 1}).to_list(500)
    async with httpx.AsyncClient(timeout=15) as cl:
        for rcp in recips:
            body = {"messaging_product": "whatsapp", "to": rcp["phone"], "type": "template",
                    "template": {"name": tpl, "language": {"code": s["language"]},
                                 "components": [{"type": "body", "parameters": [{"type": "text", "text": p or "-"} for p in params]}]}}
            try:
                r = await cl.post(f"https://graph.facebook.com/v21.0/{s['phone_number_id']}/messages", json=body,
                                  headers={"Authorization": f"Bearer {s['access_token']}"})
                if r.status_code < 300:
                    sent += 1
                else:
                    failed += 1
                    if failed <= 3:
                        await _log(live_id, "wa_error", r.text[:300])
            except httpx.HTTPError as e:
                failed += 1
                await _log(live_id, "wa_error", str(e))
    await db.live_wa_log.insert_one({"id": new_id(), "live_id": live_id, "kind": req.kind, "month": month, "sent": sent, "failed": failed, "at": now_iso()})
    return {"sent": sent, "failed": failed, "recipients": len(recips)}


# ---------------- admin ----------------
def _admin_view(s: dict) -> dict:
    s = {**s, "whatsapp": {**s["whatsapp"], "token_set": bool(s["whatsapp"].get("access_token")), "access_token": ""}}
    return s


@router.get("/admin")
async def admin_get(user: dict = Depends(require_module("live"))):
    s = await cast_settings()
    casts = await db.live_casts.find({}, {"_id": 0}).sort("started_at", -1).to_list(2000)
    logs = await db.live_cast_logs.find({"kind": {"$in": ["egress_error", "dest_error", "wa_error"]}}, {"_id": 0}).sort("at", -1).to_list(50)
    by_p = {}
    for c in casts:
        for d in c["dests"].values():
            by_p[d["platform"]] = by_p.get(d["platform"], 0) + 1
    wa = await db.live_wa_log.aggregate([{"$group": {"_id": None, "sent": {"$sum": "$sent"}, "failed": {"$sum": "$failed"}}}]).to_list(1)
    return {"settings": _admin_view(s), "platforms": {k: v["label"] for k, v in PLATFORMS.items()},
            "stats": {"casts": len(casts), "active": sum(1 for c in casts if c["status"] == "ACTIVE"),
                      "minutes": round(sum(c.get("minutes", 0) for c in casts), 1), "cost_usd": round(sum(c.get("cost_usd", 0) for c in casts), 2),
                      "by_platform": by_p, "wa_sent": (wa[0]["sent"] if wa else 0), "wa_failed": (wa[0]["failed"] if wa else 0)},
            "errors": logs}


@router.put("/admin")
async def admin_put(body: dict, user: dict = Depends(require_module("live"))):
    cur = await cast_settings()
    upd = {}
    if "enabled" in body:
        upd["enabled"] = bool(body["enabled"])
    if isinstance(body.get("platforms"), dict):
        upd["platforms"] = {k: bool(body["platforms"].get(k)) for k in PLATFORMS}
    if "max_destinations" in body:
        upd["max_destinations"] = max(1, min(10, int(body["max_destinations"])))
    if "cost_per_minute_usd" in body:
        upd["cost_per_minute_usd"] = max(0.0, float(body["cost_per_minute_usd"] or 0))
    w = body.get("whatsapp")
    if isinstance(w, dict):
        nw = {**cur["whatsapp"]}
        for k in ("enabled", "phone_number_id", "language"):
            if k in w:
                nw[k] = bool(w[k]) if k == "enabled" else str(w[k]).strip()[:60]
        if str(w.get("access_token", "")).strip():
            nw["access_token"] = str(w["access_token"]).strip()[:600]
        if isinstance(w.get("templates"), dict):
            nw["templates"] = {k: str(w["templates"].get(k, "")).strip()[:80] for k in DEFAULT_CAST["whatsapp"]["templates"]}
        upd["whatsapp"] = nw
    await db.platform_settings.update_one({"_id": "livecast"}, {"$set": upd}, upsert=True)
    await audit_log(user, "LIVECAST_SETTINGS", "settings", "livecast", None, str(list(upd)))
    return _admin_view(await cast_settings())


async def setup_cast():
    await db.live_destinations.create_index([("owner_id", 1)])
    await db.live_casts.create_index([("live_id", 1), ("status", 1)])
    await db.live_wa_optin.create_index([("user_id", 1), ("shop_id", 1)], unique=True)
