"""Step 5 (scoped): optional TOTP (RFC 6238) authenticator-app 2FA, opt-in per user.

Secrets are Fernet-encrypted at rest. Enabling requires a valid code, disabling requires password + code.
"""
import base64
import hashlib
import hmac
import os
import secrets
import struct
import time
from typing import Optional
from urllib.parse import quote

from bson import ObjectId
from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from db import db
from security import get_current_user, verify_password

router = APIRouter(prefix="/api")
_cipher = Fernet(os.environ["EMAIL_ENCRYPTION_KEY"].encode())


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def code_at(secret: str, t: float, step: int = 30, digits: int = 6) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(t // step)), hashlib.sha1).digest()
    o = digest[-1] & 0x0F
    n = (struct.unpack(">I", digest[o:o + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(n).zfill(digits)


def verify_code(secret: str, code: str, now: Optional[float] = None, window: int = 1) -> bool:
    now = time.time() if now is None else now
    code = (code or "").strip().replace(" ", "")
    return any(hmac.compare_digest(code_at(secret, now + d * 30), code) for d in range(-window, window + 1))


def user_secret(user: dict) -> Optional[str]:
    enc = user.get("totp_secret_enc")
    return _cipher.decrypt(enc.encode()).decode() if enc else None


def check_login(user: dict, code: Optional[str]) -> bool:
    s = user_secret(user)
    return bool(s and code and verify_code(s, code))


class CodeReq(BaseModel):
    code: str


class DisableReq(BaseModel):
    code: str
    password: str


@router.post("/me/totp/setup")
async def setup(user: dict = Depends(get_current_user)):
    if user.get("totp_enabled"):
        raise HTTPException(status_code=409, detail="TOTP déjà activé")
    secret = new_secret()
    await db.users.update_one({"_id": ObjectId(user["id"])},
                              {"$set": {"totp_secret_enc": _cipher.encrypt(secret.encode()).decode(), "totp_enabled": False}})
    uri = f"otpauth://totp/AfriMarket:{quote(user['email'])}?secret={secret}&issuer=AfriMarket"
    return {"secret": secret, "otpauth_uri": uri}


@router.post("/me/totp/enable")
async def enable(req: CodeReq, user: dict = Depends(get_current_user)):
    fresh = await db.users.find_one({"_id": ObjectId(user["id"])})
    if not check_login(fresh, req.code):
        raise HTTPException(status_code=400, detail="Code invalide")
    await db.users.update_one({"_id": fresh["_id"]}, {"$set": {"totp_enabled": True}})
    return {"totp_enabled": True}


@router.post("/me/totp/disable")
async def disable(req: DisableReq, user: dict = Depends(get_current_user)):
    fresh = await db.users.find_one({"_id": ObjectId(user["id"])})
    if not verify_password(req.password, fresh["password_hash"]) or not check_login(fresh, req.code):
        raise HTTPException(status_code=400, detail="Mot de passe ou code invalide")
    await db.users.update_one({"_id": fresh["_id"]}, {"$set": {"totp_enabled": False}, "$unset": {"totp_secret_enc": ""}})
    return {"totp_enabled": False}
