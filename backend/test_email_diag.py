from mongomock_motor import AsyncMongoMockClient

import email_diag
import messaging
from test_sourcing_d6 import run


def test_diagnosis_flags_missing_provider(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    for m in (email_diag, messaging):
        monkeypatch.setattr(m, "db", db)
    monkeypatch.setattr(email_diag.emailer, "EMAIL_KEY", "")
    out = run(email_diag.diagnose())
    assert not out["ok"]
    bad = [c["check"] for c in out["checks"] if not c["ok"]]
    assert any("Profil e-mail" in b for b in bad) and any("EMERGENT_EMAIL_KEY" in b for b in bad)


def test_email_test_reports_profile_error(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    for m in (email_diag, messaging):
        monkeypatch.setattr(m, "db", db)
    run(db.email_profiles.insert_one({"id": "p", "name": "SMTP", "provider": "smtp", "enabled": True}))

    async def boom(*a, **k):
        raise RuntimeError("auth failed")
    monkeypatch.setattr(messaging, "_send_email_profile", boom)
    out = run(email_diag.email_test({"email": "a@b.c"}))
    assert not out["sent"] and "auth failed" in out["results"][0]["error"]
