"""Uploads & file serving (P1) routes (extracted from server.py, step 6; URLs unchanged)."""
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


ALLOWED_IMG = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_UPLOAD = 6 * 1024 * 1024  # 6 MB


@api.post("/upload/image")
async def upload_image(file: UploadFile = File(...), user: dict = Depends(get_current_user)):
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="Image trop lourde (max 6 Mo)")
    ct = file.content_type or ""
    if ct not in ALLOWED_IMG:
        raise HTTPException(status_code=400, detail="Format non supporté (JPEG, PNG, WEBP, GIF)")
    ext = (file.filename.rsplit(".", 1)[-1] if "." in (file.filename or "") else "jpg").lower()
    path = f"{storage.APP_NAME}/uploads/{user['id']}/{new_id()}.{ext}"
    try:
        result = storage.put_object(path, data, ct)
    except Exception as e:
        logger.error(f"upload failed: {e}")
        raise HTTPException(status_code=502, detail="Échec de l'upload de l'image")
    await db.files.insert_one({
        "id": new_id(), "storage_path": result["path"], "original_filename": file.filename,
        "content_type": ct, "size": result.get("size", len(data)), "owner_id": user["id"],
        "is_deleted": False, "created_at": now_iso(),
    })
    return {"url": f"/api/files/{result['path']}", "path": result["path"], "size": result.get("size", len(data))}


@api.get("/files/{path:path}")
async def serve_file(path: str):
    record = await db.files.find_one({"storage_path": path, "is_deleted": False})
    if not record:
        raise HTTPException(status_code=404, detail="Fichier introuvable")
    try:
        content, ct = storage.get_object(path)
    except Exception:
        raise HTTPException(status_code=404, detail="Fichier introuvable")
    return Response(content=content, media_type=record.get("content_type") or ct,
                    headers={"Cache-Control": "public, max-age=86400"})
