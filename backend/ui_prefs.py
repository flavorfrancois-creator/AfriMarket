"""Per-user interface preferences (dashboard theme). Purely visual: no effect on data or permissions."""
from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from db import db
from security import get_current_user

router = APIRouter(prefix="/api")

THEMES = ("default", "violet", "securite", "verre", "corail", "applify", "cognify", "lavande")


class PrefsReq(BaseModel):
    dashboard_theme: Optional[str] = None


@router.put("/me/preferences")
async def set_preferences(req: PrefsReq, user: dict = Depends(get_current_user)):
    upd = {}
    if req.dashboard_theme is not None:
        if req.dashboard_theme not in THEMES:
            raise HTTPException(status_code=400, detail="Thème inconnu")
        upd["ui_preferences.dashboard_theme"] = req.dashboard_theme
    if upd:
        await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": upd})
    fresh = await db.users.find_one({"_id": ObjectId(user["id"])})
    return {"ui_preferences": fresh.get("ui_preferences") or {}}
