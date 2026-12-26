import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

import support_ops as so
from test_sourcing_d6 import run


@pytest.fixture
def db(monkeypatch):
    d = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(so, "db", d)
    return d


def test_ticket_flow(db):
    u = {"id": "u1", "email": "a@b.c"}
    t = run(so.open_ticket(so.TicketReq(subject="Colis", message="Où est-il ?"), u))
    assert run(so.my_tickets(u))[0]["id"] == t["id"]
    run(so.update_ticket(t["id"], so.TicketUpdate(reply="En cours"), {"id": "s"}))
    got = run(db.support_tickets.find_one({"id": t["id"]}))
    assert got["status"] == "IN_PROGRESS" and len(got["messages"]) == 2
    with pytest.raises(HTTPException):
        run(so.update_ticket(t["id"], so.TicketUpdate(status="NOPE"), {"id": "s"}))
    with pytest.raises(HTTPException):
        run(so.open_ticket(so.TicketReq(subject=" ", message="x"), u))


def test_incident_timeline(db):
    inc = run(so.create_incident(so.IncidentReq(title="Fuite"), {"id": "s"}))
    run(so.update_incident(inc["id"], so.IncidentUpdate(status="CLOSED", note="ok"), {"id": "s"}))
    got = run(db.security_incidents.find_one({"id": inc["id"]}))
    assert got["status"] == "CLOSED" and len(got["timeline"]) == 3
