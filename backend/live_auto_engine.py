"""Moteur du LIVE AUTOMATIQUE (additif au module Live Shopping).

Principe : le serveur est l'horloge. Chaque émission (`automated_live_sessions`) a une machine à états
(SCHEDULED → STARTING → LIVE ⇄ PAUSED → ENDING → COMPLETED / CANCELLED / FAILED) et une chronologie
(`play`) : INTRO → PLAYING(produit) → TRANSITION → … → WAIT. Les enchères, commandes et stocks passent par
les fonctions existantes de `live.py` (`_start_auction`, `_close_auction`, `_create_live_order`, `_end_live`).

Diffusion vidéo hybride :
  * navigateur du commerçant (page « Lecteur ») tant qu'il est connecté et publie (battement < 8 s) ;
  * sinon le serveur prend le relais : FFmpeg → LiveKit Ingress (RTMP) dans la même salle, et se retire dès
    que le navigateur revient. Les deux sources suivent la même chronologie serveur.

Plusieurs workers uvicorn : chaque émission est verrouillée par un bail (`lease`) renouvelé à chaque tick.
"""
import asyncio
import json
import os
import re
import tempfile
import time
from datetime import timedelta
from typing import Optional

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException
from pymongo import ReturnDocument

from business import notify
from db import db, new_id, now_iso
from live import (_check_shop_can_live, _close_auction, _create_live_order, _end_live, _event, _iso, _live_or_404, _notify_viewers,
                  _now, _parse, _start_auction, _viewers, livekit_cfg)
from live_auto import alog, auto_limits, presign, storage_cfg
from rbac import require_module
from security import get_current_user, require_roles

router = APIRouter(prefix="/api/live-auto", tags=["live-auto-engine"])

OWNER = new_id()
LEASE_S = 6
BROWSER_FRESH_S = 8
ACTIVE = ("STARTING", "LIVE", "PAUSED", "ENDING")
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
_procs: dict = {}
_ingress_fail: dict = {}
_n = {"tick": 0}


def _dt(s):
    return _parse(s) if s else None


def _elapsed(play: dict, now) -> float:
    st = _dt(play.get("started_at"))
    return max(0.0, (now - st).total_seconds()) if st else 0.0


def _item(auto: dict, iid: Optional[str]) -> Optional[dict]:
    return next((i for i in auto["items"] if i["id"] == iid), None)


def _sig(auto: dict) -> str:
    return json.dumps({k: auto.get(k) for k in ("items", "play", "state", "stats")}, default=str, sort_keys=True)


# ---------------- segments (ce que la diffusion doit montrer à l'instant t) ----------------
def _card(key: str, lines: list) -> dict:
    return {"kind": "CARD", "key": key, "lines": [l for l in lines if l]}


def segment_of(auto: dict, now) -> dict:
    st, play = auto["state"], auto.get("play") or {}
    if st == "SCHEDULED":
        return _card("sched", ["Émission à venir", auto["title"], f"Début à {auto.get('local_time', '')} ({auto.get('timezone', '')})"])
    if st in ("COMPLETED", "CANCELLED", "FAILED"):
        return {"kind": "END", "key": "end"}
    if play.get("paused"):
        return _card("paused", ["Programme en pause", "Reprise dans un instant"])
    ph = play.get("phase")
    shop = auto.get("shop_name", "")
    if ph == "INTRO":
        return _card(f"intro:{play.get('started_at')}", [shop, auto["title"], "Le live commence"])
    if ph == "TRANSITION":
        nxt = _item(auto, play.get("next_id")) or {}
        return _card(f"tr:{play.get('started_at')}", ["PROCHAINEMENT", nxt.get("name", "")])
    if ph == "PLAYING":
        it = _item(auto, play.get("item_id"))
        if it:
            dur = float(it.get("video_duration") or 0) or None
            el = _elapsed(play, now)
            return {"kind": "VIDEO", "key": f"v:{it['id']}:{play.get('started_at')}", "video_id": it["video_id"],
                    "offset": round(el % dur if dur else el, 2), "remaining": max(5.0, float(play.get("seconds") or 0) - el),
                    "title": it["name"]}
    if ph == "WAIT":
        return _card(f"wait:{auto['state']}", [shop, "Dernières enchères en cours" if auto["state"] == "ENDING" else "Merci de votre participation"])
    return _card("idle", [shop, auto["title"]])


# ---------------- diffusion serveur : FFmpeg → LiveKit Ingress ----------------
async def _ingress_url(auto: dict) -> Optional[str]:
    doc = await db.automated_live_ingress.find_one({"auto_id": auto["id"]}, {"_id": 0})
    if doc:
        return doc["url"].rstrip("/") + "/" + doc["stream_key"]
    if time.time() - _ingress_fail.get(auto["id"], 0) < 30:
        return None
    c = await livekit_cfg()
    try:
        if not (c["url"] and c["key"] and c["secret"]):
            raise RuntimeError("LiveKit non configuré")
        now = int(time.time())
        tok = jwt.encode({"iss": c["key"], "nbf": now - 5, "exp": now + 600, "video": {"ingressAdmin": True}}, c["secret"], algorithm="HS256")
        base = re.sub(r"^ws", "http", c["url"]).rstrip("/")
        async with httpx.AsyncClient(timeout=25) as cl:
            r = await cl.post(f"{base}/twirp/livekit.Ingress/CreateIngress", headers={"Authorization": f"Bearer {tok}"},
                              json={"input_type": 0, "name": f"auto-{auto['id']}", "room_name": auto["room"],
                                    "participant_identity": f"auto-{auto['id']}", "participant_name": auto.get("shop_name") or "Africashop",
                                    "enable_transcoding": True})
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code} {r.text[:150]}")
        j = r.json()
        d = {"auto_id": auto["id"], "ingress_id": j.get("ingressId") or j.get("ingress_id"), "url": j.get("url"),
             "stream_key": j.get("streamKey") or j.get("stream_key"), "created_at": now_iso()}
        if not (d["url"] and d["stream_key"]):
            raise RuntimeError("Réponse Ingress incomplète")
        await db.automated_live_ingress.update_one({"auto_id": auto["id"]}, {"$set": d}, upsert=True)
        return d["url"].rstrip("/") + "/" + d["stream_key"]
    except Exception as e:
        _ingress_fail[auto["id"]] = time.time()
        await alog(auto["id"], "server_publisher_error", f"Ingress LiveKit indisponible : {str(e)[:200]}", "error")
        return None


async def _delete_ingress(auto_id: str):
    doc = await db.automated_live_ingress.find_one_and_delete({"auto_id": auto_id})
    if not doc or not doc.get("ingress_id"):
        return
    try:
        c = await livekit_cfg()
        now = int(time.time())
        tok = jwt.encode({"iss": c["key"], "nbf": now - 5, "exp": now + 600, "video": {"ingressAdmin": True}}, c["secret"], algorithm="HS256")
        base = re.sub(r"^ws", "http", c["url"]).rstrip("/")
        async with httpx.AsyncClient(timeout=15) as cl:
            await cl.post(f"{base}/twirp/livekit.Ingress/DeleteIngress", headers={"Authorization": f"Bearer {tok}"},
                          json={"ingress_id": doc["ingress_id"]})
    except Exception:
        pass


async def _stop_proc(auto_id: str):
    e = _procs.pop(auto_id, None)
    if not e:
        return
    p = e["proc"]
    if p.returncode is None:
        try:
            p.terminate()
            await asyncio.wait_for(p.wait(), 4)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
    if e.get("txt"):
        try:
            os.unlink(e["txt"])
        except OSError:
            pass


_ENC = ["-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency", "-b:v", "2000k", "-maxrate", "2400k", "-bufsize", "4000k",
        "-g", "60", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "44100", "-b:a", "128k", "-ac", "2"]
_VF = "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,fps=30"


async def _build_cmd(auto: dict, seg: dict, rtmp: str):
    if seg["kind"] == "CARD":
        fd, txt = tempfile.mkstemp(suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(seg["lines"]))
        vf = f"drawtext=fontfile={FONT}:textfile={txt}:fontcolor=white:fontsize=54:x=(w-text_w)/2:y=(h-text_h)/2:line_spacing=24,format=yuv420p"
        return ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-re", "-f", "lavfi", "-i", "color=c=0x0f172a:s=1280x720:r=30",
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "3600", "-vf", vf, *_ENC, "-f", "flv", rtmp], txt
    v = await db.product_videos.find_one({"id": seg["video_id"]}, {"_id": 0})
    if not v:
        return None, None
    url = presign(await storage_cfg(), "GET", v["key"], expires=7200)
    meta = v.get("meta") or {}
    dur = int(seg["remaining"]) + 300
    ins = ["-re", "-ss", str(seg["offset"]), "-stream_loop", "-1", "-i", url]
    maps = ["-map", "0:v:0", "-map", "0:a:0"]
    if not meta.get("has_audio"):
        ins += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
        maps = ["-map", "0:v:0", "-map", "1:a:0"]
    if meta.get("compatible") and meta.get("has_audio"):
        enc = ["-c", "copy"]
    elif meta.get("compatible"):
        enc = ["-c:v", "copy", "-c:a", "aac", "-ar", "44100", "-b:a", "128k"]
    else:
        enc = _ENC
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning", *ins, "-t", str(dur), *maps]
    if enc is _ENC:
        cmd += ["-vf", _VF]
    return cmd + enc + ["-f", "flv", rtmp], None


async def _watch(auto_id: str, proc):
    err = b""
    try:
        err = await proc.stderr.read()
        await proc.wait()
    except Exception:
        pass
    e = _procs.get(auto_id)
    if proc.returncode not in (0, None, -15) and e and e["proc"] is proc:
        await alog(auto_id, "ffmpeg_error", (err.decode(errors="ignore")[-300:] or f"code {proc.returncode}"), "error")


async def _ensure_proc(auto: dict, now) -> None:
    seg = segment_of(auto, now)
    if seg["kind"] == "END":
        return await _stop_proc(auto["id"])
    e = _procs.get(auto["id"])
    if e and e["key"] == seg["key"] and (e["proc"].returncode is None or time.time() - e["started"] < 6):
        return
    lim = await auto_limits()
    others = await db.automated_live_sessions.count_documents({"id": {"$ne": auto["id"]}, "state": {"$in": list(ACTIVE)}, "play.publisher": "SERVER"})
    if others >= lim["max_server_publishers"]:
        if not auto.get("_cap_logged"):
            auto["_cap_logged"] = True
            await alog(auto["id"], "server_publisher_error", "Limite de diffusions serveur simultanées atteinte", "error")
        return
    rtmp = await _ingress_url(auto)
    if not rtmp:
        return
    await _stop_proc(auto["id"])
    try:
        cmd, txt = await _build_cmd(auto, seg, rtmp)
        if not cmd:
            return
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    except Exception as ex:
        await alog(auto["id"], "ffmpeg_error", f"Lancement FFmpeg impossible : {str(ex)[:200]}", "error")
        _procs[auto["id"]] = {"key": seg["key"], "proc": type("P", (), {"returncode": 1})(), "started": time.time(), "txt": None}
        return
    _procs[auto["id"]] = {"key": seg["key"], "proc": proc, "started": time.time(), "txt": txt}
    asyncio.create_task(_watch(auto["id"], proc))


async def _publisher(auto: dict, now):
    play, pl = auto["play"], auto.get("player") or {}
    seen = _dt(pl.get("seen"))
    ok = bool(pl.get("publishing") and seen and (now - seen).total_seconds() < BROWSER_FRESH_S)
    want = "BROWSER" if ok else "SERVER"
    if want != play.get("publisher"):
        prev = play.get("publisher")
        play["publisher"] = want
        await alog(auto["id"], "publisher_switch", "Diffusion assurée par le navigateur du commerçant" if ok else "Diffusion assurée par le serveur (navigateur absent)")
        if want == "SERVER" and prev == "BROWSER":
            await notify(auto["owner_id"], "LIVE", "Navigateur déconnecté",
                         "Votre navigateur ne diffuse plus : le serveur assure la diffusion de votre live automatique.",
                         f"/merchant/auto-lives/{auto['id']}")
    if want == "BROWSER":
        await _stop_proc(auto["id"])
    else:
        await _ensure_proc(auto, now)
        auto["_server_tick"] = True


# ---------------- démarrage / fin ----------------
async def _fail(auto: dict, reason: str):
    await alog(auto["id"], "failed", reason, "error")
    await db.automated_live_sessions.update_one({"id": auto["id"]}, {"$set": {"state": "FAILED", "error": reason, "updated_at": now_iso()}})
    await db.live_sessions.update_one({"id": auto["live_id"], "status": {"$in": ["SCHEDULED", "LIVE"]}},
                                      {"$set": {"status": "CANCELLED", "ended_at": now_iso(), "end_reason": reason}})
    await notify(auto["owner_id"], "LIVE", "Live automatique en échec", f"« {auto['title']} » : {reason}", f"/merchant/auto-lives/{auto['id']}")


async def _prepare_live_items(auto: dict) -> list:
    """Crée les articles live (un par article de playlist ; les reports réutilisent le même)."""
    shop = await db.shops.find_one({"id": auto["shop_id"]}, {"currency": 1}) or {}
    ids, day = [], now_iso()[:10]
    for n, it in enumerate(auto["items"]):
        li = {"id": new_id(), "list_id": None, "shop_id": auto["shop_id"], "date": day, "product_id": None if it.get("on_demand") else it.get("product_id"),
              "catalog_product_id": it.get("product_id"), "name": it["name"], "description": it.get("description", ""), "image": it.get("image", ""),
              "images": [it["image"]] if it.get("image") else [], "price": it["start_price"], "qty": int(it["qty"]),
              "sale_type": it["mode"], "start_price": it["start_price"] if it["mode"] == "AUCTION" else None,
              "reserve_price": it.get("reserve_price"), "increment": it.get("increment"), "tiers": it.get("tiers") or [],
              "duration_seconds": it.get("duration_seconds"), "extension_seconds": it.get("extension_seconds", 15),
              "buy_now_price": it.get("buy_now_price"), "order": n, "active": True, "available_from": None, "available_to": None,
              "currency": it.get("currency") or shop.get("currency"), "on_demand": bool(it.get("on_demand")),
              "delivery_days": it.get("delivery_days"), "supply_days": it.get("supply_days"), "conditions": it.get("conditions", ""),
              "auto_id": auto["id"], "created_at": now_iso()}
        await db.live_items.insert_one(li)
        it["live_item_id"] = li["id"]
        ids.append(li["id"])
    await db.live_sessions.update_one({"id": auto["live_id"]}, {"$set": {"item_ids": ids}})
    return ids


async def _start(auto: dict):
    now = _now()
    lim = await auto_limits()
    if await db.automated_live_sessions.count_documents({"state": {"$in": list(ACTIVE)}}) >= lim["max_concurrent"]:
        late = (now - _dt(auto["scheduled_at"])).total_seconds()
        if late > 600:
            await _fail(auto, "Capacité de diffusion de la plateforme atteinte")
            return "DONE"
        return "RETRY"
    claimed = await db.automated_live_sessions.find_one_and_update({"id": auto["id"], "state": "SCHEDULED"},
                                                                   {"$set": {"state": "STARTING", "updated_at": now_iso()}}, return_document=ReturnDocument.AFTER)
    if not claimed:
        return "DONE"
    auto = {k: v for k, v in claimed.items() if k != "_id"}
    if (now - _dt(auto["scheduled_at"])).total_seconds() > 900:
        await _fail(auto, "Démarrage trop tardif (serveur indisponible à l'heure programmée)")
        return "DONE"
    shop = await db.shops.find_one({"id": auto["shop_id"]})
    try:
        await _check_shop_can_live(shop or {})
    except HTTPException as e:
        await _fail(auto, str(e.detail))
        return "DONE"
    live = await db.live_sessions.find_one_and_update({"id": auto["live_id"], "status": "SCHEDULED"},
                                                      {"$set": {"status": "LIVE", "started_at": now_iso()}}, return_document=ReturnDocument.AFTER)
    if not live:
        await db.automated_live_sessions.update_one({"id": auto["id"]}, {"$set": {"state": "CANCELLED"}})
        return "DONE"
    await _prepare_live_items(auto)
    auto["play"] = {"phase": "INTRO", "started_at": _iso(now), "seconds": 8, "paused": False, "publisher": "SERVER", "last_tick": _iso(now), "item_id": None}
    await db.automated_live_sessions.update_one({"id": auto["id"]}, {"$set": {
        "state": "LIVE", "started_at": _iso(now), "play": auto["play"], "items": auto["items"], "shop_name": (shop or {}).get("name", ""),
        "room": live["room"], "updated_at": now_iso()}})
    await alog(auto["id"], "started", "Émission démarrée")
    for r in await db.live_reminders.find({"shop_id": auto["shop_id"]}, {"user_id": 1}).to_list(2000):
        await notify(r["user_id"], "LIVE", "Live en direct", f"{(shop or {}).get('name', '')} est en direct : {auto['title']}", f"/live/{auto['live_id']}")
    await notify(auto["owner_id"], "LIVE", "Votre live a démarré", f"« {auto['title']} » est en direct.", f"/merchant/auto-lives/{auto['id']}")
    if auto.get("cast_destination_ids"):
        try:
            from live_cast import CastStart, start_cast
            await start_cast(auto["live_id"], CastStart(destination_ids=auto["cast_destination_ids"], layout=auto.get("cast_layout") or "horizontal"),
                             {"id": auto["owner_id"], "role": "MERCHANT"})
            await alog(auto["id"], "cast_started", "Multidiffusion lancée")
        except Exception as e:
            await alog(auto["id"], "cast_error", f"Multidiffusion non lancée : {getattr(e, 'detail', e)}", "error")
    return "DONE"


async def _finalize(auto: dict, live: Optional[dict], state: str, reason: str):
    now = _now()
    await _end_live(auto["live_id"], "ENDED", reason)
    await _reconcile(auto, now, final=True)
    for it in auto["items"]:
        if it["status"] in ("PENDING", "PLAYING", "AUCTION_OPEN"):
            it["status"] = "SKIPPED"
    await _stop_proc(auto["id"])
    await _delete_ingress(auto["id"])
    lv = await db.live_sessions.find_one({"id": auto["live_id"]}, {"_id": 0}) or {}
    cnt = lambda s: len([i for i in auto["items"] if i["status"] == s])
    started = _dt(auto.get("started_at"))
    stats = {"presented": len([i for i in auto["items"] if i.get("presented")]), "sold": cnt("SOLD"), "unsold": cnt("UNSOLD"),
             "revenue": float(lv.get("revenue") or 0), "bids": int(lv.get("bid_count") or 0), "peak_viewers": int(lv.get("peak_viewers") or 0)}
    play = auto.get("play") or {}
    play["phase"] = "ENDED"
    await db.automated_live_sessions.update_one({"id": auto["id"]}, {"$set": {
        "state": state, "items": auto["items"], "stats": stats, "play": play, "ended_at": now_iso(), "end_reason": reason, "updated_at": now_iso()}})
    metrics = (await db.automated_live_sessions.find_one({"id": auto["id"]}, {"metrics": 1})) or {}
    await db.automated_live_statistics.insert_one({
        "id": new_id(), "auto_id": auto["id"], "live_id": auto["live_id"], "shop_id": auto["shop_id"], **stats,
        "duration_seconds": int((now - started).total_seconds()) if started else 0,
        "server_seconds": int((metrics.get("metrics") or {}).get("server_seconds", 0)), "end_reason": reason, "at": now_iso()})
    await alog(auto["id"], "ended", f"Émission terminée : {reason}")
    await notify(auto["owner_id"], "LIVE", "Émission terminée",
                 f"« {auto['title']} » : {stats['sold']} vendu(s), {stats['unsold']} non vendu(s), chiffre d'affaires {stats['revenue']:g}.",
                 f"/merchant/auto-lives/{auto['id']}")


async def _end(auto: dict, live: dict, reason: str, force: bool, state: str = "COMPLETED"):
    if not force and auto["settings"].get("end_open_auctions") == "WAIT" and auto["state"] != "ENDING":
        if await db.live_auctions.count_documents({"live_id": auto["live_id"], "status": {"$in": ["RUNNING", "CLOSING"]}}):
            auto["state"] = "ENDING"
            auto["play"].update({"phase": "WAIT", "started_at": _iso(_now()), "seconds": None})
            await alog(auto["id"], "ending", "Fin de programme : attente de la clôture des enchères ouvertes")
            return
    await _finalize(auto, live, state, reason)


# ---------------- résolution des articles ----------------
async def _start_round(auto: dict, live: dict, it: dict, duration: int, parallel: bool = False) -> Optional[dict]:
    """Une seule enchère à la fois ; `parallel` n'est utilisé que sur ordre du commerçant (commande « reopen »)."""
    li = await db.live_items.find_one({"id": it["live_item_id"]}, {"_id": 0})
    try:
        return await _start_auction(live, li, {"duration_seconds": duration, "multi": parallel})
    except HTTPException as e:
        await alog(auto["id"], "auction_error", f"« {it['name']} » : {e.detail}", "error")
        return None


async def _unsold(auto: dict, it: dict, now, final: bool):
    s = auto["settings"]
    pol = s.get("unsold_policy")
    if not final and pol in ("END_OF_PLAYLIST", "RETRY_NOW") and it.get("attempt", 0) < int(s.get("max_repeats") or 0):
        drop = float(s.get("retry_price_drop_pct") or 0)
        clone = {**it, "id": new_id(), "status": "PENDING", "attempt": it.get("attempt", 0) + 1, "auction_id": None, "units_sold": 0,
                 "presented": False, "start_price": max(0.01, round(it["start_price"] * (1 - drop / 100), 2)),
                 "duration_seconds": int(s.get("retry_duration_seconds") or it["duration_seconds"]),
                 "delay_before": int(s.get("retry_delay_seconds") or 0) if pol == "RETRY_NOW" else 0}
        if s.get("retry_increment"):
            clone["increment"] = float(s["retry_increment"])
        if clone.get("buy_now_price") and clone["buy_now_price"] <= clone["start_price"]:
            clone["buy_now_price"] = None
        if pol == "RETRY_NOW":
            auto["items"].insert(auto["items"].index(it) + 1, clone)
        else:
            auto["items"].append(clone)
        it["status"] = "POSTPONED"
        await alog(auto["id"], "postponed", f"« {it['name']} » non vendu : représentation n°{clone['attempt']}")
    else:
        it["status"] = "UNSOLD"
        await alog(auto["id"], "unsold", f"« {it['name']} » non vendu" + (" (retour au catalogue)" if pol in ("CATALOG", "STOP") else ""))


async def _resolve_auction(auto: dict, live: dict, it: dict, a: dict, now, final: bool):
    if a.get("result") == "SOLD":
        it["units_sold"] = it.get("units_sold", 0) + 1
        li = await db.live_items.find_one({"id": it["live_item_id"]}, {"qty": 1})
        if not final and auto["state"] == "LIVE" and it["units_sold"] < int(it.get("max_winners") or 1) and li and li.get("qty", 0) >= 1:
            # stock restant : nouvelle enchère à la fin de la playlist, après les autres produits
            auto["items"].append({**it, "id": new_id(), "status": "PENDING", "auction_id": None, "presented": False, "delay_before": 0})
            await alog(auto["id"], "round", f"« {it['name']} » : {li['qty']} unité(s) restante(s), relance après les autres produits")
        it["status"] = "SOLD"
        await alog(auto["id"], "sold", f"« {it['name']} » vendu ({a['current_price']:g} {a.get('currency') or ''})")
    elif it.get("units_sold", 0) > 0:
        it["status"] = "SOLD"
    else:
        await _unsold(auto, it, now, final)


async def _resolve_direct(auto: dict, it: dict, now, final: bool):
    li = await db.live_items.find_one({"id": it["live_item_id"]}, {"qty": 1}) or {}
    sold = max(0, int(it.get("qty_at_start") or 0) - int(li.get("qty", 0)))
    if sold > 0:
        it["units_sold"] = sold
        it["status"] = "SOLD"
        await alog(auto["id"], "sold", f"« {it['name']} » : {sold} vendu(s) en achat direct")
    else:
        await _unsold(auto, it, now, final)


async def _reconcile(auto: dict, now, final: bool = False):
    live = await db.live_sessions.find_one({"id": auto["live_id"]}, {"_id": 0})
    for it in list(auto["items"]):
        if it["status"] not in ("PLAYING", "AUCTION_OPEN"):
            continue
        if it["mode"] == "DIRECT":
            if final:
                await _resolve_direct(auto, it, now, True)
            continue
        a = await db.live_auctions.find_one({"id": it.get("auction_id")}, {"_id": 0}) if it.get("auction_id") else None
        if not a or a["status"] in ("RUNNING", "CLOSING"):
            continue
        await _resolve_auction(auto, live, it, a, now, final)


# ---------------- chronologie ----------------
async def _begin_item(auto: dict, live: dict, it: dict, now) -> bool:
    s = auto["settings"]
    li = await db.live_items.find_one({"id": it["live_item_id"]}, {"_id": 0})
    if not li:
        it["status"] = "SKIPPED"
        return False
    if not it.get("on_demand") and it.get("product_id"):
        prod = await db.products.find_one({"id": it["product_id"]}, {"stock": 1})
        stock = int((prod or {}).get("stock", 0))
        if stock < 1:
            it["status"] = "SKIPPED"
            await alog(auto["id"], "skipped", f"« {it['name']} » ignoré : stock épuisé", "warning")
            return False
        if li["qty"] > stock:
            li["qty"] = stock
    upd = {"start_price": it["start_price"] if it["mode"] == "AUCTION" else None, "price": it["start_price"], "duration_seconds": it["duration_seconds"],
           "increment": it.get("increment"), "qty": li["qty"]}
    await db.live_items.update_one({"id": li["id"]}, {"$set": upd})
    dur_video = float(it.get("video_duration") or 0)
    present = float(min(it.get("present_seconds") or dur_video or 30, s.get("max_present_seconds") or 600))
    it.update({"status": "PLAYING", "presented": True, "qty_at_start": li["qty"], "units_sold": it.get("units_sold", 0)})
    if it["mode"] == "AUCTION":
        dur = int(present) if s.get("auction_mode") == "VIDEO_BOUND" else int(it["duration_seconds"])
        dur = max(dur, 15)
        a = await _start_round(auto, live, it, dur)
        if not a:
            it["status"] = "SKIPPED"
            return False
        it["auction_id"] = a["id"]
    auto["play"].update({"phase": "PLAYING", "item_id": it["id"], "started_at": _iso(now), "seconds": present, "next_id": None})
    auto["play"].pop("force", None)
    await db.live_sessions.update_one({"id": auto["live_id"]}, {"$set": {"featured_item_id": li["id"]}})
    await _event(auto["live_id"], "auto_item", {"item_id": li["id"], "name": it["name"]})
    await alog(auto["id"], "item_start", f"Présentation de « {it['name']} »", position=auto["items"].index(it) + 1)
    return True


async def _goto_next(auto: dict, live: dict, now, intro: bool = False):
    s = auto["settings"]
    while True:
        nxt = next((i for i in auto["items"] if i["status"] == "PENDING"), None)
        if not nxt:
            auto["play"].update({"phase": "WAIT", "started_at": _iso(now), "seconds": None, "item_id": None, "next_id": None})
            return
        delay = 0 if intro else int(s.get("transition_seconds") or 0) + int(nxt.get("delay_before") or 0)
        if delay > 0:
            auto["play"].update({"phase": "TRANSITION", "started_at": _iso(now), "seconds": delay, "next_id": nxt["id"], "item_id": None})
            await _notify_viewers(live, f"Prochainement : {nxt['name']}")
            return
        if await _begin_item(auto, live, nxt, now):
            return


async def _leave_item(auto: dict, live: dict, it: dict, now):
    play = auto["play"]
    forced = bool(play.pop("force", None))
    if it["status"] == "PLAYING":
        if it["mode"] == "DIRECT":
            await _resolve_direct(auto, it, now, False)
        else:
            a = await db.live_auctions.find_one({"id": it.get("auction_id")}, {"status": 1}) if it.get("auction_id") else None
            if a and a["status"] == "RUNNING":
                if auto["settings"].get("auction_mode") == "VIDEO_BOUND" and forced:
                    await _close_auction(it["auction_id"], force=False)
                it["status"] = "AUCTION_OPEN"
    await _goto_next(auto, live, now)


async def _timeline(auto: dict, live: dict, now):
    s, play = auto["settings"], auto["play"]
    total = (now - _dt(auto["started_at"])).total_seconds()
    open_n = await db.live_auctions.count_documents({"live_id": auto["live_id"], "status": {"$in": ["RUNNING", "CLOSING"]}})
    if total >= auto["max_safety_minutes"] * 60:
        return await _end(auto, live, "Durée maximale de sécurité atteinte", True)
    if auto["state"] == "ENDING":
        if not open_n:
            await _finalize(auto, live, "COMPLETED", "Enchères terminées")
        return
    if auto["duration_mode"] == "FIXED" and total >= auto["total_minutes"] * 60:
        return await _end(auto, live, "Durée programmée atteinte", False)
    ph, el = play.get("phase"), _elapsed(play, now)
    if ph == "INTRO":
        if el >= play["seconds"]:
            await _goto_next(auto, live, now, intro=True)
    elif ph == "TRANSITION":
        if el >= play["seconds"]:
            nxt = _item(auto, play.get("next_id"))
            if nxt and nxt["status"] == "PENDING" and await _begin_item(auto, live, nxt, now):
                return
            await _goto_next(auto, live, now)
    elif ph == "PLAYING":
        it = _item(auto, play.get("item_id"))
        if not it:
            return await _goto_next(auto, live, now)
        running = False
        if it["mode"] == "AUCTION" and it.get("auction_id"):
            a = await db.live_auctions.find_one({"id": it["auction_id"]}, {"status": 1})
            running = bool(a and a["status"] in ("RUNNING", "CLOSING"))
        if play.get("force") or it["status"] != "PLAYING":
            done = True
        elif it["mode"] == "AUCTION":
            done = el >= play["seconds"] and not running
        else:
            done = el >= play["seconds"]
        if done:
            await _leave_item(auto, live, it, now)
    elif ph == "WAIT":
        if any(i["status"] == "PENDING" for i in auto["items"]):
            return await _goto_next(auto, live, now)
        if open_n:
            return
        if auto["duration_mode"] == "FIXED" and s.get("all_sold_policy") == "WAIT_DURATION":
            return
        every = all(i["status"] in ("SOLD", "POSTPONED") for i in auto["items"])
        await _end(auto, live, "Tous les produits ont été vendus" if every else "Playlist terminée", False)


async def _reopen(auto: dict, liid: Optional[str]):
    """Le commerçant rouvre (en parallèle) l'enchère d'un article déjà passé dont il reste du stock."""
    src = next((i for i in reversed(auto["items"]) if i["live_item_id"] == liid), None)
    li = await db.live_items.find_one({"id": liid}, {"qty": 1}) if liid else None
    if not src or not li or li.get("qty", 0) < 1 or src["mode"] != "AUCTION":
        await alog(auto["id"], "reopen_error", "Réouverture impossible (plus de stock)", "warning")
        return
    if any(i["live_item_id"] == liid and i["status"] in ("PLAYING", "AUCTION_OPEN") for i in auto["items"]):
        await alog(auto["id"], "reopen_error", "Une enchère est déjà ouverte pour cet article", "warning")
        return
    live = await db.live_sessions.find_one({"id": auto["live_id"]}, {"_id": 0})
    clone = {**src, "id": new_id(), "status": "AUCTION_OPEN", "presented": True, "parallel": True, "attempt": 99, "units_sold": 0, "delay_before": 0}
    a = await _start_round(auto, live, clone, int(src["duration_seconds"]), parallel=True)
    if not a:
        return
    clone["auction_id"] = a["id"]
    for i in auto["items"]:
        if i["live_item_id"] == liid and i["status"] == "PENDING":
            i["status"] = "SKIPPED"
    auto["items"].append(clone)
    await db.automated_live_late_bids.update_many({"live_id": auto["live_id"], "item_id": liid}, {"$set": {"handled": True}})
    await alog(auto["id"], "reopen", f"« {src['name']} » : enchère rouverte en parallèle")


async def _commands(auto: dict, cmds: list, now) -> bool:
    play = auto["play"]
    for c in cmds:
        cmd = c.get("cmd")
        await alog(auto["id"], "command", f"Commande : {cmd}", by=c.get("by"))
        if cmd == "pause" and not play.get("paused"):
            play.update({"paused": True, "paused_at": _iso(now)})
            auto["state"] = "PAUSED"
        elif cmd == "resume" and play.get("paused"):
            gap = (now - _dt(play.get("paused_at"))).total_seconds() if play.get("paused_at") else 0
            play["started_at"] = _iso(_dt(play["started_at"]) + timedelta(seconds=gap))
            play.update({"paused": False, "paused_at": None})
            auto["state"] = "LIVE"
        elif cmd == "skip" and play.get("phase") in ("PLAYING", "TRANSITION", "INTRO"):
            if play.get("phase") == "PLAYING":
                play["force"] = True
            else:
                play["seconds"] = 0
        elif cmd == "restart" and play.get("phase") == "PLAYING":
            play["started_at"] = _iso(now)
        elif cmd == "stop_auction":
            it = _item(auto, play.get("item_id"))
            for i in ([it] if it else []) + [x for x in auto["items"] if x["status"] == "AUCTION_OPEN"]:
                if i.get("auction_id"):
                    await _close_auction(i["auction_id"])
        elif cmd == "reopen":
            await _reopen(auto, c.get("item_id"))
        elif cmd == "cancel_remaining":
            for i in auto["items"]:
                if i["status"] == "PENDING":
                    i["status"] = "SKIPPED"
        elif cmd == "stop_live":
            await _finalize(auto, None, "COMPLETED", "Arrêt demandé")
            return True
    return False


async def _tick(auto: dict, cmds: list):
    now = _now()
    before = _sig(auto)
    live = await db.live_sessions.find_one({"id": auto["live_id"]}, {"_id": 0})
    if not live or live["status"] != "LIVE":
        await _finalize(auto, live, "COMPLETED" if (live or {}).get("status") == "ENDED" else "CANCELLED",
                        (live or {}).get("end_reason") or "Live arrêté")
        return
    play = auto["play"]
    last = _dt(play.get("last_tick"))
    if last and (now - last).total_seconds() > 20 and not play.get("paused"):
        play["started_at"] = _iso(_dt(play["started_at"]) + (now - last))
        await alog(auto["id"], "resumed", "Reprise après interruption du moteur")
    play["last_tick"] = _iso(now)
    if await _commands(auto, cmds, now):
        return
    await _reconcile(auto, now)
    if not play.get("paused"):
        await _timeline(auto, live, now)
        if auto["state"] in ("COMPLETED", "CANCELLED", "FAILED"):
            return
    await _publisher(auto, now)
    after = _sig(auto)
    upd = {"updated_at": now_iso()}
    if after != before:
        upd.update({k: auto[k] for k in ("items", "play", "state", "stats")})
    else:
        upd["play.last_tick"] = play["last_tick"]
    await db.automated_live_sessions.update_one({"id": auto["id"]}, {"$set": upd, **({"$inc": {"metrics.server_seconds": 1}} if auto.get("_server_tick") else {})})


# ---------------- boucle ----------------
async def _second_offers():
    lives = [a["live_id"] async for a in db.automated_live_sessions.find(
        {"settings.offer_second_bidder": True, "created_at": {"$gte": _iso(_now() - timedelta(days=3))}}, {"live_id": 1})]
    if not lives:
        return
    while True:
        o = await db.orders.find_one_and_update({"live_id": {"$in": lives}, "source": "LIVE", "payment_status": "EXPIRED", "second_offer": {"$exists": False},
                                                  "live_auction_id": {"$ne": None}}, {"$set": {"second_offer": True}})
        if not o:
            return
        bids = await db.live_bids.find({"auction_id": o["live_auction_id"], "user_id": {"$ne": o["customer_id"]}}, {"_id": 0}).sort("amount", -1).to_list(1)
        if not bids:
            continue
        offer = {"id": new_id(), "live_id": o["live_id"], "item_id": o["live_item_id"], "auction_id": o["live_auction_id"], "user_id": bids[0]["user_id"],
                 "price": bids[0]["amount"], "name": o["items"][0]["name"], "status": "PENDING", "expires_at": _iso(_now() + timedelta(minutes=30)), "created_at": now_iso()}
        await db.automated_live_offers.insert_one(offer)
        await notify(offer["user_id"], "LIVE", "Article disponible pour vous",
                     f"{offer['name']} : le gagnant n'a pas payé. Vous pouvez l'acheter à votre dernière enchère ({offer['price']:g}).", f"/live-offer/{offer['id']}")


async def engine_loop():
    while True:
        try:
            _n["tick"] += 1
            now = _now()
            while True:
                job = await db.automated_live_jobs.find_one_and_update({"type": "START", "status": "PENDING", "run_at": {"$lte": _iso(now)}}, {"$set": {"status": "RUNNING"}})
                if not job:
                    break
                auto = await db.automated_live_sessions.find_one({"id": job["auto_id"]}, {"_id": 0})
                res = "DONE"
                if auto and auto["state"] == "SCHEDULED":
                    try:
                        res = await _start(auto)
                    except Exception as e:
                        await _fail(auto, f"Erreur au démarrage : {str(e)[:150]}")
                await db.automated_live_jobs.update_one({"id": job["id"]}, {"$set": {"status": "PENDING" if res == "RETRY" else "DONE", "done_at": now_iso()}})
                if res == "RETRY":
                    break
            soon = _iso(now + timedelta(minutes=10))
            a = await db.automated_live_sessions.find_one_and_update({"state": "SCHEDULED", "scheduled_at": {"$lte": soon}, "reminded": {"$ne": True}}, {"$set": {"reminded": True}})
            while a:
                for r in await db.live_reminders.find({"shop_id": a["shop_id"]}, {"user_id": 1}).to_list(2000):
                    await notify(r["user_id"], "LIVE", "Un live automatique va bientôt commencer", f"« {a['title']} » démarre dans quelques minutes.", f"/live/{a['live_id']}")
                a = await db.automated_live_sessions.find_one_and_update({"state": "SCHEDULED", "scheduled_at": {"$lte": soon}, "reminded": {"$ne": True}}, {"$set": {"reminded": True}})
            for d in await db.automated_live_sessions.find({"state": {"$in": list(ACTIVE)}}, {"id": 1}).to_list(200):
                auto = await db.automated_live_sessions.find_one_and_update(
                    {"id": d["id"], "state": {"$in": list(ACTIVE)}, "$or": [{"lease.owner": OWNER}, {"lease.until": {"$lte": _iso(now)}}, {"lease": None}]},
                    {"$set": {"lease": {"owner": OWNER, "until": _iso(now + timedelta(seconds=LEASE_S))}, "commands": []}}, projection={"_id": 0})
                if not auto:
                    continue
                cmds = auto.pop("commands", None) or []
                try:
                    await _tick(auto, cmds)
                except Exception as e:
                    print("auto tick error:", d["id"], repr(e))
                    await alog(d["id"], "engine_error", str(e)[:200], "error")
            if _n["tick"] % 20 == 0:
                await _second_offers()
        except Exception as e:
            print("auto engine error:", repr(e))
        await asyncio.sleep(1)


async def setup_engine():
    await db.automated_live_ingress.create_index("auto_id", unique=True)
    await db.automated_live_offers.create_index([("user_id", 1), ("status", 1)])
    await db.automated_live_statistics.create_index("auto_id")
    await db.automated_live_late_bids.create_index([("live_id", 1), ("item_id", 1), ("user_id", 1)], unique=True)
    asyncio.create_task(engine_loop())


# ---------------- état public (spectateurs) ----------------
_RANK = ["EN_ENCHERE", "EN_PRESENTATION", "A_VENIR", "VENDU", "REPORTE", "NON_VENDU", "ANNULE"]


def _label(it: dict, running_items: set) -> str:
    st = it["status"]
    if st in ("PLAYING", "AUCTION_OPEN"):
        return "EN_ENCHERE" if (it["live_item_id"] in running_items or st == "AUCTION_OPEN") else "EN_PRESENTATION"
    return {"PENDING": "A_VENIR", "SOLD": "VENDU", "POSTPONED": "REPORTE", "UNSOLD": "NON_VENDU", "SKIPPED": "ANNULE"}.get(st, "A_VENIR")


async def public_state(live: dict, running: list) -> dict:
    auto = await db.automated_live_sessions.find_one({"id": live.get("auto_id")}, {"_id": 0, "items": 1, "play": 1, "state": 1, "title": 1, "started_at": 1,
                                                                              "duration_mode": 1, "total_minutes": 1})
    if not auto:
        return {}
    play, run_items = auto.get("play") or {}, {a["item_id"] for a in running}
    best: dict = {}
    for it in auto["items"]:
        lab = _label(it, run_items)
        liid = it["live_item_id"]
        if liid and (liid not in best or _RANK.index(lab) < _RANK.index(best[liid]["status"])):
            best[liid] = {"status": lab, "on_demand": bool(it.get("on_demand")), "delivery_days": it.get("delivery_days"), "conditions": it.get("conditions", "")}
    qtys = {x["id"]: x.get("qty", 0) async for x in db.live_items.find({"id": {"$in": list(best)}}, {"id": 1, "qty": 1})}
    for k, b in best.items():
        b["late_ok"] = b["status"] in ("VENDU", "NON_VENDU", "REPORTE") and qtys.get(k, 0) >= 1 and live.get("status") == "LIVE"
    cur = _item(auto, play.get("item_id")) if play.get("phase") == "PLAYING" else None
    nxt = _item(auto, play.get("next_id")) if play.get("phase") == "TRANSITION" else next((i for i in auto["items"] if i["status"] == "PENDING"), None)
    now = _now()
    left = max(0, int((play.get("seconds") or 0) - _elapsed(play, now))) if play.get("phase") == "TRANSITION" else None
    end_at = None
    if auto.get("duration_mode") == "FIXED" and auto.get("started_at"):
        end_at = _iso(_dt(auto["started_at"]) + timedelta(minutes=auto["total_minutes"]))
    return {"state": auto["state"], "phase": play.get("phase"), "paused": bool(play.get("paused")), "current_item_id": cur["live_item_id"] if cur else None,
            "current_name": cur["name"] if cur else None, "next": {"name": nxt["name"], "image": nxt.get("image", "")} if nxt else None,
            "transition_left": left, "item_status": best, "ends_at": end_at}


# ---------------- API commerçant : lecteur navigateur + suivi ----------------
async def _my_auto(user: dict, aid: str) -> dict:
    a = await db.automated_live_sessions.find_one({"id": aid}, {"_id": 0, "lease": 0, "commands": 0})
    if not a or a["owner_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Émission introuvable")
    return a


@router.post("/m/auto-lives/{aid}/player/sync")
async def player_sync(aid: str, body: dict, user: dict = Depends(require_roles("MERCHANT"))):
    a = await _my_auto(user, aid)
    await db.automated_live_sessions.update_one({"id": aid}, {"$set": {"player": {
        "seen": now_iso(), "publishing": bool(body.get("publishing")), "position": body.get("position")}}})
    seg = segment_of(a, _now())
    if seg["kind"] == "VIDEO":
        v = await db.product_videos.find_one({"id": seg["video_id"]}, {"_id": 0, "key": 1, "meta": 1})
        if not v:
            seg = _card("novideo", [a["title"]])
        else:
            seg["url"] = presign(await storage_cfg(), "GET", v["key"], expires=7200)
            seg["has_audio"] = bool((v.get("meta") or {}).get("has_audio"))
    return {"state": a["state"], "phase": (a.get("play") or {}).get("phase"), "paused": bool((a.get("play") or {}).get("paused")),
            "publisher": (a.get("play") or {}).get("publisher"), "segment": seg, "live_id": a["live_id"], "server_time": now_iso()}


@router.post("/m/auto-lives/{aid}/command")
async def auto_command(aid: str, body: dict, user: dict = Depends(require_roles("MERCHANT"))):
    a = await _my_auto(user, aid)
    cmd = body.get("cmd")
    if cmd not in ("pause", "resume", "skip", "restart", "stop_auction", "stop_live", "cancel_remaining", "reopen"):
        raise HTTPException(status_code=400, detail="Commande invalide")
    if a["state"] not in ACTIVE:
        raise HTTPException(status_code=409, detail="L'émission n'est pas en cours")
    await db.automated_live_sessions.update_one({"id": aid}, {"$push": {"commands": {"cmd": cmd, "by": user["id"], "at": now_iso(), "item_id": body.get("item_id")}}})
    return {"ok": True}


async def _late_summary(live_id: str) -> list:
    rows = await db.automated_live_late_bids.aggregate([
        {"$match": {"live_id": live_id, "handled": {"$ne": True}}},
        {"$group": {"_id": "$item_id", "count": {"$sum": 1}, "top": {"$max": "$amount"}, "last": {"$max": "$at"}}}]).to_list(50)
    out = []
    for r in rows:
        li = await db.live_items.find_one({"id": r["_id"]}, {"_id": 0, "name": 1, "image": 1, "qty": 1, "currency": 1})
        if li and li.get("qty", 0) >= 1:
            out.append({"item_id": r["_id"], "name": li["name"], "image": li.get("image", ""), "qty": li["qty"], "currency": li.get("currency"),
                        "count": r["count"], "top": r["top"], "last": r["last"]})
    return sorted(out, key=lambda x: x["last"], reverse=True)


@router.post("/{live_id}/late-bid")
async def late_bid(live_id: str, body: dict, user: dict = Depends(get_current_user)):
    """Offre d'un spectateur sur un article dont l'enchère est passée mais qui a encore du stock."""
    live = await _live_or_404(live_id)
    if live.get("mode") != "AUTO" or live["status"] != "LIVE":
        raise HTTPException(status_code=409, detail="Live indisponible")
    liid = body.get("item_id")
    try:
        amount = float(body.get("amount"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Montant invalide")
    li = await db.live_items.find_one({"id": liid, "auto_id": live["auto_id"]}, {"qty": 1, "start_price": 1})
    if not li or li.get("qty", 0) < 1:
        raise HTTPException(status_code=409, detail="Plus de stock pour cet article")
    if amount <= 0 or amount < float(li.get("start_price") or 0):
        raise HTTPException(status_code=400, detail="Montant inférieur au prix de départ")
    if await db.live_auctions.count_documents({"live_id": live_id, "item_id": liid, "status": {"$in": ["RUNNING", "CLOSING"]}}):
        raise HTTPException(status_code=409, detail="Une enchère est déjà ouverte : enchérissez directement")
    await db.automated_live_late_bids.update_one({"live_id": live_id, "item_id": liid, "user_id": user["id"]},
                                                 {"$max": {"amount": amount}, "$set": {"at": now_iso(), "handled": False}}, upsert=True)
    await notify(live["owner_id"], "LIVE", "Offre sur un article passé", f"Un client propose {amount:g} pour un article encore en stock.", f"/merchant/auto-lives/{live['auto_id']}")
    return {"ok": True}


async def _monitor(a: dict) -> dict:
    lv = await db.live_sessions.find_one({"id": a["live_id"]}, {"_id": 0}) or {}
    play, now = a.get("play") or {}, _now()
    running = await db.live_auctions.find({"live_id": a["live_id"], "status": "RUNNING"}, {"_id": 0}).to_list(30)
    cnt = lambda s: len([i for i in a["items"] if i["status"] == s])
    started = _dt(a.get("started_at"))
    elapsed = int((now - started).total_seconds()) if started and a["state"] in ACTIVE else None
    remaining = None
    if elapsed is not None and a.get("duration_mode") == "FIXED":
        remaining = max(0, a["total_minutes"] * 60 - elapsed)
    pl = a.get("player") or {}
    seen = _dt(pl.get("seen"))
    return {"auto": a, "live": {"status": lv.get("status"), "viewers": await _viewers(a["live_id"]) if lv.get("status") == "LIVE" else 0,
                                "revenue": lv.get("revenue", 0), "sold_count": lv.get("sold_count", 0), "bid_count": lv.get("bid_count", 0),
                                "peak_viewers": lv.get("peak_viewers", 0)},
            "counts": {"presented": len([i for i in a["items"] if i.get("presented")]), "sold": cnt("SOLD"), "unsold": cnt("UNSOLD"),
                       "pending": cnt("PENDING"), "postponed": cnt("POSTPONED"), "open": len(running)},
            "open_auctions": [{"id": x["id"], "item_id": x["item_id"], "name": x["name"], "current_price": x["current_price"], "bid_count": x["bid_count"],
                               "ends_at": x["ends_at"], "currency": x.get("currency")} for x in running],
            "late_bids": await _late_summary(a["live_id"]), "elapsed": elapsed, "remaining": remaining,
            "browser_connected": bool(pl.get("publishing") and seen and (now - seen).total_seconds() < BROWSER_FRESH_S),
            "publisher": play.get("publisher"), "server_time": now_iso()}


@router.get("/m/auto-lives/{aid}/monitor")
async def auto_monitor(aid: str, user: dict = Depends(require_roles("MERCHANT"))):
    a = await _my_auto(user, aid)
    out = await _monitor(a)
    out["events"] = await db.automated_live_events.find({"auto_id": aid}, {"_id": 0}).sort("at", -1).to_list(40)
    return out


# ---------------- offre au deuxième enchérisseur ----------------
@router.get("/offers/{oid}")
async def offer_get(oid: str, user: dict = Depends(get_current_user)):
    o = await db.automated_live_offers.find_one({"id": oid, "user_id": user["id"]}, {"_id": 0})
    if not o:
        raise HTTPException(status_code=404, detail="Offre introuvable")
    if o["status"] == "PENDING" and o["expires_at"] < now_iso():
        o["status"] = "EXPIRED"
    return o


@router.post("/offers/{oid}/{action}")
async def offer_answer(oid: str, action: str, user: dict = Depends(get_current_user)):
    if action not in ("accept", "decline"):
        raise HTTPException(status_code=404, detail="Action inconnue")
    o = await db.automated_live_offers.find_one_and_update(
        {"id": oid, "user_id": user["id"], "status": "PENDING", "expires_at": {"$gt": now_iso()}},
        {"$set": {"status": "ACCEPTED" if action == "accept" else "DECLINED", "answered_at": now_iso()}})
    if not o:
        raise HTTPException(status_code=409, detail="Offre expirée ou déjà traitée")
    if action == "decline":
        return {"ok": True}
    live = await _live_or_404(o["live_id"])
    li = await db.live_items.find_one_and_update({"id": o["item_id"], "qty": {"$gte": 1}}, {"$inc": {"qty": -1}})
    order = await _create_live_order(live, li, user["id"], o["price"], "AUCTION", o["auction_id"]) if li else None
    if not order:
        if li:
            await db.live_items.update_one({"id": o["item_id"]}, {"$inc": {"qty": 1}})
        await db.automated_live_offers.update_one({"id": oid}, {"$set": {"status": "FAILED"}})
        raise HTTPException(status_code=409, detail="Article plus disponible")
    await db.automated_live_offers.update_one({"id": oid}, {"$set": {"order_id": order["id"]}})
    return {"order_id": order["id"], "ref": order["ref"], "total": order["total"], "currency": order["currency"], "pay_deadline": order["pay_deadline"]}


# ---------------- admin ----------------
@router.get("/admin/auto-lives")
async def admin_list(state: str = "", user: dict = Depends(require_module("live"))):
    flt = {"state": state} if state else {}
    rows = await db.automated_live_sessions.find(flt, {"_id": 0, "items": 0, "lease": 0, "commands": 0}).sort("scheduled_at", -1).to_list(200)
    shops = {s["id"]: s["name"] async for s in db.shops.find({"id": {"$in": list({r["shop_id"] for r in rows})}}, {"id": 1, "name": 1})}
    for r in rows:
        r["shop_name"] = shops.get(r["shop_id"], r.get("shop_name", ""))
        r["server_seconds"] = int((r.get("metrics") or {}).get("server_seconds", 0))
    return rows


@router.get("/admin/auto-lives/{aid}")
async def admin_detail(aid: str, user: dict = Depends(require_module("live"))):
    a = await db.automated_live_sessions.find_one({"id": aid}, {"_id": 0, "lease": 0, "commands": 0})
    if not a:
        raise HTTPException(status_code=404, detail="Émission introuvable")
    out = await _monitor(a)
    out["events"] = await db.automated_live_events.find({"auto_id": aid}, {"_id": 0}).sort("at", -1).to_list(150)
    out["auctions"] = await db.live_auctions.find({"live_id": a["live_id"]}, {"_id": 0, "bidder_ids": 0}).sort("started_at", 1).to_list(200)
    return out


@router.post("/admin/auto-lives/{aid}/command")
async def admin_command(aid: str, body: dict, user: dict = Depends(require_module("live"))):
    a = await db.automated_live_sessions.find_one({"id": aid}, {"state": 1})
    cmd = body.get("cmd")
    if not a or cmd not in ("pause", "resume", "stop_live"):
        raise HTTPException(status_code=400, detail="Commande invalide")
    if a["state"] in ACTIVE:
        await db.automated_live_sessions.update_one({"id": aid}, {"$push": {"commands": {"cmd": cmd, "by": f"admin:{user['id']}", "at": now_iso()}}})
    elif a["state"] == "SCHEDULED" and cmd == "stop_live":
        await db.automated_live_sessions.update_one({"id": aid}, {"$set": {"state": "CANCELLED"}})
        await db.live_sessions.update_one({"id": (await db.automated_live_sessions.find_one({"id": aid}))["live_id"], "status": "SCHEDULED"}, {"$set": {"status": "CANCELLED", "ended_at": now_iso()}})
        await db.automated_live_jobs.update_many({"auto_id": aid, "status": "PENDING"}, {"$set": {"status": "CANCELLED"}})
    else:
        raise HTTPException(status_code=409, detail="Action impossible dans cet état")
    await alog(aid, "admin_command", f"Administrateur : {cmd}", by=user["id"])
    return {"ok": True}


@router.get("/admin/limits")
async def limits_get(user: dict = Depends(require_module("live"))):
    return await auto_limits()


@router.put("/admin/limits")
async def limits_put(body: dict, user: dict = Depends(require_module("live"))):
    upd = {}
    for k, lo, hi in (("max_total_minutes", 5, 1440), ("max_concurrent", 1, 500), ("max_server_publishers", 0, 100)):
        if k in body:
            upd[k] = max(lo, min(int(body[k]), hi))
    await db.platform_settings.update_one({"_id": "autolimits"}, {"$set": upd}, upsert=True)
    return await auto_limits()
