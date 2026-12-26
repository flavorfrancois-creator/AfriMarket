import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
from types import SimpleNamespace

import security
import sessions
from test_sourcing_d6 import run


def req():
    return SimpleNamespace(headers={"user-agent": "UA"}, client=SimpleNamespace(host="1.2.3.4"), state=SimpleNamespace())


def test_track_and_revoke(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(security, "db", db)
    monkeypatch.setattr(sessions, "db", db)
    u = {"_id": "u1"}
    run(security.touch_session({"sid": "a"}, u, req()))
    run(security.touch_session({"sid": "b"}, u, req()))
    run(security.touch_session({}, u, req()))  # legacy token: ignored
    assert run(db.user_sessions.count_documents({})) == 2
    r = req(); r.state.sid = "a"
    assert run(sessions.revoke_others(r, {"id": "u1"}))["revoked"] == 1
    with pytest.raises(HTTPException):
        run(security.touch_session({"sid": "b"}, u, req()))
    run(security.touch_session({"sid": "a"}, u, req()))
    with pytest.raises(HTTPException):
        run(sessions.revoke_session("zzz", {"id": "u1"}))
