import pytest
from bson import ObjectId
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

import ui_prefs
from test_sourcing_d6 import run


def test_theme_saved_and_validated(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(ui_prefs, "db", db)
    oid = ObjectId()
    run(db.users.insert_one({"_id": oid, "email": "a@b.c"}))
    u = {"id": str(oid)}
    assert run(ui_prefs.set_preferences(ui_prefs.PrefsReq(dashboard_theme="securite"), u))["ui_preferences"] == {"dashboard_theme": "securite"}
    with pytest.raises(HTTPException):
        run(ui_prefs.set_preferences(ui_prefs.PrefsReq(dashboard_theme="evil"), u))
