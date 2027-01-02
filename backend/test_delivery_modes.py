import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import delivery_modes as dm

SHOP = {"id": "s1", "owner_id": "u1", "country": "Sénégal", "currency": "XOF"}
PROD = {"id": "p1", "name": "Armoire", "origin_type": "LOCAL", "shipping_fee": 500}


class FakeColl:
    def __init__(self, rows=None):
        self.rows = rows or []

    def find(self, q=None, proj=None):
        rows = [r for r in self.rows if all(r.get(k) == v for k, v in (q or {}).items())]

        class Cur:
            async def to_list(_, n):
                return rows
        return Cur()

    async def find_one(self, q, proj=None):
        return next((r for r in self.rows if all(r.get(k) == v for k, v in q.items())), None)


def fake_db(tariffs=(), configs=()):
    return SimpleNamespace(delivery_tariffs=FakeColl(list(tariffs)), product_delivery_config=FakeColl(list(configs)))


def tariff(mode, fee, active=True, country="Sénégal", cur="XOF"):
    return {"country": country, "mode_id": mode, "fee": fee, "active": active, "currency": cur, "delay_label": ""}


@pytest.fixture(autouse=True)
def _fixed_rates(monkeypatch):
    async def rate(a, b):
        return 1.0 if a == b else 2.0
    monkeypatch.setattr(dm.fx, "rate", rate)


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# ---- hiérarchie ----
@pytest.mark.parametrize("sel", [["MOTO"], ["TAXI"], ["FOURGONNETTE"], ["CAMIONNETTE"], ["PICKUP"], ["CAMION"], ["CAMION_BENNE"],
                                 ["MOTO", "TAXI"], ["PICKUP", "CAMION"], ["CAMION", "CAMION_BENNE"], []])
def test_valid_selections(sel):
    assert dm.validate_modes(sel) == sel


def test_selection_sorted_and_case_insensitive():
    assert dm.validate_modes(["taxi", "moto"]) == ["MOTO", "TAXI"]


@pytest.mark.parametrize("sel", [["MOTO", "FOURGONNETTE"], ["TAXI", "PICKUP"], ["MOTO", "CAMION_BENNE"],
                                 ["MOTO", "TAXI", "FOURGONNETTE"], ["MOTO", "MOTO"], ["AVION"]])
def test_incoherent_selections_rejected(sel):
    with pytest.raises(HTTPException):
        dm.validate_modes(sel)


def test_can_carry_only_same_or_next():
    assert dm.can_carry("TAXI", "MOTO") and dm.can_carry("MOTO", "MOTO")
    assert not dm.can_carry("MOTO", "TAXI")          # véhicule inférieur
    assert not dm.can_carry("FOURGONNETTE", "MOTO")  # pas d'extension automatique
    assert not dm.can_carry("CAMION", "CAMION_BENNE")
    assert dm.can_carry("CAMION_BENNE", "CAMION")


# ---- configuration produit ----
def test_ultrafast_is_optional_and_validated():
    with pytest.raises(HTTPException):
        dm.prepare("LOCAL", ["TAXI"], -5, None)
    assert dm.prepare("LOCAL", ["TAXI"], None, None) == {"modes": ["TAXI"], "ultrafast_fee": None}
    assert dm.prepare("LOCAL", ["TAXI"], 2500, None) == {"modes": ["TAXI"], "ultrafast_fee": 2500.0}
    assert dm.prepare("LOCAL", [], None, None) is None


def test_update_semantics():
    existing = {"modes": ["MOTO"], "ultrafast_fee": 900}
    assert dm.prepare("LOCAL", ["TAXI"], None, existing) == {"modes": ["TAXI"], "ultrafast_fee": None}  # retiré
    assert dm.prepare("LOCAL", None, 1200, existing) == {"modes": ["MOTO"], "ultrafast_fee": 1200.0}
    assert dm.prepare("LOCAL", None, None, existing) is None


def test_ultrafast_hidden_when_not_defined(monkeypatch):
    monkeypatch.setattr(dm, "db", fake_db(tariffs=[tariff("TAXI", 2000)], configs=[{"product_id": "p1", "modes": ["TAXI"], "ultrafast_fee": None}]))
    assert [o["kind"] for o in run(dm.build_options(PROD, SHOP, "Sénégal"))["options"]] == ["CLASSIC"]


# ---- options client ----
def test_client_sees_only_selected_modes_with_neutral_label(monkeypatch):
    monkeypatch.setattr(dm, "db", fake_db(
        tariffs=[tariff(m, f) for m, f in [("MOTO", 1), ("TAXI", 2000), ("FOURGONNETTE", 5000), ("PICKUP", 9000), (dm.FAST, 3000)]],
        configs=[{"product_id": "p1", "modes": ["TAXI", "FOURGONNETTE"], "ultrafast_fee": 7000}]))
    out = run(dm.build_options(PROD, SHOP, "Sénégal"))
    assert [(o["kind"], o["fee"]) for o in out["options"]] == [
        ("CLASSIC", 2000), ("CLASSIC", 5000), ("FAST", 3000), ("ULTRAFAST", 7000)]
    assert [o["label"] for o in out["options"]] == ["Un à trois jours ouvrés"] * 2 + ["Fast Delivery", "UltraFast Delivery"]
    assert out["options"][2]["help"] == "Votre article sera livré sous 24 heures."
    assert out["options"][3]["help"] == "Votre article sera livré immédiatement."
    assert len({o["id"] for o in out["options"]}) == 4


def test_inactive_or_missing_tariffs_are_not_offered(monkeypatch):
    monkeypatch.setattr(dm, "db", fake_db(
        tariffs=[tariff("TAXI", 2000, active=False), tariff(dm.FAST, 3000, active=False)],
        configs=[{"product_id": "p1", "modes": ["TAXI", "FOURGONNETTE"], "ultrafast_fee": 100}]))
    out = run(dm.build_options(PROD, SHOP, "Sénégal"))
    assert [o["kind"] for o in out["options"]] == ["ULTRAFAST"]
    monkeypatch.setattr(dm, "db", fake_db(configs=[{"product_id": "p1", "modes": ["TAXI"], "ultrafast_fee": None}]))
    assert run(dm.build_options(PROD, SHOP, "Sénégal"))["legacy"]  # rien de proposable : ancien calcul


def test_other_country_tariff_never_used(monkeypatch):
    monkeypatch.setattr(dm, "db", fake_db(
        tariffs=[tariff("TAXI", 1, country="Ghana", cur="USD")],
        configs=[{"product_id": "p1", "modes": ["TAXI"], "ultrafast_fee": 100}]))
    assert [o["kind"] for o in run(dm.build_options(PROD, SHOP, "Sénégal"))["options"]] == ["ULTRAFAST"]


def test_tariff_converted_to_shop_currency(monkeypatch):
    monkeypatch.setattr(dm, "db", fake_db(
        tariffs=[tariff("TAXI", 10, cur="USD")], configs=[{"product_id": "p1", "modes": ["TAXI"], "ultrafast_fee": 1}]))
    assert run(dm.build_options(PROD, SHOP, "Sénégal"))["options"][0]["fee"] == 20.0  # stub rate USD→XOF = 2


def test_international_and_legacy_paths(monkeypatch):
    monkeypatch.setattr(dm, "db", fake_db())
    assert run(dm.build_options(PROD, SHOP, "France"))["applicable"] is False
    assert run(dm.build_options({**PROD, "origin_type": "INTERNATIONAL"}, SHOP, "Sénégal"))["applicable"] is False
    legacy = run(dm.build_options(PROD, SHOP, "Sénégal"))
    assert legacy["legacy"] and legacy["options"][0]["fee"] == 500 and legacy["options"][0]["per_unit"]


# ---- calcul serveur ----
def _setup(monkeypatch):
    monkeypatch.setattr(dm, "db", fake_db(
        tariffs=[tariff("TAXI", 2000), tariff("FOURGONNETTE", 5000), tariff(dm.FAST, 3000)],
        configs=[{"product_id": "p1", "modes": ["TAXI", "FOURGONNETTE"], "ultrafast_fee": 7000}]))
    return run(dm.build_options(PROD, SHOP, "Sénégal"))["options"]


def test_shipping_follows_chosen_option_and_snapshots_tariff(monkeypatch):
    opts = _setup(monkeypatch)
    by_kind = {o["key"]: o["id"] for o in opts}
    total, lines = run(dm.local_shipping(SHOP, [(PROD, 3, None)], "Sénégal", {("p1", None): by_kind["FOURGONNETTE"]}))
    assert total == 5000 and lines[0]["mode"] == "FOURGONNETTE" and lines[0]["label"] == "Un à trois jours ouvrés"
    assert lines[0]["tariff_fee"] == 5000 and lines[0]["country"] == "Sénégal" and lines[0]["announced_delay"]
    total, _ = run(dm.local_shipping(SHOP, [(PROD, 1, None)], "Sénégal", {("p1", None): by_kind[dm.ULTRA]}))
    assert total == 7000


def test_default_is_cheapest_and_invalid_option_rejected(monkeypatch):
    _setup(monkeypatch)
    total, _ = run(dm.local_shipping(SHOP, [(PROD, 1, None)], "Sénégal", None))
    assert total == 2000
    with pytest.raises(HTTPException):
        run(dm.local_shipping(SHOP, [(PROD, 1, None)], "Sénégal", {("p1", None): "forged-id"}))


def test_legacy_product_keeps_historical_shipping(monkeypatch):
    monkeypatch.setattr(dm, "db", fake_db())
    total, lines = run(dm.local_shipping(SHOP, [(PROD, 3, None)], "Sénégal", None))
    assert total == 1500 and lines[0]["mode"] == "LEGACY"


def test_customer_view_never_exposes_vehicle_names(monkeypatch):
    opts = _setup(monkeypatch)
    _, lines = run(dm.local_shipping(SHOP, [(PROD, 1, None)], "Sénégal", None))
    order = dm.strip_order_for_customer({"delivery_lines": lines})
    assert "mode" not in order["delivery_lines"][0] and "TAXI" not in str(order)
