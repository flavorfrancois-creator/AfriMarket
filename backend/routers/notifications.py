"""Notifications routes (extracted from server.py in step 6; URLs unchanged)."""
from fastapi import APIRouter, Depends

from db import db, serialize
from security import get_current_user

api = APIRouter(prefix="/api")


@api.get("/notifications")
async def get_notifications(user: dict = Depends(get_current_user)):
    notifs = await db.notifications.find({"user_id": user["id"], "read": {"$ne": True}}).sort("created_at", -1).to_list(100)
    unread = len(notifs)
    return {"notifications": [serialize(n) for n in notifs], "unread": unread}


@api.put("/notifications/{notif_id}/read")
async def read_notification(notif_id: str, user: dict = Depends(get_current_user)):
    await db.notifications.update_one({"id": notif_id, "user_id": user["id"]}, {"$set": {"read": True}})
    return {"message": "ok"}


@api.put("/notifications/read-all")
async def read_all_notifications(user: dict = Depends(get_current_user)):
    await db.notifications.update_many({"user_id": user["id"]}, {"$set": {"read": True}})
    return {"message": "ok"}
