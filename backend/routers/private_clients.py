"""Private clients (carnet) routes (extracted from server.py, step 6; URLs unchanged)."""
from fastapi import APIRouter, Depends, HTTPException, File, UploadFile, Response
from security import get_current_user, require_roles
import logging
import storage
from db import db, new_id, now_iso, serialize
from rbac import get_settings
from business import audit_log
from typing import Optional
from bson import ObjectId
from pydantic import BaseModel

logger = logging.getLogger(__name__)
api = APIRouter(prefix="/api")


class PrivateClientReq(BaseModel):
    name: str
    phone: Optional[str] = ""
    city: Optional[str] = ""
    address: Optional[str] = ""


@api.get("/private-clients")
async def list_private_clients(user: dict = Depends(get_current_user)):
    clients = await db.private_clients.find({"owner_id": user["id"]}).sort("created_at", -1).to_list(300)
    return {"clients": [serialize(c) for c in clients]}


@api.post("/private-clients")
async def create_private_client(req: PrivateClientReq, user: dict = Depends(get_current_user)):
    doc = {"id": new_id(), "owner_id": user["id"], **req.model_dump(), "created_at": now_iso()}
    await db.private_clients.insert_one(doc)
    return {"client": serialize(doc)}


@api.delete("/private-clients/{cid}")
async def delete_private_client(cid: str, user: dict = Depends(get_current_user)):
    await db.private_clients.delete_one({"id": cid, "owner_id": user["id"]})
    return {"message": "Client supprimé"}
