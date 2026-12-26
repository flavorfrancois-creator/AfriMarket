"""Step 8 (additive): companies / agencies grouping shops, with per-company read-only totals.

Shops get an optional `company_id`. No existing route changes behaviour; scoping of existing
dashboards by company is intentionally NOT enforced here (see docs/audit/IMPLEMENTATION_ROADMAP.md).
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from db import db, new_id, now_iso
from rbac import require_module

router = APIRouter(prefix="/api/admin")


class CompanyReq(BaseModel):
    name: str
    kind: str = "COMPANY"  # COMPANY | AGENCY
    parent_id: Optional[str] = None


class AssignReq(BaseModel):
    company_id: Optional[str] = None


@router.get("/companies")
async def list_companies(user: dict = Depends(require_module("shops"))):
    out = []
    for c in await db.companies.find({}, {"_id": 0}).sort("name", 1).to_list(500):
        shops = await db.shops.find({"company_id": c["id"]}, {"_id": 0, "id": 1, "name": 1}).to_list(500)
        ids = [s["id"] for s in shops]
        totals = {}
        if ids:
            async for o in db.orders.find({"shop_id": {"$in": ids}, "status": {"$nin": ["ANNULEE", "REJETEE"]}},
                                          {"subtotal": 1, "currency": 1}):
                totals[o.get("currency")] = round(totals.get(o.get("currency"), 0) + float(o.get("subtotal") or 0), 2)
        out.append({**c, "shops": shops, "sales_by_currency": totals})
    return out


@router.post("/companies")
async def create_company(req: CompanyReq, user: dict = Depends(require_module("shops"))):
    name = req.name.strip()
    if not name or req.kind not in ("COMPANY", "AGENCY"):
        raise HTTPException(status_code=400, detail="Nom et type valides requis")
    if req.parent_id and not await db.companies.find_one({"id": req.parent_id}):
        raise HTTPException(status_code=404, detail="Entreprise parente introuvable")
    if await db.companies.find_one({"name": name}):
        raise HTTPException(status_code=409, detail="Nom déjà utilisé")
    doc = {"id": new_id(), "name": name, "kind": req.kind, "parent_id": req.parent_id, "created_by": user["id"], "created_at": now_iso()}
    await db.companies.insert_one(dict(doc))
    return doc


@router.put("/shops/{shop_id}/company")
async def assign_shop(shop_id: str, req: AssignReq, user: dict = Depends(require_module("shops"))):
    if not await db.shops.find_one({"id": shop_id}):
        raise HTTPException(status_code=404, detail="Boutique introuvable")
    if req.company_id and not await db.companies.find_one({"id": req.company_id}):
        raise HTTPException(status_code=404, detail="Entreprise introuvable")
    await db.shops.update_one({"id": shop_id}, {"$set": {"company_id": req.company_id}})
    return {"ok": True}
