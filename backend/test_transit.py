import pytest
from fastapi import HTTPException

import server

SHOP = {"country": "Sénégal", "city": "Dakar"}
USER = {"role": "MERCHANT", "addresses_MERCHANT": [{"id": "a1", "address": "1 rue X", "city": "Paris", "country": "France"}]}
BASE = {"origin_country": "France", "origin_city": "Paris"}


def test_international_requires_transit():
    with pytest.raises(HTTPException):
        server._provenance_fields({**BASE}, SHOP, USER)
    with pytest.raises(HTTPException):
        server._provenance_fields({**BASE, "transit_address_id": "zzz", "transit_condition": "Neuf", "transit_name": "DHL"}, SHOP, USER)
    out = server._provenance_fields({**BASE, "transit_address_id": "a1", "transit_condition": "Neuf", "transit_name": "DHL"}, SHOP, USER)
    assert out["transit"]["city"] == "Paris" and out["transit"]["name"] == "DHL"


def test_local_clears_transit_and_public_hides_it():
    out = server._provenance_fields({"origin_country": "Sénégal", "origin_city": "Dakar", "transit_name": "x"}, SHOP, USER)
    assert out["transit"] is None
    prod = {"id": "p", "origin_type": "INTERNATIONAL", "transit": {"name": "DHL"}, "transit_name": "DHL",
            "transit_condition": "Neuf", "transit_address_id": "a1", "price_simple": 1}
    pub = server._public_product(prod, "SIMPLE")
    assert pub["origin_label"] == "International"
    assert not any(k in pub for k in server.TRANSIT_PRIVATE)
