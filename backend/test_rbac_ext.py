import pytest
from fastapi import HTTPException

import rbac_ext
from test_sourcing_d6 import run


def u(role="ADMIN", **kw):
    return {"id": "1", "role": role, "status": "ACTIVE", **kw}


def test_default_keeps_all_actions():
    assert rbac_ext.allowed_actions(u(), "orders") == set(rbac_ext.ACTIONS)


def test_custom_actions_restrict():
    user = u(action_permissions={"orders": ["view", "export"]})
    assert rbac_ext.allowed_actions(user, "orders") == {"view", "export"}
    assert rbac_ext.allowed_actions(user, "finance") == set()
    run(rbac_ext.require("orders", "view")(user))
    with pytest.raises(HTTPException):
        run(rbac_ext.require("orders", "delete")(user))


def test_module_still_required_and_super_bypass():
    with pytest.raises(HTTPException):
        run(rbac_ext.require("finance", "view")(u("ORDER_MANAGER")))
    run(rbac_ext.require("finance", "delete")(u("SUPER_ADMIN")))


def test_clean_rejects_unknown():
    with pytest.raises(HTTPException):
        rbac_ext._clean({"orders": ["fly"]})
