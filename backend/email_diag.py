"""Explains why e-mail (2FA codes included) cannot be sent, and sends a test message."""
import os

from fastapi import APIRouter, Depends

import emailer
import messaging
from db import db
from rbac import require_module

router = APIRouter(prefix="/api/admin/messaging")


async def diagnose(country=None) -> dict:
    checks = []

    def add(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    t = await messaging.get_template("auth_otp")
    add("Modèle « code de vérification » actif avec e-mail", t["enabled"] and t["email_enabled"])
    profiles = await messaging._ensure_email_profiles()
    enabled = [p for p in profiles if p.get("enabled") and p.get("provider") in ("resend", "smtp")]
    add("Profil e-mail personnalisé actif (SMTP/Resend)", enabled,
        f"{len(enabled)} actif(s) sur {len(profiles)}" if profiles else "aucun profil configuré")
    wanted = t["email_provider_ids_by_country"].get(country) if country else None
    wanted = wanted or t["email_provider_ids"]
    if wanted:
        ids = {p["id"] for p in enabled}
        missing = [w for w in wanted if w not in ids]
        add("Profils imposés par le modèle tous actifs", not missing, f"introuvables/inactifs : {missing}" if missing else "")
    legacy_ok = bool(emailer.EMAIL_KEY) and not emailer.EMAIL_KEY.startswith("{")
    https = os.environ.get("FRONTEND_URL", "").startswith("https://")
    if not enabled:
        add("Service d'envoi par défaut (EMERGENT_EMAIL_KEY)", legacy_ok and https,
            "clé absente" if not legacy_ok else ("FRONTEND_URL doit commencer par https://" if not https else ""))
    recent = await db.message_log.find({"channel": "email"}).sort("at", -1).to_list(5)
    add("Derniers envois", all(r.get("status") == "SENT" for r in recent) if recent else True,
        ", ".join(f"{r.get('status')}" for r in recent) or "aucun envoi récent")
    return {"ok": all(c["ok"] for c in checks), "checks": checks}


@router.get("/email-diagnosis")
async def email_diagnosis(user: dict = Depends(require_module("audit"))):
    return await diagnose(user.get("country"))


@router.post("/email-test")
async def email_test(user: dict = Depends(require_module("audit"))):
    """Sends a real test message and reports, per profile, the exact error when it fails."""
    subject, body = "Test e-mail AfriMarket", "Ceci est un e-mail de test envoyé depuis le journal d'audit."
    html = messaging._html(body)
    results = []
    profiles = [p for p in await messaging._ensure_email_profiles() if p.get("enabled") and p.get("provider") in ("resend", "smtp")]
    for cfg in profiles:
        name = cfg.get("name") or cfg["provider"]
        try:
            await messaging._send_email_profile(cfg, user["email"], subject, html)
            results.append({"profile": name, "ok": True, "error": ""})
        except Exception as e:  # shown to the admin to fix the configuration
            results.append({"profile": name, "ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}"})
    if not profiles:
        ok = await emailer.send_email(to=user["email"], subject=subject, html=html)
        results.append({"profile": "service par défaut", "ok": bool(ok), "error": "" if ok else "non configuré ou refusé (voir diagnostic)"})
    return {"sent": any(r["ok"] for r in results), "to": user["email"], "results": results,
            "diagnosis": await diagnose(user.get("country"))}
