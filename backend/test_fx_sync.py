import pytest

from test_sourcing_d6 import run
from mongomock_motor import AsyncMongoMockClient

import admin_alerts
import fx
import fx_sync
import pricing_admin


@pytest.fixture
def d(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    for m in (fx_sync, pricing_admin, admin_alerts):
        monkeypatch.setattr(m, "db", db)
    monkeypatch.setenv("FX_API_URL", "https://open.er-api.com/v6/latest/USD")
    return db


def feed(monkeypatch, rates=None, fail=False):
    async def get_rates(force=False):
        if fail:
            raise RuntimeError("down")
        return {"rates": rates, "updated_at": "x"}
    monkeypatch.setattr(fx, "get_rates", get_rates)


def test_sync_writes_then_skips_unchanged_and_converts_cross(d, monkeypatch):
    async def go():
        feed(monkeypatch, {"USD": 1, "XOF": 600.0, "EUR": 0.9})
        r = await fx_sync.sync_rates()
        assert r["ok"] and r["written"] == 2
        r = await fx_sync.sync_rates()
        assert r["written"] == 0 and r["unchanged"] == 2
        c = await pricing_admin.convert_amount(100, "EUR", "XOF")
        assert float(c["amount"]) == pytest.approx(100 * 600 / 0.9, abs=0.01)
        assert c["source"].startswith("AUTO:")


    run(go())


def test_recent_manual_rate_is_held(d, monkeypatch):
    async def go():
        from db import now_iso
        await d.fx_rates.insert_one({"id": "m", "base": "USD", "quote": "XOF", "rate": 580.0, "source": "manual", "as_of": now_iso()})
        feed(monkeypatch, {"XOF": 600.0})
        r = await fx_sync.sync_rates()
        assert r["held"] == 1 and r["written"] == 0


    run(go())


def test_failure_keeps_rates_and_alerts_once(d, monkeypatch):
    async def go():
        await admin_alerts.setup_alerts()
        feed(monkeypatch, fail=True)
        r = await fx_sync.sync_rates()
        await fx_sync.sync_rates()
        assert not r["ok"] and "down" in r["error"]
        assert await d.admin_alerts.count_documents({}) <= 1
    run(go())
