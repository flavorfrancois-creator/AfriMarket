"""KYC routes (extracted from server.py, step 6; URLs unchanged)."""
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


class KycReq(BaseModel):
    doc_type: str
    doc_number: str
    expiry_date: Optional[str] = ""
    issuing_country: str
    file_data: Optional[str] = ""


@api.post("/kyc")
async def submit_kyc(req: KycReq, user: dict = Depends(require_roles("MERCHANT"))):
    settings = await get_settings()
    if not settings.get("kyc_enabled", True):
        raise HTTPException(status_code=403, detail="La vérification KYC est désactivée par l’administration.")
    doc = {
        "id": new_id(), "user_id": user["id"], "user_name": user["name"],
        **req.model_dump(), "status": "EN_ATTENTE", "created_at": now_iso(),
    }
    await db.merchant_verifications.replace_one({"user_id": user["id"]}, doc, upsert=True)
    await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"kyc_status": "EN_ATTENTE"}})
    await audit_log(user, "SUBMIT_KYC", "kyc", doc["id"], None, req.doc_type)
    return {"message": "Document soumis pour vérification"}


@api.get("/kyc/mine")
async def my_kyc(user: dict = Depends(require_roles("MERCHANT"))):
    profiles = user.get("profiles") or [user.get("role")]
    if "MERCHANT" not in profiles:
        raise HTTPException(status_code=403, detail="La vérification KYC est réservée aux comptes commerçants.")
    settings = await get_settings()
    kyc = await db.merchant_verifications.find_one({"user_id": user["id"]})
    if kyc:
        k = serialize(kyc)
        k.pop("file_data", None)
        return {"kyc": k, "enabled": bool(settings.get("kyc_enabled", True))}
    return {"kyc": None, "enabled": bool(settings.get("kyc_enabled", True))}
