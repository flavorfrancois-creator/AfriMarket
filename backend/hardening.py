"""Step 2 hardening: security headers, per-IP rate limit on sensitive routes, CORS origin parsing."""
import os
import time
from collections import defaultdict, deque

from fastapi.responses import JSONResponse

SENSITIVE = ("/api/auth/", "/api/payments/", "/api/wallet/topups", "/api/uploads", "/api/upload")
LIMIT = int(os.environ.get("RATE_LIMIT_PER_MIN", "120"))
_hits = defaultdict(deque)


def cors_origins():
    raw = os.environ.get("CORS_ORIGINS", "").strip()
    return [o.strip() for o in raw.split(",") if o.strip()] or ["*"]


def allowed(key: str, now: float = None, limit: int = None) -> bool:
    now = time.time() if now is None else now
    limit = LIMIT if limit is None else limit
    q = _hits[key]
    while q and q[0] <= now - 60:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


def install(app):
    @app.middleware("http")
    async def _guard(request, call_next):
        path = request.url.path
        if request.method != "OPTIONS" and path.startswith(SENSITIVE):
            ip = (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
                  or (request.client.host if request.client else "?"))
            if not allowed(f"{ip}:{path.split('/')[2]}"):
                return JSONResponse({"detail": "Trop de requêtes, réessayez dans une minute."}, status_code=429,
                                    headers={"Retry-After": "60"})
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return resp
