"""Step 4 (additive): action-level permissions, custom roles and permission history.

Backward compatible: a staff user without `action_permissions` keeps the full set of actions
on the modules they already have. Actions only restrict users that opt in (custom role or explicit list).
"""
from typing import List, Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from db import db, new_id, now_iso
from rbac import MODULES, STAFF_ROLES, account_status, effective_permissions, is_staff, require_super, within_delegation
from security import get_current_user

ACTIONS = ["view", "create", "edit", "delete", "export", "validate"]
router = APIRouter(prefix="/api/admin")


def allowed_actions(user: dict, module: str) -> set:
    """Actions the user may perform on a module. None of the opt-in data => every action."""
    if user.get("role") == "SUPER_ADMIN":
        return set(ACTIONS)
    ap = user.get("action_permissions")
    if not isinstance(ap, dict):
        return set(ACTIONS)
    return {a for a in ap.get(module, []) if a in ACTIONS}


def require(module: str, action: str = "view"):
    async def dep(user: dict = Depends(get_current_user)):
        if not is_staff(user) or account_status(user) != "ACTIVE" or not within_delegation(user):
            raise HTTPException(status_code=403, detail="Accès refusé")
        if user.get("role") != "SUPER_ADMIN" and module not in effective_permissions(user):
            raise HTTPException(status_code=403, detail="Permission insuffisante pour ce module")
        if action not in allowed_actions(user, module):
            raise HTTPException(status_code=403, detail=f"Action « {action} » non autorisée sur « {module} »")
        return user
    return dep


def _clean(actions: dict) -> dict:
    out = {}
    for m, acts in (actions or {}).items():
        if m not in MODULES:
            raise HTTPException(status_code=400, detail=f"Module inconnu: {m}")
        bad = [a for a in acts if a not in ACTIONS]
        if bad:
            raise HTTPException(status_code=400, detail=f"Action inconnue: {bad[0]}")
        out[m] = sorted(set(acts))
    return out


async def _history(actor: dict, target_id: str, change: str, old, new):
    await db.permission_history.insert_one({"id": new_id(), "actor_id": actor["id"], "actor_email": actor.get("email"),
                                            "target_id": target_id, "change": change, "old": old, "new": new,
                                            "at": now_iso()})


class RoleReq(BaseModel):
    name: str
    description: str = ""
    actions: dict  # {module: [actions]}


class AssignReq(BaseModel):
    custom_role_id: Optional[str] = None


@router.get("/rbac/catalog")
async def catalog(user: dict = Depends(require_super())):
    return {"modules": MODULES, "actions": ACTIONS, "staff_roles": STAFF_ROLES}


@router.get("/custom-roles")
async def list_roles(user: dict = Depends(require_super())):
    return await db.custom_roles.find({}, {"_id": 0}).to_list(500)


@router.post("/custom-roles")
async def create_role(req: RoleReq, user: dict = Depends(require_super())):
    name = req.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Nom requis")
    if await db.custom_roles.find_one({"name": name}):
        raise HTTPException(status_code=409, detail="Ce rôle existe déjà")
    doc = {"id": new_id(), "name": name, "description": req.description, "actions": _clean(req.actions),
           "created_by": user["id"], "created_at": now_iso()}
    await db.custom_roles.insert_one(dict(doc))
    await _history(user, doc["id"], "ROLE_CREATED", None, doc["actions"])
    return doc


@router.put("/custom-roles/{rid}")
async def update_role(rid: str, req: RoleReq, user: dict = Depends(require_super())):
    old = await db.custom_roles.find_one({"id": rid})
    if not old:
        raise HTTPException(status_code=404, detail="Rôle introuvable")
    new = _clean(req.actions)
    await db.custom_roles.update_one({"id": rid}, {"$set": {"name": req.name.strip(), "description": req.description, "actions": new}})
    # keep members in sync
    await db.users.update_many({"custom_role_id": rid}, {"$set": {"action_permissions": new}})
    await _history(user, rid, "ROLE_UPDATED", old.get("actions"), new)
    return {"ok": True}


@router.delete("/custom-roles/{rid}")
async def delete_role(rid: str, user: dict = Depends(require_super())):
    if await db.users.find_one({"custom_role_id": rid}):
        raise HTTPException(status_code=409, detail="Rôle encore attribué à des utilisateurs")
    r = await db.custom_roles.find_one({"id": rid})
    if not r:
        raise HTTPException(status_code=404, detail="Rôle introuvable")
    await db.custom_roles.delete_one({"id": rid})
    await _history(user, rid, "ROLE_DELETED", r.get("actions"), None)
    return {"ok": True}


@router.put("/users/{uid}/custom-role")
async def assign_role(uid: str, req: AssignReq, user: dict = Depends(require_super())):
    target = await db.users.find_one({"_id": ObjectId(uid)})
    if not target or not is_staff({"role": target.get("role")}):
        raise HTTPException(status_code=404, detail="Membre du personnel introuvable")
    old = target.get("action_permissions")
    if req.custom_role_id:
        r = await db.custom_roles.find_one({"id": req.custom_role_id})
        if not r:
            raise HTTPException(status_code=404, detail="Rôle introuvable")
        upd = {"$set": {"custom_role_id": r["id"], "action_permissions": r["actions"]}}
    else:
        upd = {"$unset": {"custom_role_id": "", "action_permissions": ""}}
    await db.users.update_one({"_id": target["_id"]}, upd)
    await db.users.update_one({"_id": target["_id"]}, {"$inc": {"token_version": 1}})
    await _history(user, uid, "ROLE_ASSIGNED", old, req.custom_role_id)
    return {"ok": True}


@router.get("/permission-history")
async def history(user: dict = Depends(require_super()), target_id: Optional[str] = None):
    q = {"target_id": target_id} if target_id else {}
    return await db.permission_history.find(q, {"_id": 0}).sort("at", -1).to_list(300)
