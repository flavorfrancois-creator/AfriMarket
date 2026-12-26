"""Security: password hashing, JWT, auth dependency, RBAC."""
import os
import secrets
import jwt
import bcrypt
from datetime import datetime, timezone, timedelta
from fastapi import Request, HTTPException, Depends

from db import db

JWT_ALGORITHM = "HS256"


def hash_password(password: str) -> str:
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


def get_jwt_secret() -> str:
    return os.environ["JWT_SECRET"]


def create_access_token(user_id: str, email: str, role: str, token_version: int = 0) -> str:
    payload = {
        "sub": user_id,
        "email": email,
        "role": role,
        "ver": token_version,
        "exp": datetime.now(timezone.utc) + timedelta(days=7),
        "type": "access",
        "sid": secrets.token_urlsafe(12),
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)


async def touch_session(payload: dict, user: dict, request: Request):
    """Per-device session tracking. Tokens issued before this feature have no `sid` and are not tracked."""
    sid = payload.get("sid")
    if not sid:
        return
    now = datetime.now(timezone.utc)
    sess = await db.user_sessions.find_one({"sid": sid})
    if sess and sess.get("revoked"):
        raise HTTPException(status_code=401, detail="Session révoquée")
    if not sess:
        fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        await db.user_sessions.insert_one({
            "sid": sid, "user_id": str(user["_id"]), "ip": fwd or (request.client.host if request.client else ""),
            "user_agent": request.headers.get("user-agent", "")[:200], "created_at": now.isoformat(),
            "last_seen": now.isoformat(), "revoked": False})
    elif sess.get("last_seen", "") < (now - timedelta(seconds=60)).isoformat():
        await db.user_sessions.update_one({"sid": sid}, {"$set": {"last_seen": now.isoformat()}})


async def get_current_user(request: Request) -> dict:
    token = None
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:]
    if not token:
        token = request.cookies.get("access_token")
    if not token:
        raise HTTPException(status_code=401, detail="Non authentifié")
    try:
        payload = jwt.decode(token, get_jwt_secret(), algorithms=[JWT_ALGORITHM])
        if payload.get("type") != "access":
            raise HTTPException(status_code=401, detail="Type de jeton invalide")
        from bson import ObjectId
        user = await db.users.find_one({"_id": ObjectId(payload["sub"])})
        request.state.sid = payload.get("sid")
        if not user:
            raise HTTPException(status_code=401, detail="Utilisateur introuvable")
        if payload.get("ver", 0) != user.get("token_version", 0):
            raise HTTPException(status_code=401, detail="Session expirée")
        profiles = user.get("profiles")
        if profiles:
            active_profile = payload.get("role", user.get("role"))
            if active_profile not in profiles:
                raise HTTPException(status_code=401, detail="Profil de session invalide")
        else:
            profiles = [user.get("role")]
            active_profile = user.get("role")
        await touch_session(payload, user, request)
        user["profiles"] = profiles
        user["role"] = active_profile
        user["id"] = str(user["_id"])
        seen = user.get("last_seen")
        if not seen or seen < (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat():
            await db.users.update_one({"_id": user["_id"]}, {"$set": {"last_seen": datetime.now(timezone.utc).isoformat()}})
        return user
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Jeton expiré")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Jeton invalide")


def require_roles(*roles):
    async def dep(user: dict = Depends(get_current_user)) -> dict:
        if user.get("role") not in roles:
            raise HTTPException(status_code=403, detail="Accès refusé")
        return user
    return dep
