"""Step 5: list and revoke the user's own device sessions (see security.touch_session)."""
from fastapi import APIRouter, Depends, HTTPException, Request

from db import db
from security import get_current_user

router = APIRouter(prefix="/api/me")


@router.get("/sessions")
async def list_sessions(request: Request, user: dict = Depends(get_current_user)):
    cur = getattr(request.state, "sid", None)
    rows = await db.user_sessions.find({"user_id": user["id"], "revoked": False}, {"_id": 0}).sort("last_seen", -1).to_list(50)
    return [{**r, "current": r["sid"] == cur} for r in rows]


@router.delete("/sessions/{sid}")
async def revoke_session(sid: str, user: dict = Depends(get_current_user)):
    res = await db.user_sessions.update_one({"sid": sid, "user_id": user["id"]}, {"$set": {"revoked": True}})
    if not res.matched_count:
        raise HTTPException(status_code=404, detail="Session introuvable")
    return {"ok": True}


@router.post("/sessions/revoke-others")
async def revoke_others(request: Request, user: dict = Depends(get_current_user)):
    cur = getattr(request.state, "sid", None)
    res = await db.user_sessions.update_many({"user_id": user["id"], "sid": {"$ne": cur}}, {"$set": {"revoked": True}})
    return {"revoked": res.modified_count}
