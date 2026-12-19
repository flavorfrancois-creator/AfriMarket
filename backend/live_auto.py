"""Live automatique (additif au module Live Shopping).

Lot 1 : bibliothèque vidéo (stockage objet compatible S3, upload direct par URL pré-signée, contrôle ffprobe),
playlists de vente, programmation des émissions. Chaque émission automatique crée une session `live_sessions`
(mode AUTO) + un document `automated_live_sessions` + une tâche `automated_live_jobs` consommée par le moteur.
"""
import asyncio
import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from zoneinfo import ZoneInfo

import boto3
from botocore.config import Config
from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from business import audit_log
from db import db, new_id, now_iso
from live import _check_shop_can_live, _iso, _my_shop, _now, live_settings
from rbac import require_module
from security import require_roles

router = APIRouter(prefix="/api/live-auto", tags=["live-auto"])
_cipher = Fernet(os.environ["EMAIL_ENCRYPTION_KEY"].encode())

EXT = {"mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm"}
DEFAULT_STORAGE = {"endpoint": "", "region": "auto", "bucket": "", "access_key": "", "secret_key": "",
                   "max_mb": 500, "max_seconds": 600, "min_height": 360}
UNSOLD = ("END_OF_PLAYLIST", "RETRY_NOW", "CATALOG", "STOP")


# ---------------- storage ----------------
async def storage_cfg() -> dict:
    d = await db.platform_settings.find_one({"_id": "livestorage"}) or {}
    d.pop("_id", None)
    out = {**DEFAULT_STORAGE, **d}
    sk = d.get("secret_enc")
    out["secret_key"] = _cipher.decrypt(sk.encode()).decode() if sk else ""
    return out


def _client(c: dict):
    return boto3.client("s3", endpoint_url=c["endpoint"] or None, region_name=c["region"] or "auto",
                        aws_access_key_id=c["access_key"], aws_secret_access_key=c["secret_key"],
                        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}))


async def _ready_storage() -> dict:
    c = await storage_cfg()
    if not (c["bucket"] and c["access_key"] and c["secret_key"]):
        raise HTTPException(status_code=503, detail="Le stockage vidéo n'est pas configuré par l'administrateur")
    return c


def presign(c: dict, method: str, key: str, content_type: Optional[str] = None, expires: int = 3600) -> str:
    params = {"Bucket": c["bucket"], "Key": key}
    if content_type:
        params["ContentType"] = content_type
    return _client(c).generate_presigned_url("put_object" if method == "PUT" else "get_object", Params=params, ExpiresIn=expires)


async def auto_limits() -> dict:
    d = await db.platform_settings.find_one({"_id": "autolimits"}) or {}
    return {"max_total_minutes": int(d.get("max_total_minutes", 720)), "max_concurrent": int(d.get("max_concurrent", 20)),
            "max_server_publishers": int(d.get("max_server_publishers", 5))}


async def alog(auto_id: str, kind: str, msg: str, level: str = "info", **extra):
    await db.automated_live_events.insert_one({"id": new_id(), "auto_id": auto_id, "kind": kind, "msg": msg[:500],
                                               "level": level, "at": now_iso(), **extra})


# ---------------- video library ----------------
class PresignReq(BaseModel):
    shop_id: str
    filename: str = Field(min_length=1, max_length=200)
    size: int = Field(gt=0)
    product_id: Optional[str] = None
    title: str = ""
    replace_id: Optional[str] = None


class VideoPatch(BaseModel):
    title: Optional[str] = Field(None, max_length=120)
    description: Optional[str] = Field(None, max_length=2000)
    present_seconds: Optional[int] = Field(None, ge=5, le=3600)
    product_id: Optional[str] = None
    order: Optional[int] = None


async def _my_video(user: dict, vid: str) -> dict:
    v = await db.product_videos.find_one({"id": vid}, {"_id": 0})
    if not v or v["owner_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Vidéo introuvable")
    return v


async def _check_product(shop_id: str, product_id: Optional[str]):
    if product_id and not await db.products.find_one({"id": product_id, "shop_id": shop_id}, {"id": 1}):
        raise HTTPException(status_code=404, detail="Produit introuvable dans votre boutique")


@router.post("/m/videos/presign")
async def video_presign(req: PresignReq, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_shop(user, req.shop_id)
    c = await _ready_storage()
    ext = req.filename.rsplit(".", 1)[-1].lower() if "." in req.filename else ""
    if ext not in EXT:
        raise HTTPException(status_code=400, detail="Format non pris en charge (MP4, MOV ou WEBM)")
    if req.size > c["max_mb"] * 1024 * 1024:
        raise HTTPException(status_code=400, detail=f"Fichier trop volumineux (maximum {c['max_mb']} Mo)")
    await _check_product(req.shop_id, req.product_id)
    if req.replace_id:
        await _my_video(user, req.replace_id)
    vid = new_id()
    key = f"live-videos/{req.shop_id}/{vid}.{ext}"
    doc = {"id": vid, "owner_id": user["id"], "shop_id": req.shop_id, "product_id": req.product_id, "key": key,
           "filename": req.filename[:200], "ext": ext, "size": req.size, "status": "UPLOADING", "meta": {}, "error": "",
           "title": (req.title or req.filename.rsplit(".", 1)[0])[:120], "description": "", "present_seconds": None,
           "order": await db.product_videos.count_documents({"shop_id": req.shop_id}), "replace_id": req.replace_id,
           "created_at": now_iso()}
    await db.product_videos.insert_one(doc)
    url = await asyncio.to_thread(presign, c, "PUT", key, EXT[ext])
    return {"id": vid, "upload_url": url, "content_type": EXT[ext]}


def _probe(url: str) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", url],
                         capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise ValueError("Fichier vidéo illisible")
    j = json.loads(out.stdout)
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in j.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not v:
        raise ValueError("Aucune piste vidéo détectée")
    return {"duration": round(float(j.get("format", {}).get("duration") or v.get("duration") or 0), 1),
            "width": int(v.get("width") or 0), "height": int(v.get("height") or 0), "vcodec": v.get("codec_name"),
            "acodec": a.get("codec_name") if a else None, "has_audio": bool(a),
            "audio_bitrate": int(a.get("bit_rate") or 0) if a else 0, "container": j.get("format", {}).get("format_name", "")}


async def _process(vid: str):
    v = await db.product_videos.find_one({"id": vid})
    c = await storage_cfg()
    try:
        client = _client(c)
        head = await asyncio.to_thread(lambda: client.head_object(Bucket=c["bucket"], Key=v["key"]))
        size = int(head["ContentLength"])
        if size > c["max_mb"] * 1024 * 1024:
            raise ValueError(f"Fichier trop volumineux (maximum {c['max_mb']} Mo)")
        url = await asyncio.to_thread(presign, c, "GET", v["key"])
        m = await asyncio.to_thread(_probe, url)
        if m["duration"] <= 0 or m["duration"] > c["max_seconds"]:
            raise ValueError(f"Durée invalide (maximum {c['max_seconds']} s)")
        if m["height"] < c["min_height"]:
            raise ValueError(f"Résolution trop faible (minimum {c['min_height']}p)")
        m["size"] = size
        m["audio_ok"] = bool(m["has_audio"] and m["audio_bitrate"] >= 48000 or (m["has_audio"] and not m["audio_bitrate"]))
        m["compatible"] = m["vcodec"] == "h264" and m["acodec"] in ("aac", None) and m["height"] <= 1080 and v["ext"] == "mp4"
        m["needs_transcode"] = not m["compatible"]
        upd = {"status": "READY", "meta": m, "error": "", "size": size}
        if not v.get("present_seconds"):
            upd["present_seconds"] = int(m["duration"]) or 30
        await db.product_videos.update_one({"id": vid}, {"$set": upd})
        if v.get("replace_id"):
            old = await db.product_videos.find_one({"id": v["replace_id"]})
            if old:
                await db.product_videos.update_one({"id": vid}, {"$set": {"order": old.get("order", 0), "product_id": v.get("product_id") or old.get("product_id")}})
                await _delete_video_doc(old)
    except Exception as e:
        msg = str(e)[:200] or "Vérification impossible"
        await db.product_videos.update_one({"id": vid}, {"$set": {"status": "REJECTED", "error": msg}})


@router.post("/m/videos/{vid}/complete")
async def video_complete(vid: str, user: dict = Depends(require_roles("MERCHANT"))):
    v = await _my_video(user, vid)
    claimed = await db.product_videos.find_one_and_update({"id": vid, "status": "UPLOADING"}, {"$set": {"status": "PROCESSING"}})
    if not claimed:
        return v
    await _ready_storage()
    await _process(vid)
    return await db.product_videos.find_one({"id": vid}, {"_id": 0})


@router.get("/m/videos")
async def videos(shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_shop(user, shop_id)
    return await db.product_videos.find({"shop_id": shop_id, "status": {"$ne": "UPLOADING"}}, {"_id": 0, "key": 0}).sort("order", 1).to_list(500)


@router.get("/m/videos/{vid}/play")
async def video_play(vid: str, user: dict = Depends(require_roles("MERCHANT"))):
    v = await _my_video(user, vid)
    c = await _ready_storage()
    return {"url": await asyncio.to_thread(presign, c, "GET", v["key"], None, 3600)}


@router.put("/m/videos/{vid}")
async def video_patch(vid: str, req: VideoPatch, user: dict = Depends(require_roles("MERCHANT"))):
    v = await _my_video(user, vid)
    upd = {k: x for k, x in req.model_dump().items() if x is not None}
    if "product_id" in upd:
        await _check_product(v["shop_id"], upd["product_id"] or None)
        upd["product_id"] = upd["product_id"] or None
    if upd:
        await db.product_videos.update_one({"id": vid}, {"$set": upd})
    return await db.product_videos.find_one({"id": vid}, {"_id": 0, "key": 0})


async def _delete_video_doc(v: dict):
    c = await storage_cfg()
    try:
        await asyncio.to_thread(lambda: _client(c).delete_object(Bucket=c["bucket"], Key=v["key"]))
    except Exception:
        pass
    await db.product_videos.delete_one({"id": v["id"]})


@router.delete("/m/videos/{vid}")
async def video_delete(vid: str, user: dict = Depends(require_roles("MERCHANT"))):
    v = await _my_video(user, vid)
    if await db.automated_live_playlist_items.find_one({"video_id": vid}):
        raise HTTPException(status_code=409, detail="Cette vidéo est utilisée dans une playlist")
    if await db.automated_live_sessions.find_one({"state": {"$in": ["SCHEDULED", "STARTING", "LIVE", "PAUSED"]}, "items.video_id": vid}):
        raise HTTPException(status_code=409, detail="Cette vidéo est utilisée par une émission programmée")
    await _delete_video_doc(v)
    return {"ok": True}


# ---------------- playlists ----------------
class PlaylistIn(BaseModel):
    shop_id: Optional[str] = None
    name: str = Field(min_length=2, max_length=100)
    template: bool = False


class PlItemIn(BaseModel):
    video_id: str
    product_id: Optional[str] = None
    name: Optional[str] = Field(None, max_length=120)
    description: Optional[str] = Field(None, max_length=2000)
    image: Optional[str] = None
    currency: Optional[str] = None
    mode: str = "AUCTION"                       # AUCTION / DIRECT
    start_price: Optional[float] = Field(None, gt=0)
    reserve_price: Optional[float] = Field(None, gt=0)
    increment: Optional[float] = Field(None, gt=0)
    tiers: List[dict] = []
    duration_seconds: int = Field(120, ge=20, le=7200)
    extension_seconds: int = Field(15, ge=0, le=300)
    buy_now_price: Optional[float] = Field(None, gt=0)
    qty: int = Field(1, ge=1, le=10000)
    max_winners: int = Field(1, ge=1, le=1000)
    payment_deadline_minutes: Optional[int] = Field(None, ge=5, le=10080)
    present_seconds: Optional[int] = Field(None, ge=5, le=3600)
    on_demand: bool = False
    delivery_days: Optional[int] = Field(None, ge=0, le=365)
    supply_days: Optional[int] = Field(None, ge=0, le=365)
    conditions: str = Field("", max_length=1000)


async def _my_playlist(user: dict, pid: str) -> dict:
    p = await db.automated_live_playlists.find_one({"id": pid}, {"_id": 0})
    if not p or p["owner_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Playlist introuvable")
    return p


async def _build_item(p: dict, req: PlItemIn) -> dict:
    v = await db.product_videos.find_one({"id": req.video_id, "shop_id": p["shop_id"]}, {"_id": 0, "key": 0})
    if not v:
        raise HTTPException(status_code=404, detail="Vidéo introuvable dans votre bibliothèque")
    d = req.model_dump()
    shop = await db.shops.find_one({"id": p["shop_id"]}, {"currency": 1})
    prod = None
    pid = req.product_id or v.get("product_id")
    if pid:
        prod = await db.products.find_one({"id": pid, "shop_id": p["shop_id"]}, {"_id": 0})
        if not prod:
            raise HTTPException(status_code=404, detail="Produit introuvable dans votre boutique")
    d["product_id"] = pid
    d["name"] = (req.name or (prod or {}).get("name") or v.get("title") or "").strip()
    if not d["name"]:
        raise HTTPException(status_code=400, detail="Nom du produit requis")
    d["description"] = req.description if req.description is not None else ((prod or {}).get("description", "")[:2000] or v.get("description", ""))
    imgs = (prod or {}).get("images") or []
    d["image"] = req.image or (prod or {}).get("image") or (imgs[0] if imgs else "")
    d["currency"] = req.currency or (prod or {}).get("currency") or (shop or {}).get("currency")
    if req.mode not in ("AUCTION", "DIRECT"):
        raise HTTPException(status_code=400, detail="Mode invalide")
    price = req.start_price or (prod or {}).get("price")
    if not price or price <= 0:
        raise HTTPException(status_code=400, detail="Prix de départ requis")
    d["start_price"] = float(price)
    if req.buy_now_price and req.buy_now_price <= d["start_price"] and req.mode == "AUCTION":
        raise HTTPException(status_code=400, detail="Le prix d'achat immédiat doit dépasser le prix de départ")
    if req.reserve_price and req.reserve_price < d["start_price"]:
        raise HTTPException(status_code=400, detail="La réserve ne peut pas être inférieure au prix de départ")
    if req.max_winners > req.qty:
        raise HTTPException(status_code=400, detail="Le nombre de gagnants dépasse la quantité")
    if not req.on_demand:
        if not prod:
            raise HTTPException(status_code=400, detail="Article hors catalogue : cochez « sur commande »")
        if req.qty > int(prod.get("stock", 0) or 0):
            raise HTTPException(status_code=400, detail=f"Quantité supérieure au stock disponible ({prod.get('stock', 0)})")
    d["present_seconds"] = req.present_seconds or v.get("present_seconds") or int((v.get("meta") or {}).get("duration") or 30)
    d["video_title"] = v.get("title", "")
    d["video_duration"] = (v.get("meta") or {}).get("duration")
    return d


@router.get("/m/playlists")
async def playlists(shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_shop(user, shop_id)
    rows = await db.automated_live_playlists.find({"shop_id": shop_id}, {"_id": 0}).sort("created_at", -1).to_list(200)
    for r in rows:
        r["count"] = await db.automated_live_playlist_items.count_documents({"playlist_id": r["id"]})
    return rows


@router.post("/m/playlists")
async def playlist_create(req: PlaylistIn, shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_shop(user, shop_id)
    p = {"id": new_id(), "shop_id": shop_id, "owner_id": user["id"], "name": req.name.strip(), "template": req.template,
         "created_at": now_iso(), "updated_at": now_iso()}
    await db.automated_live_playlists.insert_one(p)
    p.pop("_id", None)
    return p


@router.get("/m/playlists/{pid}")
async def playlist_get(pid: str, user: dict = Depends(require_roles("MERCHANT"))):
    p = await _my_playlist(user, pid)
    p["items"] = await db.automated_live_playlist_items.find({"playlist_id": pid}, {"_id": 0}).sort("position", 1).to_list(300)
    return p


@router.put("/m/playlists/{pid}")
async def playlist_rename(pid: str, req: PlaylistIn, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_playlist(user, pid)
    await db.automated_live_playlists.update_one({"id": pid}, {"$set": {"name": req.name.strip(), "template": req.template, "updated_at": now_iso()}})
    return {"ok": True}


@router.delete("/m/playlists/{pid}")
async def playlist_delete(pid: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_playlist(user, pid)
    await db.automated_live_playlist_items.delete_many({"playlist_id": pid})
    await db.automated_live_playlists.delete_one({"id": pid})
    return {"ok": True}


@router.post("/m/playlists/{pid}/duplicate")
async def playlist_duplicate(pid: str, user: dict = Depends(require_roles("MERCHANT"))):
    p = await _my_playlist(user, pid)
    n = {**p, "id": new_id(), "name": f"{p['name']} (copie)", "created_at": now_iso(), "updated_at": now_iso()}
    await db.automated_live_playlists.insert_one(n)
    for it in await db.automated_live_playlist_items.find({"playlist_id": pid}, {"_id": 0}).sort("position", 1).to_list(300):
        await db.automated_live_playlist_items.insert_one({**it, "id": new_id(), "playlist_id": n["id"]})
    return {"id": n["id"]}


@router.post("/m/playlists/{pid}/items")
async def item_add(pid: str, req: PlItemIn, user: dict = Depends(require_roles("MERCHANT"))):
    p = await _my_playlist(user, pid)
    if await db.automated_live_playlist_items.count_documents({"playlist_id": pid}) >= 200:
        raise HTTPException(status_code=400, detail="Maximum 200 produits par playlist")
    it = {**await _build_item(p, req), "id": new_id(), "playlist_id": pid, "shop_id": p["shop_id"],
          "position": await db.automated_live_playlist_items.count_documents({"playlist_id": pid}), "status": "PENDING"}
    await db.automated_live_playlist_items.insert_one(it)
    it.pop("_id", None)
    return it


async def _my_item(user: dict, pid: str, iid: str):
    p = await _my_playlist(user, pid)
    it = await db.automated_live_playlist_items.find_one({"id": iid, "playlist_id": pid}, {"_id": 0})
    if not it:
        raise HTTPException(status_code=404, detail="Produit introuvable")
    return p, it


@router.put("/m/playlists/{pid}/items/{iid}")
async def item_update(pid: str, iid: str, req: PlItemIn, user: dict = Depends(require_roles("MERCHANT"))):
    p, it = await _my_item(user, pid, iid)
    d = await _build_item(p, req)
    await db.automated_live_playlist_items.update_one({"id": iid}, {"$set": d})
    return {**it, **d}


@router.delete("/m/playlists/{pid}/items/{iid}")
async def item_delete(pid: str, iid: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_item(user, pid, iid)
    await db.automated_live_playlist_items.delete_one({"id": iid})
    for n, it in enumerate(await db.automated_live_playlist_items.find({"playlist_id": pid}, {"id": 1}).sort("position", 1).to_list(300)):
        await db.automated_live_playlist_items.update_one({"id": it["id"]}, {"$set": {"position": n}})
    return {"ok": True}


@router.post("/m/playlists/{pid}/items/{iid}/duplicate")
async def item_duplicate(pid: str, iid: str, user: dict = Depends(require_roles("MERCHANT"))):
    _, it = await _my_item(user, pid, iid)
    n = {**it, "id": new_id(), "position": it["position"] + 1}
    await db.automated_live_playlist_items.update_many({"playlist_id": pid, "position": {"$gt": it["position"]}}, {"$inc": {"position": 1}})
    await db.automated_live_playlist_items.insert_one(n)
    return {"id": n["id"]}


@router.put("/m/playlists/{pid}/order")
async def playlist_order(pid: str, body: dict, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_playlist(user, pid)
    ids = [str(i) for i in (body.get("ids") or [])]
    have = {i["id"] async for i in db.automated_live_playlist_items.find({"playlist_id": pid}, {"id": 1})}
    if set(ids) != have:
        raise HTTPException(status_code=400, detail="Liste incohérente")
    for n, i in enumerate(ids):
        await db.automated_live_playlist_items.update_one({"id": i}, {"$set": {"position": n}})
    return {"ok": True}


# ---------------- scheduled automatic lives ----------------
class AutoSettings(BaseModel):
    auction_mode: str = "VIDEO_BOUND"           # VIDEO_BOUND (option A) / INDEPENDENT (option B)
    transition_seconds: int = Field(8, ge=0, le=120)
    max_present_seconds: int = Field(600, ge=10, le=3600)
    max_products: Optional[int] = Field(None, ge=1, le=200)
    unsold_policy: str = "END_OF_PLAYLIST"
    max_repeats: int = Field(1, ge=0, le=5)
    retry_delay_seconds: int = Field(30, ge=0, le=3600)
    retry_price_drop_pct: float = Field(0, ge=0, le=90)
    retry_duration_seconds: Optional[int] = Field(None, ge=20, le=7200)
    retry_increment: Optional[float] = Field(None, gt=0)
    all_sold_policy: str = "END"                # END / WAIT_DURATION
    end_open_auctions: str = "CLOSE"            # CLOSE (clôture à la fin) / WAIT (attendre la fin des enchères)
    reservation_policy: str = "ON_WIN"          # ON_WIN / ON_START
    offer_second_bidder: bool = False


class AutoLiveIn(BaseModel):
    title: str = Field(min_length=3, max_length=120)
    description: str = Field("", max_length=2000)
    cover: str = ""
    category: str = ""
    date: str                                   # YYYY-MM-DD (heure locale)
    time: str                                   # HH:MM
    timezone: str = "UTC"
    duration_mode: str = "PLAYLIST"             # FIXED / PLAYLIST
    total_minutes: int = Field(30, ge=5, le=720)
    max_safety_minutes: int = Field(240, ge=5, le=1440)
    playlist_id: str
    visibility: str = "PUBLIC"
    cast_destination_ids: List[str] = []
    cast_layout: str = "horizontal"
    settings: AutoSettings = AutoSettings()


def _to_utc(date: str, time: str, tz: str) -> datetime:
    try:
        local = datetime.fromisoformat(f"{date}T{time}").replace(tzinfo=ZoneInfo(tz))
    except Exception:
        raise HTTPException(status_code=400, detail="Date, heure ou fuseau invalide")
    return local.astimezone(timezone.utc)


async def _validated(req: AutoLiveIn, user: dict, shop_id: str, exclude_id: Optional[str] = None) -> dict:
    shop = await _my_shop(user, shop_id)
    await _check_shop_can_live(shop)
    s = req.settings
    if s.auction_mode not in ("VIDEO_BOUND", "INDEPENDENT") or s.unsold_policy not in UNSOLD or req.duration_mode not in ("FIXED", "PLAYLIST"):
        raise HTTPException(status_code=400, detail="Paramètres invalides")
    lim = await auto_limits()
    if (req.total_minutes if req.duration_mode == "FIXED" else req.max_safety_minutes) > lim["max_total_minutes"]:
        raise HTTPException(status_code=400, detail=f"Durée maximale autorisée par la plateforme : {lim['max_total_minutes']} min")
    when = _to_utc(req.date, req.time, req.timezone)
    if when < _now() + timedelta(minutes=1):
        raise HTTPException(status_code=400, detail="La date de diffusion doit être dans le futur")
    pl = await _my_playlist(user, req.playlist_id)
    if pl["shop_id"] != shop_id:
        raise HTTPException(status_code=403, detail="Playlist d'une autre boutique")
    items = await db.automated_live_playlist_items.find({"playlist_id": pl["id"]}, {"_id": 0}).sort("position", 1).to_list(300)
    if s.max_products:
        items = items[:s.max_products]
    if not items:
        raise HTTPException(status_code=400, detail="La playlist est vide")
    # un même stock ne peut pas être promis deux fois à la même heure
    for it in items:
        v = await db.product_videos.find_one({"id": it["video_id"], "shop_id": shop_id}, {"status": 1})
        if not v or v["status"] != "READY":
            raise HTTPException(status_code=400, detail=f"La vidéo de « {it['name']} » n'est pas prête")
        if not it.get("on_demand") and it.get("product_id"):
            prod = await db.products.find_one({"id": it["product_id"], "shop_id": shop_id}, {"stock": 1})
            if not prod or int(prod.get("stock", 0)) < it["qty"]:
                raise HTTPException(status_code=400, detail=f"Stock insuffisant pour « {it['name']} »")
    return {"shop": shop, "when": when, "items": items}


def _snapshot_items(items: list) -> list:
    return [{**{k: v for k, v in it.items() if k not in ("playlist_id",)}, "status": "PENDING", "attempt": 0, "live_item_id": None, "auction_id": None}
            for it in items]


async def _create(req: AutoLiveIn, shop_id: str, user: dict) -> dict:
    v = await _validated(req, user, shop_id)
    aid, lid = new_id(), new_id()
    shop, when = v["shop"], v["when"]
    live = {"id": lid, "shop_id": shop_id, "owner_id": user["id"], "merchant_name": user.get("name", ""), "room": f"live-{lid}",
            "status": "SCHEDULED", "mode": "AUTO", "auto_id": aid, "created_at": now_iso(), "viewers_peak": 0, "peak_viewers": 0,
            "total_viewers": 0, "sold_count": 0, "revenue": 0.0, "bid_count": 0, "auction_count": 0, "reminders": 0,
            "title": req.title.strip(), "description": req.description, "cover": req.cover, "category": req.category,
            "scheduled_at": _iso(when), "item_ids": [], "sale_mode": "MIXED", "visibility": req.visibility,
            "payment_deadline_minutes": None, "quality": "auto"}
    auto = {"id": aid, "live_id": lid, "shop_id": shop_id, "owner_id": user["id"], "playlist_id": req.playlist_id, "state": "SCHEDULED",
            "title": req.title.strip(), "scheduled_at": _iso(when), "timezone": req.timezone, "local_date": req.date, "local_time": req.time,
            "duration_mode": req.duration_mode, "total_minutes": req.total_minutes, "max_safety_minutes": req.max_safety_minutes,
            "settings": req.settings.model_dump(), "cast_destination_ids": req.cast_destination_ids, "cast_layout": req.cast_layout,
            "items": _snapshot_items(v["items"]), "cursor": 0, "position_seconds": 0, "created_at": now_iso(), "updated_at": now_iso(),
            "stats": {"presented": 0, "sold": 0, "unsold": 0, "revenue": 0.0}}
    await db.live_sessions.insert_one(live)
    await db.automated_live_sessions.insert_one(auto)
    await db.automated_live_jobs.insert_one({"id": new_id(), "auto_id": aid, "type": "START", "run_at": _iso(when), "status": "PENDING",
                                             "attempts": 0, "created_at": now_iso()})
    await alog(aid, "scheduled", f"Émission programmée pour {_iso(when)} ({req.timezone})")
    auto.pop("_id", None)
    return auto


@router.post("/m/auto-lives")
async def auto_create(req: AutoLiveIn, shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    return await _create(req, shop_id, user)


@router.get("/m/auto-lives")
async def auto_list(shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    await _my_shop(user, shop_id)
    rows = await db.automated_live_sessions.find({"shop_id": shop_id}, {"_id": 0}).sort("scheduled_at", -1).to_list(300)
    for r in rows:
        r["item_count"] = len(r.pop("items", []))
    return rows


async def _my_auto(user: dict, aid: str) -> dict:
    a = await db.automated_live_sessions.find_one({"id": aid}, {"_id": 0})
    if not a or a["owner_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Émission introuvable")
    return a


@router.get("/m/auto-lives/{aid}")
async def auto_get(aid: str, user: dict = Depends(require_roles("MERCHANT"))):
    a = await _my_auto(user, aid)
    a["live"] = await db.live_sessions.find_one({"id": a["live_id"]}, {"_id": 0})
    a["events"] = await db.automated_live_events.find({"auto_id": aid}, {"_id": 0}).sort("at", -1).to_list(100)
    return a


@router.put("/m/auto-lives/{aid}")
async def auto_update(aid: str, req: AutoLiveIn, user: dict = Depends(require_roles("MERCHANT"))):
    a = await _my_auto(user, aid)
    if a["state"] not in ("DRAFT", "SCHEDULED"):
        raise HTTPException(status_code=409, detail="Seule une émission programmée peut être modifiée")
    v = await _validated(req, user, a["shop_id"])
    when = v["when"]
    await db.automated_live_sessions.update_one({"id": aid}, {"$set": {
        "playlist_id": req.playlist_id, "title": req.title.strip(), "scheduled_at": _iso(when), "timezone": req.timezone,
        "local_date": req.date, "local_time": req.time, "duration_mode": req.duration_mode, "total_minutes": req.total_minutes,
        "max_safety_minutes": req.max_safety_minutes, "settings": req.settings.model_dump(), "items": _snapshot_items(v["items"]),
        "cast_destination_ids": req.cast_destination_ids, "cast_layout": req.cast_layout, "updated_at": now_iso()}})
    await db.live_sessions.update_one({"id": a["live_id"], "status": "SCHEDULED"}, {"$set": {
        "title": req.title.strip(), "description": req.description, "cover": req.cover, "category": req.category,
        "scheduled_at": _iso(when), "visibility": req.visibility}})
    await db.automated_live_jobs.update_many({"auto_id": aid, "type": "START", "status": "PENDING"}, {"$set": {"run_at": _iso(when)}})
    await alog(aid, "updated", "Programmation modifiée")
    return {"ok": True}


@router.post("/m/auto-lives/{aid}/cancel")
async def auto_cancel(aid: str, user: dict = Depends(require_roles("MERCHANT"))):
    a = await _my_auto(user, aid)
    claimed = await db.automated_live_sessions.find_one_and_update({"id": aid, "state": {"$in": ["DRAFT", "SCHEDULED"]}},
                                                                   {"$set": {"state": "CANCELLED", "updated_at": now_iso()}})
    if not claimed:
        raise HTTPException(status_code=409, detail="Seule une émission programmée peut être annulée")
    await db.live_sessions.update_one({"id": a["live_id"], "status": "SCHEDULED"}, {"$set": {"status": "CANCELLED", "ended_at": now_iso()}})
    await db.automated_live_jobs.update_many({"auto_id": aid, "status": "PENDING"}, {"$set": {"status": "CANCELLED"}})
    await alog(aid, "cancelled", "Programmation annulée")
    return {"ok": True}


# ---------------- admin ----------------
@router.get("/admin/storage")
async def storage_get(user: dict = Depends(require_module("live"))):
    c = await storage_cfg()
    c["secret_set"] = bool(c.pop("secret_key"))
    return c


@router.put("/admin/storage")
async def storage_put(body: dict, user: dict = Depends(require_module("live"))):
    upd = {}
    for k in ("endpoint", "region", "bucket", "access_key"):
        if k in body:
            upd[k] = re.sub(r"\s", "", str(body[k]))[:300]
    if upd.get("endpoint") and not upd["endpoint"].startswith("https://"):
        raise HTTPException(status_code=400, detail="L'endpoint doit commencer par https://")
    for k, lo, hi in (("max_mb", 10, 5000), ("max_seconds", 10, 7200), ("min_height", 144, 2160)):
        if k in body:
            upd[k] = max(lo, min(int(body[k]), hi))
    if body.get("secret_key"):
        upd["secret_enc"] = _cipher.encrypt(str(body["secret_key"]).strip().encode()).decode()
    await db.platform_settings.update_one({"_id": "livestorage"}, {"$set": upd}, upsert=True)
    await audit_log(user, "LIVE_STORAGE", "settings", "livestorage", None, str(list(upd)))
    return await storage_get(user)


@router.post("/admin/storage/test")
async def storage_test(user: dict = Depends(require_module("live"))):
    c = await _ready_storage()
    key = f"live-videos/_test/{new_id()}.txt"
    try:
        cl = _client(c)
        await asyncio.to_thread(lambda: cl.put_object(Bucket=c["bucket"], Key=key, Body=b"ok"))
        await asyncio.to_thread(lambda: cl.delete_object(Bucket=c["bucket"], Key=key))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Échec du test de stockage : {str(e)[:160]}")
    return {"ok": True}


async def setup_auto():
    await db.product_videos.create_index([("shop_id", 1), ("order", 1)])
    await db.automated_live_playlists.create_index("shop_id")
    await db.automated_live_playlist_items.create_index([("playlist_id", 1), ("position", 1)])
    await db.automated_live_sessions.create_index([("state", 1), ("scheduled_at", 1)])
    await db.automated_live_sessions.create_index("shop_id")
    await db.automated_live_jobs.create_index([("status", 1), ("run_at", 1)])
    await db.automated_live_events.create_index([("auto_id", 1), ("at", -1)])
