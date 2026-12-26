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
