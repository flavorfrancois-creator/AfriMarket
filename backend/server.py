import os
import io
import asyncio
import csv
import math
import hashlib
import secrets
import random
import logging
import re
import calendar
from datetime import datetime, timezone, timedelta
from typing import List, Optional
from urllib.parse import urlsplit

import requests
from fastapi import FastAPI, APIRouter, HTTPException, Depends, Request, BackgroundTasks, UploadFile, File, Query
from fastapi.responses import StreamingResponse, Response
from starlette.middleware.cors import CORSMiddleware
from pydantic import BaseModel, EmailStr, Field
from bson import ObjectId
from pymongo import ReturnDocument

from db import db, client, now_iso, new_id, gen_invite_code, gen_order_ref, gen_sku, gen_tracking, serialize, oid
from security import (hash_password, verify_password, create_access_token, get_current_user,
                      require_roles)
from emailer import send_email, send_verification_email, send_password_reset_email, send_2fa_code
from messaging import send_message, send_to_users, send_sms_like
import messaging
from config_data import COUNTRIES, CURRENCIES, currency_for_country
from business import (CUSTOMER_TYPES, compute_line, compute_margin, process_payment, get_customer_type,
                      add_wallet_tx, wallet_balances, audit_log, notify, promo_active, price_for_type)
import rbac
from rbac import require_module, require_super, effective_permissions, get_settings, requires_2fa
from rbac import require_admin_level, resolve_commission_rate
import finance
import seed as seed_module
import storage
import fx
import logistics
import payapis
import accounts
import categories
import geo_rules
import sourcing_points
import sourcing_offers
import pricing_admin
import fx_sync
import sourcing_search
import sourcing_orders
import sourcing_cancellation
import sourcing_admin
import wallet_topup
import ui_prefs
import hardening
import rbac_ext
import totp
import geo
import sms_relay
from supplier_import import normalize_image_url, _root_for_host, SupplierPageError, fetch_supplier_page, validate_supplier_url, download_image, _sniff_image

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

app = FastAPI(title="AfriMarket API")
api = APIRouter(prefix="/api")

ORDER_STATUSES = ["NOUVELLE", "EN_ATTENTE", "APPROUVEE", "EN_PREPARATION", "PRETE", "EXPEDIEE",
                  "LIVREE", "ANNULEE", "REJETEE", "REMBOURSEE", "PARTIELLEMENT_REMBOURSEE"]
SHOP_STATUSES = ["DRAFT", "SUBMITTED", "UNDER_REVIEW", "APPROVED", "REJECTED"]
DEMO_OTP = "123456"


# ---------------- Models ----------------
class RegisterReq(BaseModel):
    name: str
    email: EmailStr
    password: str
    phone: Optional[str] = ""
    role: str = "CLIENT"
    country: Optional[str] = ""
    currency: Optional[str] = ""
    invite_code: Optional[str] = None
    relay_point_id: Optional[str] = None
    carrier_id: Optional[str] = None
    proposed_relay: Optional[dict] = None
    language: Optional[str] = "fr"
    merchant_terms_accepted: bool = False


class LoginReq(BaseModel):
    email: EmailStr
    password: str
    totp_code: Optional[str] = None


@api.get("/health")
async def health():
    await db.command("ping")
    return {"status": "ok"}


class VerifyReq(BaseModel):
    code: str


class TwoFAVerifyReq(BaseModel):
    challenge_id: str
    code: str


class StaffCreateReq(BaseModel):
    name: str
    email: EmailStr
    password: str
    role: str
    permissions: Optional[dict] = None
    shop_ids: List[str] = []
    countries: List[str] = []


class StaffUpdateReq(BaseModel):
    role: Optional[str] = None
    permissions: Optional[dict] = None
    shop_ids: Optional[List[str]] = None
    countries: Optional[List[str]] = None
    status: Optional[str] = None
    delegation: Optional[dict] = None
    password: Optional[str] = None


class SettingsReq(BaseModel):
    two_factor_scope: Optional[str] = None
    two_factor_channels: Optional[List[str]] = None
    two_factor_delivery_disabled: Optional[bool] = None
    refund_threshold: Optional[float] = None
    default_commission_rate: Optional[float] = None
    category_commissions: Optional[dict] = None
    default_product_quota: Optional[int] = None
    default_storage_quota_mb: Optional[int] = None
    fraud_basket_sigma: Optional[float] = None
    fraud_cancel_rate: Optional[float] = None
    fraud_customer_cancels: Optional[int] = None
    fraud_refund_count: Optional[int] = None
    legal_content: Optional[dict] = None
    taxes_enabled: Optional[bool] = None
    kyc_enabled: Optional[bool] = None
    csv_import_enabled: Optional[bool] = None
    customs_enabled: Optional[bool] = None
    intl_shipping_currency: Optional[str] = None
    intl_shipping_base: Optional[float] = None
    intl_shipping_per_kg: Optional[float] = None
    intl_shipping_per_km: Optional[float] = None
    intl_default_weight_kg: Optional[float] = None
    homepage_images: Optional[List[str]] = None
    homepage_ads: Optional[dict] = None
    daily_offer_duration_hours: Optional[int] = None
    promo_email_enabled: Optional[bool] = None
    promo_email_frequency_days: Optional[int] = None
    promo_email_max_products: Optional[int] = None


class CustomsRuleReq(BaseModel):
    country: Optional[str] = None
    rate_percent: Optional[float] = None
    enabled: Optional[bool] = None


class ShopCommissionReq(BaseModel):
    commission_rate: Optional[float] = None  # null = use platform/category default


class ShopQuotaReq(BaseModel):
    product_quota: int = 0
    storage_quota_mb: int = 0


class SuspendReq(BaseModel):
    reason: Optional[str] = ""


class ProductModerateReq(BaseModel):
    decision: str  # APPROVE | REJECT
    reason: Optional[str] = ""


class ProductReviewReq(BaseModel):
    rating: int
    comment: Optional[str] = ""


class ProductReportReq(BaseModel):
    reason: str
    comment: Optional[str] = ""


class ReportActionReq(BaseModel):
    action: str  # DISMISS | REJECT_PRODUCT
    reason: Optional[str] = ""


class TwoFAPrefReq(BaseModel):
    enabled: bool
    channel: str = "email"


class MerchantProfileReq(BaseModel):
    use_account_info: bool
    accept_terms: bool


class ProfileSwitchReq(BaseModel):
    profile: str


class MerchantAccessRequestReq(BaseModel):
    accept_terms: bool


class MerchantAccessDecisionReq(BaseModel):
    reason: Optional[str] = ""


class ActiveShopReq(BaseModel):
    shop_id: str


class ApprovalDecisionReq(BaseModel):
    decision: str  # APPROVE | REJECT
    note: Optional[str] = ""


class ForgotReq(BaseModel):
    email: EmailStr


class ResetReq(BaseModel):
    token: str
    password: str


class ShopReq(BaseModel):
    name: str
    country: str
    region: Optional[str] = ""
    city: str
    zone: Optional[str] = ""
    district: Optional[str] = ""
    street: Optional[str] = ""
    po_box: Optional[str] = ""
    phone: Optional[str] = ""
    tax_number: Optional[str] = ""
    logo: Optional[str] = ""
    description: Optional[str] = ""
    return_policy: Optional[str] = ""
    sale_conditions: Optional[str] = ""
    lat: Optional[float] = None
    lon: Optional[float] = None


class ShopStorefrontImagesReq(BaseModel):
    images: List[str] = []


class DailyOfferDecisionReq(BaseModel):
    offer_id: str
    discount_percent: Optional[float] = None
    fixed_price: Optional[float] = None


class KycReq(BaseModel):
    doc_type: str
    doc_number: str
    expiry_date: Optional[str] = ""
    issuing_country: str
    file_data: Optional[str] = ""


class ProductReq(BaseModel):
    name: str
    short_description: Optional[str] = ""
    description: Optional[str] = ""
    image: Optional[str] = ""
    gallery: List[str] = []
    description_images: List[str] = []
    category: Optional[str] = ""
    subcategory: Optional[str] = ""
    genre: Optional[str] = ""
    usage: Optional[str] = ""
    attributes: dict = {}
    weight: Optional[float] = 0
    dimensions: Optional[str] = ""
    sku: Optional[str] = ""
    stock: int = 0
    alert_threshold: int = 5
    price_simple: float = 0
    price_partner: float = 0
    price_pro: float = 0
    price_enterprise: float = 0
    shipping_fee: float = 0
    promo: dict = {}
    variants: List[dict] = []
    # Provenance, logistics and sourcing data (origin type is always derived server-side).
    origin_country: Optional[str] = None
    origin_city: Optional[str] = None
    purchase_price: Optional[float] = None
    available: bool = True
    stock_is_approx: bool = False
    lead_time_days: Optional[int] = None
    weight_unit: Optional[str] = "kg"
    length: Optional[float] = None
    width: Optional[float] = None
    height: Optional[float] = None
    dim_unit: Optional[str] = "cm"


class SupplierImportReq(BaseModel):
    source_url: str


class SupplierImportItemReq(BaseModel):
    name: Optional[str] = None
    short_description: Optional[str] = None
    description: Optional[str] = None
    image: Optional[str] = None
    gallery: Optional[List[str]] = None
    description_images: Optional[List[str]] = None
    variants: Optional[List[dict]] = None
    category: Optional[str] = None
    subcategory: Optional[str] = None
    stock: Optional[int] = None
    price_simple: Optional[float] = None
    price_partner: Optional[float] = None
    price_pro: Optional[float] = None
    price_enterprise: Optional[float] = None
    shipping_fee: Optional[float] = None


class StockAdjustReq(BaseModel):
    delta: int
    reason: str = ""


class CartItem(BaseModel):
    product_id: str
    qty: int
    variant_id: Optional[str] = None


class CheckoutReq(BaseModel):
    items: List[CartItem]
    address: Optional[str] = ""
    payment_method: str = "MOCK"
    private_client: Optional[dict] = None
    use_wallet: bool = False
    wallet_amount: Optional[float] = None
    customs_payment: str = "NOW"
    payment_api_id: Optional[str] = None


class OrderStatusReq(BaseModel):
    status: str


class CarrierReq(BaseModel):
    name: str
    code: str
    tracking_url: Optional[str] = ""
    delay_days: int = 5
    active: bool = True


class CarrierUpdateReq(BaseModel):
    name: Optional[str] = None
    code: Optional[str] = None
    tracking_url: Optional[str] = None
    delay_days: Optional[int] = None
    active: Optional[bool] = None
    suspended: Optional[bool] = None


class ShippingReq(BaseModel):
    carrier_id: str
    tracking: Optional[str] = None


class TaxRuleReq(BaseModel):
    country: str
    zone: Optional[str] = ""
    rate: float
    label: Optional[str] = "TVA"
    enabled: bool = True


class TaxRuleUpdateReq(BaseModel):
    country: Optional[str] = None
    zone: Optional[str] = None
    rate: Optional[float] = None
    label: Optional[str] = None
    enabled: Optional[bool] = None


class CustomerTypeReq(BaseModel):
    type: str


class WithdrawReq(BaseModel):
    amount: float
    method: str = "MOBILE_MONEY"
    destination: Optional[str] = ""
    bank_name: Optional[str] = ""
    account_name: Optional[str] = ""
    payment_api_id: Optional[str] = None


class WithdrawDecisionReq(BaseModel):
    status: str
    reference: Optional[str] = ""


class ConfirmByTrackingReq(BaseModel):
    code: str


class CoefficientsReq(BaseModel):
    partner: float = 0.5
    professional: float = 0.5
    enterprise: float = 0.5


class PrivateClientReq(BaseModel):
    name: str
    phone: Optional[str] = ""
    city: Optional[str] = ""
    address: Optional[str] = ""


class AddressReq(BaseModel):
    label: str = ""
    address: str
    city: str
    country: str = ""
    phone: str = ""
    is_default: bool = False


class PaymentProviderReq(BaseModel):
    provider: str = "MONITY_WORLD"
    api_key: Optional[str] = ""
    account: Optional[str] = ""


class ConfirmReceiptReq(BaseModel):
    code: str


# ---------------- Helpers ----------------
def _client_ip(request: Request) -> str:
    return request.headers.get("x-forwarded-for", request.client.host if request.client else "?").split(",")[0]


def _addr_field(user: dict) -> str:
    """Addresses are kept per active profile so a client/merchant dual account can have distinct ones."""
    return "addresses" if user.get("role") == "CLIENT" else f"addresses_{user.get('role')}"


def _user_public(user: dict) -> dict:
    profiles = user.get("profiles") or [user.get("role")]
    return {
        "id": str(user["_id"]) if "_id" in user else user.get("id"),
        "name": user.get("name"),
        "email": user.get("email"),
        "phone": user.get("phone", ""),
        "role": user.get("role"),
        "profiles": profiles,
        "sales_profile": user.get("sales_profile"),
        "country": user.get("country", ""),
        "currency": user.get("currency") or (currency_for_country(user["country"])["code"] if user.get("country") else ""),
        "phone_verified": user.get("phone_verified", False),
        "email_verified": user.get("email_verified", False),
        "kyc_status": user.get("kyc_status", "NONE") if "MERCHANT" in profiles else "NONE",
        "invite_code": user.get("invite_code"),
        "referred_by": user.get("referred_by"),
        "is_partner": user.get("is_partner", False),
        "is_demo": user.get("is_demo", False),
        "status": user.get("status", "ACTIVE"),
        "shop_ids": user.get("shop_ids", []),
        "countries": user.get("countries", []),
        "addresses": user.get(_addr_field(user), []),
        "address_required": user.get("role") != "SUPER_ADMIN" and not any(a.get("is_default") for a in user.get(_addr_field(user), [])),
        "delegation": user.get("delegation") or {},
        "two_factor_enabled": bool(
            user.get("two_factor_enabled", False)
            and (user.get("role") not in ("ADMIN", "SUPER_ADMIN") or user.get("two_factor_admin_opt_in"))
        ),
        "two_factor_channel": user.get("two_factor_channel", "email"),
        "permissions": sorted(effective_permissions(user)),
        "relay_point_id": user.get("relay_point_id"),
        "carrier_id": user.get("carrier_id"),
        "relay_edit_mode": user.get("relay_edit_mode", "NONE"),
        "language": user.get("language") or "fr",
        "ui_preferences": user.get("ui_preferences") or {},
        "totp_enabled": bool(user.get("totp_enabled")),
        "last_seen": user.get("last_seen"),
        "online": _is_online(user.get("last_seen")),
    }


def _is_online(last_seen) -> bool:
    if not last_seen:
        return False
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(last_seen) < timedelta(minutes=5)
    except Exception:
        return False


import hashlib as _hashlib


async def _record_login(user: dict, request: Request):
    uid = str(user.get("_id", user.get("id")))
    ip, ua = _client_ip(request), request.headers.get("user-agent", "?")[:400]
    prev = await db.login_journal.find_one({"user_id": uid}, sort=[("created_at", -1)])
    await db.login_journal.insert_one({
        "id": new_id(),
        "user_id": uid,
        "email": user.get("email"),
        "role": user.get("role"),
        "ip": ip,
        "user_agent": ua,
        "created_at": now_iso(),
    })
    await db.users.update_one({"_id": ObjectId(uid)}, {"$set": {"last_seen": now_iso()}})
    if prev and (prev.get("ip") != ip or prev.get("user_agent") != ua):
        await send_message(uid, "auth_new_login", {"ip": ip, "device": ua[:80],
                                                   "date": datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")},
                           ntype="SECURITY")


def _m(amount, cur) -> str:
    return f"{float(amount or 0):,.2f}".replace(",", "\u202f").replace(".", ",") + f" {cur or ''}".rstrip()


async def _create_otp_challenge(user: dict, channel: str) -> tuple:
    code = str(random.randint(100000, 999999))
    cid = new_id()
    await db.otp_challenges.insert_one({
        "id": cid,
        "user_id": str(user["_id"]),
        "code_hash": _hashlib.sha256(code.encode()).hexdigest(),
        "channel": channel,
        "attempts": 0,
        "consumed": False,
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
        "created_at": now_iso(),
    })
    return cid, code


async def _deliver_otp(user: dict, channel: str, code: str):
    if channel == "email":
        return await send_2fa_code(user["email"], code, user.get("language") or "fr",
                                   user.get("name", ""), user.get("country"))
    msg = await messaging.render("auth_otp", user.get("language") or "fr",
                                 {"code": code, "name": user.get("name", "")}, user.get("country"))
    if not msg:
        return False
    status = await send_sms_like(channel, user.get("phone", ""), user.get("country", ""),
                                 msg["body"], purpose="otp")
    return status == "RELAY_QUEUED"


# ---------------- Auth ----------------
@api.post("/auth/register")
async def register(req: RegisterReq, background_tasks: BackgroundTasks):
    email = req.email.lower().strip()
    if await db.users.find_one({"email": email}):
        raise HTTPException(status_code=400, detail="Cet e-mail est déjà utilisé")
    role = req.role.upper()
    if role in logistics.PARTNER_ROLES:
        raise HTTPException(status_code=403, detail="Les comptes points relais et transporteurs sont créés uniquement sur invitation d’un administrateur.")
    if role not in ("CLIENT", "MERCHANT"):
        role = "CLIENT"
    if role == "MERCHANT" and not req.merchant_terms_accepted:
        raise HTTPException(status_code=400, detail="L’acceptation des conditions commerçant est obligatoire.")
    referred_by = None
    if req.invite_code:
        sponsor = await db.users.find_one({"invite_code": req.invite_code.strip()})
        if sponsor:
            referred_by = str(sponsor["_id"])

    code = str(random.randint(100000, 999999))
    doc = {
        "name": req.name.strip(),
        "email": email,
        "password_hash": hash_password(req.password),
        "phone": req.phone or "",
        "role": role,
        "profiles": [role],
        "country": req.country or "",
        "language": req.language if req.language in messaging.LANGS else "fr",
        "currency": req.currency or (currency_for_country(req.country)["code"] if req.country else ""),
        "token_version": 0,
        "phone_verified": False,
        "email_verified": False,
        "email_code": code,
        "phone_code": DEMO_OTP,
        "kyc_status": "NONE",
        "invite_code": gen_invite_code(),
        "referred_by": referred_by,
        "is_partner": False,
        "created_at": now_iso(),
        "merchant_terms_accepted_at": now_iso() if role == "MERCHANT" else None,
        "merchant_terms_version": "2026-10-26" if role == "MERCHANT" else None,
    }
    res = await db.users.insert_one(doc)
    doc["_id"] = res.inserted_id

    if referred_by:
        await db.referrals.insert_one({
            "id": new_id(), "referrer_id": referred_by, "referee_id": str(res.inserted_id),
            "created_at": now_iso(),
        })
        await db.users.update_one({"_id": ObjectId(referred_by)}, {"$set": {"is_partner": True}})
        await notify(referred_by, "REFERRAL", "Nouveau filleul",
                     f"{req.name} s'est inscrit avec votre code INVITE.", "/account/invitation")

    background_tasks.add_task(send_verification_email, email, code, doc["language"], doc["name"])
    restore = await accounts.check_restore(doc)
    token = create_access_token(str(res.inserted_id), email, role, 0)
    msg = "Compte créé. Vérifiez votre téléphone et votre e-mail."
    if restore:
        msg += " Un ancien compte supprimé correspond à vos informations : une demande de restauration a été envoyée aux administrateurs."
    return {"token": token, "user": _user_public(doc), "restore_requested": restore,
            "demo_otp": DEMO_OTP, "message": msg}


@api.post("/auth/login")
async def login(req: LoginReq, request: Request):
    email = req.email.lower().strip()
    ip = _client_ip(request)
    identifier = f"{ip}:{email}"
    lock = await db.login_attempts.find_one({"identifier": identifier})
    if lock and lock.get("count", 0) >= 5:
        locked_until = lock.get("locked_until")
        if locked_until and locked_until > now_iso():
            raise HTTPException(status_code=429, detail="Trop de tentatives. Réessayez plus tard.")

    user = await db.users.find_one({"email": email})
    if not user or not verify_password(req.password, user["password_hash"]):
        await db.login_attempts.update_one(
            {"identifier": identifier},
            {"$set": {"email": email, "locked_until": (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()},
             "$inc": {"count": 1}},
            upsert=True,
        )
        raise HTTPException(status_code=401, detail="E-mail ou mot de passe incorrect")

    await db.login_attempts.delete_many({"identifier": identifier})

    if user.get("status") == "PENDING":
        raise HTTPException(status_code=403, detail="Compte en attente de validation par l'administrateur.")
    if (user.get("status") or "ACTIVE") != "ACTIVE":
        raise HTTPException(status_code=403, detail="Compte suspendu ou désactivé. Contactez un administrateur.")

    if user.get("totp_enabled"):
        if not req.totp_code:
            return {"require_totp": True}
        if not totp.check_login(user, req.totp_code):
            raise HTTPException(status_code=401, detail="Code d'authentification invalide")

    settings = await get_settings()
    if requires_2fa(user, settings):
        enabled = settings.get("two_factor_channels") or ["email"]
        preferred = user.get("two_factor_channel", "email")
        channels = ([preferred] if preferred in enabled else []) + [c for c in enabled if c != preferred]
        channel = channels[0]
        cid, code = await _create_otp_challenge(user, channel)
        for channel in channels:
            if await _deliver_otp(user, channel, code):
                if channel != channels[0]:
                    await db.otp_challenges.update_one({"id": cid}, {"$set": {"channel": channel}})
                return {"require_2fa": True, "challenge_id": cid, "channel": channel}
        await db.otp_challenges.delete_one({"id": cid})
        await db.platform_settings.update_one(
            {"_id": "global"}, {"$set": {"two_factor_delivery_disabled": True}}, upsert=True
        )
        logger.warning("2FA globally disabled after all configured OTP delivery channels failed")
        settings["two_factor_delivery_disabled"] = True

    await _record_login(user, request)
    token = create_access_token(str(user["_id"]), email, user["role"], user.get("token_version", 0))
    return {"token": token, "user": _user_public(user)}


class GoogleLoginReq(BaseModel):
    credential: str
    role: str = "CLIENT"


@api.get("/auth/google/config")
async def google_config():
    return {"client_id": os.environ.get("GOOGLE_CLIENT_ID", "")}


@api.post("/auth/google")
async def google_login(req: GoogleLoginReq, request: Request):
    client_id = os.environ.get("GOOGLE_CLIENT_ID", "")
    if not client_id:
        raise HTTPException(status_code=503, detail="Connexion Google non configurée.")
    try:
        r = await asyncio.to_thread(
            requests.get, "https://oauth2.googleapis.com/tokeninfo",
            params={"id_token": req.credential}, timeout=10)
    except Exception:
        raise HTTPException(status_code=502, detail="Google est injoignable.")
    info = r.json() if r.status_code == 200 else {}
    if info.get("aud") != client_id or str(info.get("email_verified")).lower() != "true" or not info.get("email"):
        raise HTTPException(status_code=401, detail="Jeton Google invalide.")
    email = info["email"].lower().strip()
    user = await db.users.find_one({"email": email})
    if not user:
        role = "MERCHANT" if req.role.upper() == "MERCHANT" else "CLIENT"
        doc = {
            "name": info.get("name") or email.split("@")[0],
            "email": email,
            "password_hash": hash_password(secrets.token_urlsafe(32)),
            "phone": "", "role": role, "profiles": [role], "country": "",
            "language": "fr", "currency": "", "token_version": 0,
            "phone_verified": False, "email_verified": True,
            "kyc_status": "NONE", "invite_code": gen_invite_code(),
            "referred_by": None, "is_partner": False, "created_at": now_iso(),
            "google_sub": info.get("sub"), "avatar": info.get("picture", ""),
        }
        if role == "MERCHANT":
            doc["merchant_terms_accepted_at"] = now_iso()
            doc["merchant_terms_version"] = "2026-10-26"
        res = await db.users.insert_one(doc)
        doc["_id"] = res.inserted_id
        user = doc
    else:
        if user.get("status") == "PENDING":
            raise HTTPException(status_code=403, detail="Compte en attente de validation par l'administrateur.")
        if (user.get("status") or "ACTIVE") != "ACTIVE":
            raise HTTPException(status_code=403, detail="Compte suspendu ou désactivé. Contactez un administrateur.")
        await db.users.update_one({"_id": user["_id"]}, {"$set": {"email_verified": True, "google_sub": info.get("sub")}})
        user["email_verified"] = True
    await _record_login(user, request)
    token = create_access_token(str(user["_id"]), email, user["role"], user.get("token_version", 0))
    return {"token": token, "user": _user_public(user)}


@api.post("/auth/2fa/verify")
async def verify_2fa(req: TwoFAVerifyReq, request: Request):
    ch = await db.otp_challenges.find_one({"id": req.challenge_id})
    if not ch or ch.get("consumed"):
        raise HTTPException(status_code=400, detail="Session de vérification invalide")
    if ch["expires_at"] < now_iso():
        raise HTTPException(status_code=400, detail="Code expiré. Reconnectez-vous.")
    if ch.get("attempts", 0) >= 5:
        raise HTTPException(status_code=429, detail="Trop de tentatives. Reconnectez-vous.")
    if _hashlib.sha256((req.code or "").strip().encode()).hexdigest() != ch["code_hash"]:
        await db.otp_challenges.update_one({"id": req.challenge_id}, {"$inc": {"attempts": 1}})
        raise HTTPException(status_code=400, detail="Code de vérification incorrect")
    await db.otp_challenges.update_one({"id": req.challenge_id}, {"$set": {"consumed": True}})
    user = await db.users.find_one({"_id": ObjectId(ch["user_id"])})
    if not user:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable")
    user["id"] = str(user["_id"])
    await _record_login(user, request)
    token = create_access_token(str(user["_id"]), user["email"], user["role"], user.get("token_version", 0))
    return {"token": token, "user": _user_public(user)}


@api.get("/auth/me")
async def me(user: dict = Depends(get_current_user)):
    return {"user": _user_public(user)}


def _addr_clean(req: AddressReq) -> dict:
    if len(req.address.strip()) < 5 or not req.city.strip():
        raise HTTPException(status_code=400, detail="Adresse et ville obligatoires")
    return {"label": req.label.strip(), "address": req.address.strip(), "city": req.city.strip(),
            "country": req.country.strip(), "phone": req.phone.strip()}


async def _save_addresses(user: dict, addrs: list):
    if addrs and not any(a.get("is_default") for a in addrs):
        addrs[0]["is_default"] = True
    await db.users.update_one({"_id": oid(user["id"])}, {"$set": {_addr_field(user): addrs}})
    return addrs


@api.get("/me/addresses")
async def list_my_addresses(user: dict = Depends(get_current_user)):
    return {"addresses": user.get(_addr_field(user), [])}


@api.post("/me/addresses")
async def add_my_address(req: AddressReq, user: dict = Depends(get_current_user)):
    addrs = list(user.get(_addr_field(user), []))
    a = {"id": new_id(), **_addr_clean(req), "is_default": req.is_default or not addrs}
    if a["is_default"]:
        for x in addrs:
            x["is_default"] = False
    addrs.append(a)
    return {"addresses": await _save_addresses(user, addrs)}


@api.put("/me/addresses/{addr_id}")
async def update_my_address(addr_id: str, req: AddressReq, user: dict = Depends(get_current_user)):
    addrs = list(user.get(_addr_field(user), []))
    target = next((x for x in addrs if x["id"] == addr_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Adresse introuvable")
    target.update(_addr_clean(req))
    if req.is_default:
        for x in addrs:
            x["is_default"] = x["id"] == addr_id
    elif target.get("is_default"):
        raise HTTPException(status_code=400, detail="Choisissez une autre adresse par défaut avant de retirer celle-ci")
    return {"addresses": await _save_addresses(user, addrs)}


@api.delete("/me/addresses/{addr_id}")
async def delete_my_address(addr_id: str, user: dict = Depends(get_current_user)):
    addrs = [x for x in user.get(_addr_field(user), []) if x["id"] != addr_id]
    if len(addrs) == len(user.get(_addr_field(user), [])):
        raise HTTPException(status_code=404, detail="Adresse introuvable")
    return {"addresses": await _save_addresses(user, addrs)}


@api.post("/auth/merchant-profile")
async def create_merchant_profile(req: MerchantProfileReq, user: dict = Depends(get_current_user)):
    if user.get("role") != "CLIENT":
        raise HTTPException(status_code=403, detail="Seul un compte client peut ajouter un profil commerçant.")
    if not req.use_account_info:
        raise HTTPException(status_code=400, detail="La création du profil commerçant a été annulée.")
    if not req.accept_terms:
        raise HTTPException(status_code=400, detail="L’acceptation des conditions commerçant est obligatoire.")
    profiles = user.get("profiles") or [user.get("role")]
    if "MERCHANT" not in profiles:
        await db.users.update_one(
            {"_id": ObjectId(user["id"])},
            {"$addToSet": {"profiles": {"$each": ["CLIENT", "MERCHANT"]}},
             "$set": {"merchant_terms_accepted_at": now_iso(), "merchant_terms_version": "2026-10-26"}},
        )
    user["profiles"] = list(dict.fromkeys([*profiles, "MERCHANT"]))
    user["role"] = "MERCHANT"
    token = create_access_token(user["id"], user["email"], "MERCHANT", user.get("token_version", 0))
    return {"token": token, "user": _user_public(user)}


@api.post("/auth/switch-profile")
async def switch_profile(req: ProfileSwitchReq, user: dict = Depends(get_current_user)):
    profiles = user.get("profiles") or [user.get("role")]
    if req.profile not in profiles:
        raise HTTPException(status_code=403, detail="Ce profil n’est pas associé à votre compte.")
    user["role"] = req.profile
    token = create_access_token(user["id"], user["email"], req.profile, user.get("token_version", 0))
    return {"token": token, "user": _user_public(user)}


@api.post("/auth/send-phone-otp")
async def send_phone_otp(user: dict = Depends(get_current_user)):
    await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"phone_code": DEMO_OTP}})
    return {"message": "Code OTP envoyé (MOCK)", "demo_otp": DEMO_OTP}


@api.post("/auth/verify-phone")
async def verify_phone(req: VerifyReq, user: dict = Depends(get_current_user)):
    if req.code != user.get("phone_code", DEMO_OTP):
        raise HTTPException(status_code=400, detail="Code OTP invalide")
    await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"phone_verified": True}})
    return {"message": "Téléphone vérifié"}


@api.post("/auth/resend-email")
async def resend_email(background_tasks: BackgroundTasks, user: dict = Depends(get_current_user)):
    code = str(random.randint(100000, 999999))
    await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"email_code": code}})
    background_tasks.add_task(send_verification_email, user["email"], code, user.get("language") or "fr",
                              user.get("name", ""), user.get("country"))
    return {"message": "E-mail de vérification renvoyé"}


@api.post("/auth/verify-email")
async def verify_email(req: VerifyReq, user: dict = Depends(get_current_user)):
    if req.code != user.get("email_code"):
        raise HTTPException(status_code=400, detail="Code e-mail invalide")
    await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"email_verified": True}})
    return {"message": "E-mail vérifié"}


@api.post("/auth/forgot-password")
async def forgot_password(req: ForgotReq, background_tasks: BackgroundTasks):
    email = req.email.lower().strip()
    generic = {"message": "Si cet e-mail est enregistré, un lien de réinitialisation a été envoyé."}
    await db.password_reset_requests.insert_one({"email": email, "created_at": now_iso()})
    recent = await db.password_reset_requests.count_documents(
        {"email": email, "created_at": {"$gt": (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()}})
    if recent > 5:
        return generic
    user = await db.users.find_one({"email": email})
    if not user:
        return generic
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    await db.password_reset_tokens.insert_one({
        "token_hash": token_hash, "user_id": str(user["_id"]), "email": email,
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(), "used": False,
    })
    background_tasks.add_task(send_password_reset_email, user["email"], token, user.get("language") or "fr", user.get("name", ""))
    return generic


@api.post("/auth/reset-password")
async def reset_password(req: ResetReq):
    token_hash = hashlib.sha256(req.token.encode()).hexdigest()
    now = now_iso()
    doc = await db.password_reset_tokens.find_one_and_update(
        {"token_hash": token_hash, "used": False, "expires_at": {"$gt": now}},
        {"$set": {"used": True}},
    )
    if not doc:
        raise HTTPException(status_code=400, detail="Lien invalide ou expiré")
    await db.users.update_one(
        {"_id": ObjectId(doc["user_id"])},
        {"$set": {"password_hash": hash_password(req.password)}, "$inc": {"token_version": 1}},
    )
    await db.password_reset_tokens.delete_many({"user_id": doc["user_id"], "used": False})
    await db.login_attempts.delete_many({"email": doc["email"]})
    await send_message(doc["user_id"], "auth_password_changed", {}, ntype="SECURITY")
    return {"message": "Mot de passe réinitialisé"}


class LanguageReq(BaseModel):
    language: str


@api.put("/auth/language")
async def set_language(req: LanguageReq, user: dict = Depends(get_current_user)):
    if req.language not in messaging.LANGS:
        raise HTTPException(status_code=400, detail="Langue non supportée")
    await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"language": req.language}})
    return {"language": req.language}


@api.post("/auth/logout")
async def logout(user: dict = Depends(get_current_user)):
    await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"last_seen": None}})
    return {"message": "Déconnecté"}


# ---------------- Config ----------------
@api.get("/config/countries")
async def get_countries():
    return {"countries": COUNTRIES}


@api.get("/config/currencies")
async def get_currencies():
    return {"currencies": CURRENCIES}


# ---------------- Legal content (Module 7) ----------------
LEGAL_KINDS = ["terms", "merchant_terms", "privacy", "faq", "contact", "mentions"]
DEFAULT_TERMS_BODY = """Dernière mise à jour : 25 octobre 2026

1. Objet et acceptation
AfriMarket est une place de marché en ligne qui permet aux utilisateurs de découvrir des boutiques, de commander des produits et, sous réserve d’acceptation, de proposer des produits à la vente. En créant un compte ou en utilisant le site, vous acceptez les présentes conditions. Les règles impératives de protection des consommateurs applicables dans votre pays restent pleinement applicables.

2. Rôle de la plateforme
Sauf indication contraire lors d’une commande, le vendeur identifié sur la fiche produit est le vendeur du produit et reste responsable de sa description, de sa disponibilité, de son emballage, de sa conformité et de l’exécution de la vente. AfriMarket fournit des outils de mise en relation, de commande, de paiement ou de suivi selon les services disponibles ; elle n’est pas le fabricant ni le vendeur des produits proposés par les boutiques tierces. Les informations de la commande précisent les parties à la vente et les éventuels services fournis par AfriMarket.

3. Compte et sécurité
Vous devez fournir des informations exactes et à jour, protéger vos identifiants et nous signaler toute utilisation non autorisée. Vous êtes responsable des opérations réalisées depuis votre compte, sous réserve des règles légales applicables. Un compte est personnel ; les comptes marchands doivent être créés par une personne habilitée à engager l’activité concernée. AfriMarket peut demander des vérifications raisonnables, notamment d’identité ou d’activité, avant d’activer certaines fonctions.

4. Commandes, prix et paiement
Les prix, la devise, les frais de livraison, taxes ou droits éventuels et le total estimé sont affichés avant validation de la commande, dans la mesure où ces montants sont connus. Le client vérifie sa commande avant de la confirmer. Une commande n’est acceptée qu’après la confirmation affichée par le site ou le vendeur. Le paiement est traité par le moyen proposé au moment de l’achat ; l’utilisation d’un prestataire de paiement peut être soumise à ses propres conditions. Ne communiquez jamais votre code secret Mobile Money ou mot de passe au vendeur ou au support. Les frais douaniers et taxes à l’importation, lorsqu’ils s’appliquent, sont à la charge de la partie indiquée au paiement et conformément au droit applicable.

5. Livraison, réclamations et retours
Les délais et modalités de livraison sont ceux indiqués lors de la commande et peuvent varier selon le pays, le transporteur et les circonstances. Le client doit fournir une adresse et des coordonnées exactes. En cas de retard, colis manquant, produit endommagé, non conforme ou différent de la commande, contactez le vendeur via les outils de la plateforme et conservez les justificatifs. Les retours, annulations, remboursements et garanties sont soumis aux informations présentées avant l’achat et aux droits impératifs du consommateur de son pays ; rien dans ces conditions ne supprime ces droits.

6. Règles applicables aux vendeurs
Le vendeur doit fournir des descriptions, prix, stocks et informations exacts, respecter les lois et obligations fiscales applicables, livrer les produits commandés et traiter les réclamations conformément au droit applicable. Il garantit disposer des droits nécessaires pour vendre les produits et ne pas proposer d’articles interdits, contrefaits, dangereux ou soumis à restriction sans autorisation. AfriMarket peut modérer une annonce, suspendre une boutique ou limiter un compte en cas de risque, de fraude, de violation de ces conditions ou d’obligation légale ; lorsque cela est approprié, le vendeur peut demander un réexamen.

7. Usages interdits
Il est interdit d’utiliser le site pour frauder, usurper une identité, contourner un paiement, publier un contenu illicite ou trompeur, porter atteinte aux droits d’autrui, perturber le service ou collecter les données d’autres utilisateurs sans autorisation. Les produits et activités interdits par la loi applicable ne peuvent pas être proposés ou achetés.

8. Disponibilité et responsabilité
AfriMarket cherche à assurer le bon fonctionnement du service, sans garantir une disponibilité continue ni l’absence d’erreurs. La plateforme peut être temporairement interrompue pour maintenance, sécurité ou raison technique. Dans la mesure permise par la loi, AfriMarket n’est pas responsable des actes ou omissions indépendants des vendeurs, transporteurs ou prestataires de paiement ; cette clause ne limite pas les responsabilités qui ne peuvent légalement être exclues, notamment en cas de faute, de dommage corporel ou de droits impératifs du consommateur.

9. Données personnelles et propriété intellectuelle
Les données sont traitées conformément à la Politique de confidentialité accessible sur le site. Les contenus et éléments de la plateforme sont protégés par les droits applicables. En publiant une annonce, le vendeur autorise AfriMarket à afficher et promouvoir le contenu dans le cadre du fonctionnement du service, sans transfert de propriété intellectuelle.

10. Réclamations, suspension et modification
Pour toute question ou réclamation, utilisez les coordonnées de contact publiées sur le site et indiquez la référence de commande si nécessaire. AfriMarket peut mettre à jour ces conditions pour refléter l’évolution du service ou du droit. La version applicable est celle présentée au moment de l’utilisation ou de la commande, sous réserve des règles de notification imposées par la loi. Les dispositions invalides sont écartées dans la seule mesure nécessaire, sans affecter les autres.

11. Droit applicable
Les présentes conditions sont soumises aux lois applicables dans le pays concerné, sans priver les consommateurs des protections impératives dont ils bénéficient. Les parties peuvent rechercher une solution amiable avant de saisir les autorités ou tribunaux compétents selon les règles applicables."""

LEGAL_DEFAULTS = {
    "terms": {"title": "Conditions générales d’utilisation et de vente",
              "body": DEFAULT_TERMS_BODY},
    "merchant_terms": {"title": "Conditions commerçant",
                       "body": """Dernière mise à jour : 26 octobre 2026

1. Objet et acceptation
Ces conditions complètent les Conditions générales d’utilisation et de vente d’AfriMarket. Elles s’appliquent à toute personne qui active un profil commerçant ou exploite une boutique. En acceptant, vous confirmez avoir lu ces conditions et être habilité à engager l’activité que vous représentez.

2. Identité et conformité
Vous fournissez des informations exactes et à jour sur vous-même, votre activité, vos boutiques, les produits et les coordonnées de contact. Vous êtes responsable d’obtenir et de maintenir les immatriculations, autorisations, licences, documents fiscaux et autres justificatifs requis dans chaque pays où vous vendez. AfriMarket peut demander des vérifications d’identité ou d’activité avant l’ouverture ou la poursuite de votre activité.

3. Annonces et produits
Vous devez publier des descriptions, prix, stocks, images, garanties et caractéristiques fidèles. Vous garantissez que vous détenez les droits nécessaires sur les produits et contenus publiés. Les produits contrefaits, volés, dangereux, illicites, trompeurs ou soumis à restriction sans autorisation sont interdits. Vous respectez les règles de sécurité, d’étiquetage, de propriété intellectuelle, de protection des consommateurs et d’import-export applicables.

4. Prix, commandes et service client
Vous indiquez clairement les prix et informations nécessaires à la décision d’achat. Vous honorez les commandes acceptées, maintenez vos stocks à jour, préparez les colis correctement et répondez rapidement aux demandes concernant vos ventes. Vous ne devez pas annuler une commande sans motif légitime ni demander au client de régler hors de la plateforme lorsque le paiement y est proposé.

5. Livraison, retours et remboursements
Vous respectez les délais et modalités annoncés, coopérez avec le transporteur et fournissez les informations de suivi disponibles. Vous traitez les retards, pertes, dommages, défauts et produits non conformes de manière équitable. Les annulations, retours, remboursements, garanties et droits du consommateur suivent les conditions annoncées et les lois impératives applicables ; vous ne pouvez pas les écarter par une politique de boutique.

6. Paiements, frais et fiscalité
Les commissions, frais, modalités de versement et éventuelles réserves sont ceux présentés par AfriMarket avant ou pendant l’utilisation des services. Vous fournissez des coordonnées de paiement exactes et êtes responsable des impôts, taxes, droits de douane et obligations de facturation liés à votre activité. Les versements peuvent être différés pendant une vérification, une réclamation, un remboursement ou une obligation légale, conformément aux règles applicables.

7. Plusieurs boutiques et compte
Un même profil commerçant peut gérer plusieurs boutiques. Chaque boutique doit avoir un nom et des informations propres, exactes et non trompeuses. Vous êtes responsable de toutes les activités réalisées depuis votre compte et de l’accès donné à vos collaborateurs. Le profil commerçant partage les informations de compte et les identifiants de connexion de votre profil client associé.

8. Données et communications
Vous n’utilisez les données des clients que pour exécuter les commandes, répondre aux demandes et respecter vos obligations légales. Vous les protégez, ne les vendez pas et ne les réutilisez pas pour des communications non sollicitées. Vous respectez la Politique de confidentialité et les règles de protection des données applicables.

9. Contrôles et mesures
AfriMarket peut examiner, masquer ou retirer une annonce, demander des justificatifs, suspendre une boutique ou limiter un compte lorsqu’il existe un risque pour les utilisateurs, une suspicion de fraude, une violation des présentes conditions ou une obligation légale. Lorsque la loi et les circonstances le permettent, le commerçant est informé du motif et peut demander un réexamen. Les mesures de la plateforme ne remplacent pas les procédures prévues par la loi.

10. Responsabilité et fin d’utilisation
Vous demeurez responsable de vos produits, ventes, obligations professionnelles et échanges avec les clients. Les limitations de responsabilité d’AfriMarket prévues dans les Conditions générales s’appliquent dans la mesure permise par la loi et ne suppriment aucune responsabilité impérative. Vous pouvez cesser d’utiliser le profil commerçant ; les commandes, réclamations, remboursements, paiements et obligations déjà engagés doivent toutefois être traités.

11. Droit applicable
Ces conditions s’interprètent avec les Conditions générales et les règles impératives du pays concerné. En cas de différence, les protections légales obligatoires prévalent. Les parties peuvent rechercher une solution amiable avant de saisir les autorités ou tribunaux compétents."""},
    "privacy": {"title": "Politique de confidentialité",
                "body": "Vos données sont utilisées uniquement pour le fonctionnement de la démonstration. Les documents d'identité (KYC) sont protégés et accessibles uniquement aux administrateurs autorisés."},
    "faq": {"title": "FAQ",
            "body": "Comment créer un compte ? Cliquez sur « Créer un compte ». Comment vendre ? Créez un compte commerçant, vérifiez votre identité (KYC), créez votre boutique et soumettez-la à validation. Comment fonctionnent les recettes ? Selon votre type de client (Partenaire, Professionnel, Entreprise), chaque achat peut générer des recettes. Les articles en promotion sont vendus au prix promo et ne génèrent pas de bonus."},
    "contact": {"title": "Contact",
                "body": "Pour toute question : support@afrimarket.demo. Ceci est une démonstration ; les coordonnées sont fictives."},
    "mentions": {"title": "Mentions légales",
                 "body": "AfriMarket — plateforme de démonstration. Éditeur, hébergeur et informations légales à compléter."},
}


def _merged_legal(settings: dict) -> dict:
    stored = settings.get("legal_content") or {}
    out = {}
    for k in LEGAL_KINDS:
        d = LEGAL_DEFAULTS[k]
        s = stored.get(k) or {}
        title = (s.get("title") or "").strip() or d["title"]
        body = (s.get("body") or "").strip() or d["body"]
        if k == "terms" and body == "Plateforme de démonstration. Les transactions sont simulées et n'engagent aucune valeur réelle.":
            body = d["body"]
            title = d["title"]
        out[k] = {"title": title, "body": body}
    return out


@api.get("/legal")
async def get_legal():
    settings = await get_settings()
    return {"content": _merged_legal(settings)}


# ---------------- Earnings validation (bonus / recettes / marges) ----------------
EARNING_WALLETS = ["bonus_promo", "earning_partner", "earning_pro", "earning_enterprise"]
EARNING_LABELS = {"bonus_promo": "Bonus promo", "earning_partner": "Recette partenaire",
                  "earning_pro": "Recette professionnel", "earning_enterprise": "Recette entreprise"}


@api.get("/admin/earnings")
async def admin_list_earnings(status: Optional[str] = None, user: dict = Depends(require_module("finance"))):
    q = {"wallet": {"$in": EARNING_WALLETS}}
    q["status"] = status if status else {"$in": ["PENDING", "AWAITING_VALIDATION"]}
    txs = await db.wallet_transactions.find(q).sort("created_at", -1).to_list(2000)
    uids = list({t["user_id"] for t in txs})
    users = {}
    if uids:
        obj_ids = [ObjectId(u) for u in uids if oid(u)]
        async for u in db.users.find({"_id": {"$in": obj_ids}}):
            users[str(u["_id"])] = u
    out = []
    for t in txs:
        u = users.get(t["user_id"], {})
        out.append({
            "id": t["id"], "user_id": t["user_id"],
            "client_name": u.get("name", "—"), "client_email": u.get("email", ""),
            "wallet": t["wallet"], "wallet_label": EARNING_LABELS.get(t["wallet"], t["wallet"]),
            "amount": t["amount"], "currency": t["currency"], "status": t["status"],
            "order_id": t.get("order_id"), "description": t.get("description", ""),
            "created_at": t.get("created_at"), "delivered_at": t.get("delivered_at"),
        })
    counts = {
        "awaiting": sum(1 for t in txs if t["status"] == "AWAITING_VALIDATION"),
        "pending_delivery": sum(1 for t in txs if t["status"] == "PENDING"),
    }
    return {"earnings": out, "counts": counts}


@api.post("/admin/earnings/{tx_id}/validate")
async def admin_validate_earning(tx_id: str, request: Request, user: dict = Depends(require_module("finance"))):
    tx = await db.wallet_transactions.find_one({"id": tx_id})
    if not tx or tx["wallet"] not in EARNING_WALLETS:
        raise HTTPException(status_code=404, detail="Transaction introuvable")
    if tx["status"] != "AWAITING_VALIDATION":
        raise HTTPException(status_code=400, detail="Seuls les gains livrés (en attente de validation) peuvent être validés")
    await db.wallet_transactions.update_one(
        {"id": tx_id}, {"$set": {"status": "AVAILABLE", "kind": "AVAILABLE",
                                 "validated_by": user["id"], "validated_at": now_iso()}})
    await audit_log(user, "VALIDATE_EARNING", "wallet_tx", tx_id, tx["status"], "AVAILABLE", _client_ip(request))
    await send_message(tx["user_id"], "client_earnings_validated", {"amount": _m(tx["amount"], tx["currency"])},
                       "/account/wallet", "EARNING_VALIDATED")
    return {"message": "Gain validé et rendu disponible"}


@api.post("/admin/earnings/{tx_id}/reject")
async def admin_reject_earning(tx_id: str, request: Request, user: dict = Depends(require_module("finance"))):
    tx = await db.wallet_transactions.find_one({"id": tx_id})
    if not tx or tx["wallet"] not in EARNING_WALLETS:
        raise HTTPException(status_code=404, detail="Transaction introuvable")
    if tx["status"] not in ("AWAITING_VALIDATION", "PENDING"):
        raise HTTPException(status_code=400, detail="Ce gain ne peut plus être rejeté")
    await db.wallet_transactions.update_one(
        {"id": tx_id}, {"$set": {"status": "REJECTED", "kind": "REJECTED",
                                 "validated_by": user["id"], "validated_at": now_iso()}})
    await audit_log(user, "REJECT_EARNING", "wallet_tx", tx_id, tx["status"], "REJECTED", _client_ip(request))
    await send_message(tx["user_id"], "client_earnings_rejected", {"amount": _m(tx["amount"], tx["currency"]),
                       "reason": "vérification administrative"}, "/account/wallet", "EARNING_REJECTED")
    return {"message": "Gain rejeté"}


# ---------------- FX rates & customs ----------------
@api.get("/fx/rates")
async def fx_rates():
    try:
        return await fx.get_rates()
    except Exception:
        raise HTTPException(status_code=503, detail="Taux de change indisponibles")


@api.post("/admin/fx/refresh")
async def fx_refresh(user: dict = Depends(require_module("settings"))):
    try:
        d = await fx.get_rates(force=True)
    except Exception:
        raise HTTPException(status_code=503, detail="API de taux de change injoignable")
    return {"updated_at": d["updated_at"], "source": d["source"], "count": len(d["rates"])}


@api.get("/admin/customs")
async def admin_list_customs(user: dict = Depends(require_module("settings"))):
    rows = await db.customs_rules.find({}, {"_id": 0}).sort("country", 1).to_list(500)
    return {"rules": rows}


@api.post("/admin/customs")
async def admin_create_customs(req: CustomsRuleReq, request: Request, user: dict = Depends(require_module("settings"))):
    if not req.country or req.rate_percent is None:
        raise HTTPException(status_code=400, detail="Pays et taux requis")
    if req.country not in {c["name"] for c in COUNTRIES}:
        raise HTTPException(status_code=400, detail="Pays inconnu")
    if not 0 <= req.rate_percent <= 100:
        raise HTTPException(status_code=400, detail="Le taux doit être entre 0 et 100 %")
    if await db.customs_rules.find_one({"country": req.country}):
        raise HTTPException(status_code=400, detail="Une règle existe déjà pour ce pays")
    doc = {"id": new_id(), "country": req.country, "rate_percent": round(min(100.0, max(0.0, req.rate_percent)), 2),
           "enabled": True if req.enabled is None else bool(req.enabled), "created_at": now_iso()}
    await db.customs_rules.insert_one(dict(doc))
    await audit_log(user, "CREATE_CUSTOMS", "customs", doc["id"], None, f"{doc['country']} {doc['rate_percent']}%", _client_ip(request))
    return {"rule": doc}


@api.put("/admin/customs/{rid}")
async def admin_update_customs(rid: str, req: CustomsRuleReq, request: Request, user: dict = Depends(require_module("settings"))):
    upd = {}
    if req.rate_percent is not None:
        if not 0 <= req.rate_percent <= 100:
            raise HTTPException(status_code=400, detail="Le taux doit être entre 0 et 100 %")
        upd["rate_percent"] = round(req.rate_percent, 2)
    if req.enabled is not None:
        upd["enabled"] = bool(req.enabled)
    res = await db.customs_rules.update_one({"id": rid}, {"$set": upd}) if upd else None
    if res is not None and res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Règle introuvable")
    await audit_log(user, "UPDATE_CUSTOMS", "customs", rid, None, upd, _client_ip(request))
    return {"rule": await db.customs_rules.find_one({"id": rid}, {"_id": 0})}


@api.delete("/admin/customs/{rid}")
async def admin_delete_customs(rid: str, request: Request, user: dict = Depends(require_module("settings"))):
    res = await db.customs_rules.delete_one({"id": rid})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Règle introuvable")
    await audit_log(user, "DELETE_CUSTOMS", "customs", rid, None, None, _client_ip(request))
    return {"message": "Règle supprimée"}


# ---------------- Taxes per country/zone (Module 7) ----------------
@api.get("/admin/taxes")
async def admin_list_taxes(user: dict = Depends(require_module("settings"))):
    settings = await get_settings()
    rows = await db.tax_rules.find({}).sort("country", 1).to_list(500)
    return {"taxes": [serialize(r) for r in rows], "taxes_enabled": bool(settings.get("taxes_enabled", False))}


@api.post("/admin/taxes")
async def admin_create_tax(req: TaxRuleReq, request: Request, user: dict = Depends(require_module("settings"))):
    doc = {"id": new_id(), "country": req.country, "zone": (req.zone or "").strip(),
           "rate": round(max(0.0, float(req.rate)), 4), "label": (req.label or "TVA").strip(),
           "enabled": bool(req.enabled), "created_at": now_iso()}
    await db.tax_rules.insert_one(doc)
    await audit_log(user, "CREATE_TAX", "tax", doc["id"], None, f"{doc['country']} {doc['rate']}", _client_ip(request))
    return {"tax": serialize(doc)}


@api.put("/admin/taxes/{tid}")
async def admin_update_tax(tid: str, req: TaxRuleUpdateReq, request: Request, user: dict = Depends(require_module("settings"))):
    row = await db.tax_rules.find_one({"id": tid})
    if not row:
        raise HTTPException(status_code=404, detail="Règle de taxe introuvable")
    upd = {}
    if req.country is not None:
        upd["country"] = req.country
    if req.zone is not None:
        upd["zone"] = req.zone.strip()
    if req.rate is not None:
        upd["rate"] = round(max(0.0, float(req.rate)), 4)
    if req.label is not None:
        upd["label"] = req.label.strip()
    if req.enabled is not None:
        upd["enabled"] = bool(req.enabled)
    if upd:
        await db.tax_rules.update_one({"id": tid}, {"$set": upd})
    await audit_log(user, "UPDATE_TAX", "tax", tid, None, upd, _client_ip(request))
    fresh = await db.tax_rules.find_one({"id": tid})
    return {"tax": serialize(fresh)}


@api.delete("/admin/taxes/{tid}")
async def admin_delete_tax(tid: str, request: Request, user: dict = Depends(require_module("settings"))):
    res = await db.tax_rules.delete_one({"id": tid})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Règle de taxe introuvable")
    await audit_log(user, "DELETE_TAX", "tax", tid, None, None, _client_ip(request))
    return {"message": "Règle supprimée"}


# ---------------- Shops ----------------
async def _shop_or_404(shop_id: str):
    shop = await db.shops.find_one({"id": shop_id})
    if not shop:
        raise HTTPException(status_code=404, detail="Boutique introuvable")
    return shop


async def _my_shop(user: dict):
    if user.get("active_shop_id"):
        shop = await db.shops.find_one({"owner_id": user["id"], "id": user["active_shop_id"]})
        if shop:
            return shop
    return await db.shops.find_one({"owner_id": user["id"]}, sort=[("created_at", -1)])


def _img_bytes(s: str) -> int:
    """Approx byte weight of an image value: decoded size for data: URLs, else string length."""
    if not s:
        return 0
    if s.startswith("data:"):
        try:
            b64 = s.split(",", 1)[1]
            return (len(b64) * 3) // 4
        except Exception:
            return len(s.encode("utf-8"))
    return len(s.encode("utf-8"))


def _product_img_bytes(image: str, gallery: list, description_images: list = None) -> int:
    return (_img_bytes(image or "") + sum(_img_bytes(g) for g in (gallery or []))
            + sum(_img_bytes(g) for g in (description_images or [])))


async def _shop_storage_bytes(shop_id: str, exclude_product_id: str = None) -> int:
    total = 0
    shop = await db.shops.find_one({"id": shop_id}, {"homepage_images": 1})
    total += sum(_img_bytes(image) for image in (shop or {}).get("homepage_images", []))
    async for p in db.products.find({"shop_id": shop_id, "status": {"$ne": "DELETED"}},
                                    {"image": 1, "gallery": 1, "description_images": 1, "id": 1}):
        if exclude_product_id and p.get("id") == exclude_product_id:
            continue
        total += _product_img_bytes(p.get("image", ""), p.get("gallery", []), p.get("description_images", []))
    return total


def _mb(bytes_: int) -> float:
    return round(bytes_ / (1024 * 1024), 3)


def _shop_geo_data(req: ShopReq) -> dict:
    """Shop payload; GPS is validated when given and left untouched (not nulled) when omitted."""
    data = req.model_dump()
    if data.get("lat") is None and data.get("lon") is None:
        data.pop("lat"), data.pop("lon")
    else:
        try:
            data["lat"], data["lon"] = geo_rules.validate_coords(data.get("lat"), data.get("lon"))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    return data


@api.post("/shops")
async def create_shop(req: ShopReq, user: dict = Depends(require_roles("MERCHANT"))):
    if not req.name.strip() or not req.country.strip() or not req.city.strip():
        raise HTTPException(status_code=400, detail="Le nom de la boutique, le pays et la ville sont obligatoires.")
    settings = await get_settings()
    if settings.get("kyc_enabled", True) and not await db.merchant_verifications.find_one({"user_id": user["id"]}):
        raise HTTPException(status_code=403, detail="Soumettez votre vérification KYC avant de créer une boutique.")
    cur = currency_for_country(req.country)
    doc = {
        "id": new_id(),
        "owner_id": user["id"],
        "owner_name": user["name"],
        **_shop_geo_data(req),
        "currency": cur["code"],
        "currency_symbol": cur["symbol"],
        "status": "DRAFT",
        "rejection_reason": "",
        "coefficients": {"partner": 0.5, "professional": 0.5, "enterprise": 0.5},
        "payment_provider": "MONITY_WORLD",
        "payment_config": {},
        "homepage_images": [],
        "created_at": now_iso(),
        "is_demo": False,
    }
    await db.shops.insert_one(doc)
    sp = await sourcing_points.sync_shop_sale_point(doc, user)
    if sp:
        doc["sale_point_id"] = sp["id"]
    await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"active_shop_id": doc["id"]}})
    await audit_log(user, "CREATE_SHOP", "shop", doc["id"], None, doc["name"])
    return {"shop": serialize(doc)}


@api.get("/shops/mine")
async def my_shop(shop_id: Optional[str] = None, user: dict = Depends(require_roles("MERCHANT"))):
    shops = await db.shops.find({"owner_id": user["id"]}).sort("created_at", -1).to_list(500)
    selected = next((s for s in shops if s["id"] == shop_id), None) if shop_id else None
    if not selected:
        selected = next((s for s in shops if s["id"] == user.get("active_shop_id")), None)
    if not selected and shops:
        selected = shops[0]
    result = [serialize(row) for row in shops]
    selected_out = next((s for s in result if selected and s["id"] == selected["id"]), None)
    if selected_out:
        selected_out["storage_used_mb"] = _mb(await _shop_storage_bytes(selected_out["id"]))
        selected_out["product_count"] = await db.products.count_documents(
            {"shop_id": selected_out["id"], "status": {"$ne": "DELETED"}}
        )
    return {"shop": selected_out, "shops": result}


@api.put("/shops/mine/active")
async def set_active_shop(req: ActiveShopReq, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await db.shops.find_one({"id": req.shop_id, "owner_id": user["id"]})
    if not shop:
        raise HTTPException(status_code=404, detail="Boutique introuvable")
    await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"active_shop_id": shop["id"]}})
    return {"shop": serialize(shop)}


@api.post("/shops/{shop_id}/submit")
async def submit_shop(shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _shop_or_404(shop_id)
    if shop["owner_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    await db.shops.update_one({"id": shop_id}, {"$set": {"status": "SUBMITTED"}})
    await audit_log(user, "SUBMIT_SHOP", "shop", shop_id, shop["status"], "SUBMITTED")
    async for a in db.users.find({"role": {"$in": ["SUPER_ADMIN", "ADMIN"]}}):
        await notify(str(a["_id"]), "SHOP_SUBMITTED", "Nouvelle demande de boutique",
                     f"{shop['name']} attend validation.", "/admin/shops")
    return {"message": "Boutique soumise pour validation"}


@api.put("/shops/{shop_id}")
async def update_shop(shop_id: str, req: ShopReq, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _shop_or_404(shop_id)
    if shop["owner_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    data = _shop_geo_data(req)
    await db.shops.update_one({"id": shop_id}, {"$set": data})
    await sourcing_points.sync_shop_sale_point({**shop, **data}, user)
    return {"message": "Boutique mise à jour"}


@api.put("/shops/{shop_id}/storefront-images")
async def update_shop_storefront_images(shop_id: str, req: ShopStorefrontImagesReq,
                                       user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _shop_or_404(shop_id)
    if shop["owner_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    images = [image.strip() for image in req.images if isinstance(image, str) and image.strip()]
    if len(images) > 10 or any(
        len(image) > 2048 or not image.startswith(("https://", "http://", "/api/files/")) for image in images
    ):
        raise HTTPException(status_code=400, detail="Maximum 10 images, avec des liens valides")
    settings = await get_settings()
    quota_mb = shop.get("storage_quota_mb") or settings.get("default_storage_quota_mb", 0) or 0
    if quota_mb > 0:
        old_size = sum(_img_bytes(image) for image in shop.get("homepage_images", []))
        used = await _shop_storage_bytes(shop_id)
        new_size = sum(_img_bytes(image) for image in images)
        if used - old_size + new_size > quota_mb * 1024 * 1024:
            raise HTTPException(status_code=403, detail=f"Quota de stockage atteint ({quota_mb} Mo).")
    await db.shops.update_one({"id": shop_id}, {"$set": {"homepage_images": images}})
    await audit_log(user, "UPDATE_SHOP_IMAGES", "shop", shop_id, len(shop.get("homepage_images", [])), len(images))
    return {"images": images}


@api.put("/shops/{shop_id}/coefficients")
async def update_coefficients(shop_id: str, req: CoefficientsReq, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _shop_or_404(shop_id)
    if shop["owner_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    await db.shops.update_one({"id": shop_id}, {"$set": {"coefficients": req.model_dump()}})
    await audit_log(user, "UPDATE_COEFFICIENTS", "shop", shop_id, shop.get("coefficients"), req.model_dump())
    return {"message": "Coefficients mis à jour"}


def _public_shop(shop: dict) -> dict:
    s = serialize(shop)
    for k in ("coefficients", "rejection_reason", "tax_number", "payment_config",
              "commission_rate", "product_quota", "storage_quota_mb", "suspension_reason"):
        s.pop(k, None)
    return s


@api.get("/shops")
async def list_shops(q: Optional[str] = None, country: Optional[str] = None, city: Optional[str] = None):
    query = {"status": "APPROVED", "suspended": {"$ne": True}}
    if q:
        query["name"] = {"$regex": q, "$options": "i"}
    query["country"] = {"$nin": list(await payapis.disabled_countries())}
    if country:
        query["country"] = {"$eq": country, **query["country"]}
    if city:
        query["city"] = {"$regex": city, "$options": "i"}
    shops = await db.shops.find(query).to_list(200)
    return {"shops": [_public_shop(s) for s in shops]}


@api.get("/shops/{shop_id}")
async def get_shop(shop_id: str):
    shop = await _shop_or_404(shop_id)
    if shop.get("suspended") or shop.get("status") != "APPROVED" or shop.get("country") in await payapis.disabled_countries():
        raise HTTPException(status_code=404, detail="Boutique indisponible")
    return {"shop": _public_shop(shop)}


# ---------------- KYC ----------------
@api.post("/kyc")
async def submit_kyc(req: KycReq, user: dict = Depends(require_roles("MERCHANT"))):
    settings = await get_settings()
    if not settings.get("kyc_enabled", True):
        raise HTTPException(status_code=403, detail="La vérification KYC est désactivée par l’administration.")
    doc = {
        "id": new_id(), "user_id": user["id"], "user_name": user["name"],
        **req.model_dump(), "status": "EN_ATTENTE", "created_at": now_iso(),
    }
    await db.merchant_verifications.replace_one({"user_id": user["id"]}, doc, upsert=True)
    await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"kyc_status": "EN_ATTENTE"}})
    await audit_log(user, "SUBMIT_KYC", "kyc", doc["id"], None, req.doc_type)
    return {"message": "Document soumis pour vérification"}


@api.get("/kyc/mine")
async def my_kyc(user: dict = Depends(require_roles("MERCHANT"))):
    profiles = user.get("profiles") or [user.get("role")]
    if "MERCHANT" not in profiles:
        raise HTTPException(status_code=403, detail="La vérification KYC est réservée aux comptes commerçants.")
    settings = await get_settings()
    kyc = await db.merchant_verifications.find_one({"user_id": user["id"]})
    if kyc:
        k = serialize(kyc)
        k.pop("file_data", None)
        return {"kyc": k, "enabled": bool(settings.get("kyc_enabled", True))}
    return {"kyc": None, "enabled": bool(settings.get("kyc_enabled", True))}


# ---------------- Products ----------------
def _normalize_variants(variants):
    """Assign ids and coerce numeric fields for product variants."""
    out = []
    for v in (variants or []):
        if not isinstance(v, dict):
            continue
        out.append({
            "id": v.get("id") or new_id(),
            "label": str(v.get("label", "")).strip(),
            "attributes": v.get("attributes") or {},
            "type": str(v.get("type", "") or "").strip()[:100],
            "description": str(v.get("description", "") or "").strip()[:1000],
            "sku": (v.get("sku") or gen_sku()),
            "stock": max(0, int(v.get("stock", 0) or 0)),
            "sold": max(0, int(v.get("sold", 0) or 0)),
            "price_simple": float(v.get("price_simple", 0) or 0),
            "price_partner": float(v.get("price_partner", 0) or 0),
            "price_pro": float(v.get("price_pro", 0) or 0),
            "price_enterprise": float(v.get("price_enterprise", 0) or 0),
            "image": v.get("image", ""),
        })
    return out


def _provenance_fields(data: dict, shop: dict) -> dict:
    try:
        return geo_rules.build_provenance(data, shop)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@api.post("/products")
async def create_product(req: ProductReq, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _my_shop(user)
    if not shop or shop["status"] != "APPROVED":
        raise HTTPException(status_code=403, detail="Votre boutique doit être approuvée")
    if shop.get("suspended"):
        raise HTTPException(status_code=403, detail="Votre boutique est suspendue")
    settings = await get_settings()
    quota = shop.get("product_quota") or settings.get("default_product_quota", 0) or 0
    if quota > 0:
        count = await db.products.count_documents({"shop_id": shop["id"], "status": {"$ne": "DELETED"}})
        if count >= quota:
            raise HTTPException(status_code=403, detail=f"Quota de produits atteint ({quota}). Contactez l'administrateur.")
    await categories.check_pair(req.category, req.subcategory)
    storage_quota_mb = shop.get("storage_quota_mb") or settings.get("default_storage_quota_mb", 0) or 0
    if storage_quota_mb > 0:
        used = await _shop_storage_bytes(shop["id"])
        new_bytes = _product_img_bytes(req.image, req.gallery, req.description_images)
        if used + new_bytes > storage_quota_mb * 1024 * 1024:
            raise HTTPException(status_code=403, detail=f"Quota de stockage atteint ({storage_quota_mb} Mo). Réduisez le poids des images ou contactez l'administrateur.")
    data = req.model_dump()
    data.update(_provenance_fields(data, shop))
    data["sku"] = data.get("sku") or gen_sku()
    data["variants"] = _normalize_variants(data.get("variants"))
    if data["variants"]:
        data["stock"] = sum(v["stock"] for v in data["variants"])
    doc = {
        "id": new_id(), "shop_id": shop["id"], "shop_name": shop["name"],
        "currency": shop["currency"], "currency_symbol": shop.get("currency_symbol", ""),
        **data, "status": "ACTIVE", "moderation_status": "PENDING", "moderation_reason": "",
        "views": 0, "sold": 0, "flagged": False,
        "initial_stock": data.get("stock", 0), "created_at": now_iso(), "is_demo": False,
    }
    await db.products.insert_one(doc)
    await db.inventory_movements.insert_one({
        "id": new_id(), "product_id": doc["id"], "shop_id": shop["id"], "type": "ENTREE",
        "quantity": data.get("stock", 0), "reason": "Stock initial", "actor_id": user["id"],
        "created_at": now_iso(),
    })
    await audit_log(user, "CREATE_PRODUCT", "product", doc["id"], None, doc["name"])
    await _notify_moderators("PRODUCT_MODERATION", "Produit à valider",
                             f"Nouveau produit « {doc['name']} » ({shop['name']}) en attente de modération.", "/admin/products")
    return {"product": serialize(doc)}


async def _notify_moderators(ntype: str, title: str, message: str, link: str = None):
    async for a in db.users.find({"role": {"$in": ["SUPER_ADMIN", "ADMIN", "MODERATOR", "PRODUCT_MANAGER"]}}):
        await notify(str(a["_id"]), ntype, title, message, link)


@api.get("/products/mine")
async def my_products(all_shops: bool = False, user: dict = Depends(require_roles("MERCHANT"))):
    if all_shops:
        ids = [s["id"] async for s in db.shops.find({"owner_id": user["id"]}, {"id": 1})]
    else:
        shop = await _my_shop(user)
        ids = [shop["id"]] if shop else []
    if not ids:
        return {"products": []}
    products = await db.products.find({"shop_id": {"$in": ids}, "status": {"$ne": "DELETED"}}).to_list(2000)
    return {"products": [_merchant_product_view(p) for p in products]}


@api.put("/products/{product_id}")
async def update_product(product_id: str, req: ProductReq, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _my_shop(user)
    product = await db.products.find_one({"id": product_id})
    if not product or not shop or product["shop_id"] != shop["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    await categories.check_pair(req.category, req.subcategory)
    settings = await get_settings()
    storage_quota_mb = shop.get("storage_quota_mb") or settings.get("default_storage_quota_mb", 0) or 0
    if storage_quota_mb > 0:
        used_excl = await _shop_storage_bytes(shop["id"], exclude_product_id=product_id)
        new_bytes = _product_img_bytes(req.image, req.gallery, req.description_images)
        if used_excl + new_bytes > storage_quota_mb * 1024 * 1024:
            raise HTTPException(status_code=403, detail=f"Quota de stockage atteint ({storage_quota_mb} Mo). Réduisez le poids des images.")
    upd = req.model_dump()
    upd.update(_provenance_fields(upd, shop))
    upd["variants"] = _normalize_variants(upd.get("variants"))
    if upd["variants"]:
        upd["stock"] = sum(v["stock"] for v in upd["variants"])
    old_prices = {k: product.get(k) for k in ("price_simple", "price_partner", "price_pro", "price_enterprise")}
    if product.get("moderation_status") == "APPROVED":
        await db.products.update_one({"id": product_id}, {"$set": {
            "pending_update": upd, "pending_update_at": now_iso(), "pending_update_reason": "",
        }})
        message = "Modification envoyée en modération. La version actuellement approuvée reste en ligne."
    else:
        upd["moderation_status"] = "PENDING"
        upd["moderation_reason"] = ""
        upd["daily_offer.status"] = "EXPIRED"
        await db.products.update_one({"id": product_id}, {"$set": upd})
        message = "Article mis à jour (en attente de modération)"
    await audit_log(user, "UPDATE_PRODUCT", "product", product_id, old_prices, {"price_simple": req.price_simple})
    await _notify_moderators("PRODUCT_MODERATION", "Produit modifié à revalider",
                             f"Le produit « {product['name']} » a été modifié et attend une nouvelle validation.", "/admin/products")
    return {"message": message}


@api.delete("/products/{product_id}")
async def delete_product(product_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _my_shop(user)
    product = await db.products.find_one({"id": product_id})
    if not product or not shop or product["shop_id"] != shop["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    await db.products.update_one({"id": product_id}, {"$set": {"status": "DELETED"}})
    await _purge_files([_file_path_from_url(url) for url in _product_image_urls(product)], user["id"],
                       keep_used_by_other_products=product_id)
    await audit_log(user, "DELETE_PRODUCT", "product", product_id, product["name"], None)
    return {"message": "Article supprimé"}


@api.post("/products/{product_id}/stock")
async def adjust_stock(product_id: str, req: StockAdjustReq, user: dict = Depends(require_roles("MERCHANT"))):
    product = await db.products.find_one({"id": product_id})
    shop = await db.shops.find_one({"id": product["shop_id"], "owner_id": user["id"]}) if product else None
    if not product or not shop:
        raise HTTPException(status_code=403, detail="Accès refusé")
    new_stock = max(0, product.get("stock", 0) + req.delta)
    await db.products.update_one({"id": product_id}, {"$set": {"stock": new_stock}})
    await db.inventory_movements.insert_one({
        "id": new_id(), "product_id": product_id, "shop_id": shop["id"],
        "type": "ENTREE" if req.delta >= 0 else "SORTIE", "quantity": abs(req.delta),
        "reason": req.reason or "Ajustement manuel", "actor_id": user["id"], "created_at": now_iso(),
    })
    await audit_log(user, "ADJUST_STOCK", "product", product_id, product.get("stock"), new_stock)
    return {"message": "Stock ajusté", "stock": new_stock}


@api.get("/products/{product_id}/movements")
async def stock_movements(product_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _my_shop(user)
    product = await db.products.find_one({"id": product_id})
    if not product or not shop or product["shop_id"] != shop["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    movements = await db.inventory_movements.find({"product_id": product_id}).sort("created_at", -1).to_list(200)
    return {"movements": [serialize(m) for m in movements]}


async def viewer_ctype(shop_id: str, user: Optional[dict], cache: dict) -> str:
    if not user:
        return "SIMPLE"
    if shop_id in cache:
        return cache[shop_id]
    ct = await get_customer_type(shop_id, user["id"])
    if ct == "SIMPLE" and user.get("is_partner"):
        ct = "PARTENAIRE"
    cache[shop_id] = ct
    return ct


def _daily_offer_live(offer: dict, now: Optional[datetime] = None) -> bool:
    if offer.get("status") != "ACTIVE":
        return False
    now = now or datetime.now(timezone.utc)
    try:
        starts_at = datetime.fromisoformat(offer["starts_at"])
        ends_at = datetime.fromisoformat(offer["ends_at"])
        return starts_at <= now < ends_at
    except (KeyError, TypeError, ValueError):
        return False


def _daily_offer_price(offer: dict, base_price: float) -> Optional[float]:
    try:
        if offer.get("fixed_price") is not None:
            price = round(float(offer["fixed_price"]), 2)
            return price if price < base_price else None
        discount = float(offer.get("discount_percent") or 0)
        if discount > 0:
            return round(base_price * (1 - discount / 100), 2)
    except (TypeError, ValueError):
        return None
    return None


def _pending_product_view(product: dict) -> dict:
    """Return the candidate replacement without ever changing the approved document."""
    candidate = dict(product)
    candidate.update(product.get("pending_update") or {})
    candidate.pop("pending_update", None)
    candidate.pop("pending_update_at", None)
    candidate.pop("pending_update_reason", None)
    return candidate


def _merchant_product_view(product: dict) -> dict:
    """A merchant edits the submitted candidate, while customers retain the approved version."""
    view = serialize(_pending_product_view(product))
    if product.get("pending_update"):
        view["moderation_status"] = "PENDING_UPDATE"
        view["approved_version_online"] = True
    return view


def _public_product(product: dict, ctype: str) -> dict:
    """Public payload: expose only the simple price and the viewer's own price."""
    p = serialize(product)
    # A submitted replacement is strictly for the merchant and moderators.
    # The approved document remains the only customer-visible version.
    for k in ("pending_update", "pending_update_at", "pending_update_reason"):
        p.pop(k, None)
    for k in ("price_partner", "price_pro", "price_enterprise", "purchase_price"):
        p.pop(k, None)
    offer = product.get("daily_offer") or {}
    p.pop("daily_offer", None)
    p.pop("daily_offer_last_proposed_at", None)
    p["display_price"] = price_for_type(product, ctype)
    p["viewer_type"] = ctype
    p["is_promo"] = promo_active(product)
    if p["is_promo"]:
        p["promo_price"] = (product.get("promo") or {}).get("promo_price")
    if _daily_offer_live(offer):
        base_price = price_for_type(product, ctype)
        offer_price = _daily_offer_price(offer, base_price)
        discount = round((base_price - offer_price) * 100 / base_price, 2) if offer_price is not None and base_price > 0 else 0
        p["daily_offer_active"] = True
        p["daily_offer"] = {
            "discount_percent": max(0, discount),
            "ends_at": offer["ends_at"],
            "price": offer_price,
        }
        if offer_price is not None and offer_price < base_price:
            p["is_promo"] = True
            p["promo_price"] = offer_price
    else:
        p["daily_offer_active"] = False
    return p


async def _optional_user(request: Request):
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        try:
            return await get_current_user(request)
        except Exception:
            return None
    return None


async def reseller_type_for(shop_id: str, user: Optional[dict], cache: dict) -> Optional[str]:
    if not user:
        return None
    bt = await viewer_ctype(shop_id, user, cache)
    return "PARTENAIRE" if bt == "SIMPLE" else bt


@api.get("/products")
async def list_products(request: Request, q: Optional[str] = None, category: Optional[str] = None,
                        shop_id: Optional[str] = None, promo: Optional[bool] = None,
                        min_price: Optional[float] = None, max_price: Optional[float] = None,
                        for_client: bool = False):
    query = {"status": "ACTIVE", "moderation_status": "APPROVED", "available": {"$ne": False}}
    if q:
        query["$or"] = [{"name": {"$regex": q, "$options": "i"}},
                        {"description": {"$regex": q, "$options": "i"}},
                        {"sku": {"$regex": q, "$options": "i"}}]
    if category:
        query["category"] = category
    if shop_id:
        query["shop_id"] = shop_id
    products = await db.products.find(query).to_list(300)
    off = list(await payapis.disabled_countries())
    susp = {s["id"] async for s in db.shops.find({"$or": [{"suspended": True}, {"country": {"$in": off}}]}, {"id": 1})}
    products = [p for p in products if p.get("shop_id") not in susp]
    user = await _optional_user(request)
    cache = {}
    shop_cache = {}
    result = []
    for p in products:
        if promo and not promo_active(p):
            continue
        if for_client:
            item = _public_product(p, "SIMPLE")
            rt = await reseller_type_for(p["shop_id"], user, cache)
            if rt:
                sid = p["shop_id"]
                if sid not in shop_cache:
                    shop_cache[sid] = await db.shops.find_one({"id": sid})
                mg = compute_margin(p, shop_cache[sid] or {}, rt, 1)
                item["reseller_type"] = rt
                item["reseller_margin"] = mg["margin"]
        else:
            ctype = await viewer_ctype(p["shop_id"], user, cache)
            item = _public_product(p, ctype)
        if min_price is not None and item["display_price"] < min_price:
            continue
        if max_price is not None and item["display_price"] > max_price:
            continue
        result.append(item)
    return {"products": result}


@api.get("/daily-offers")
async def list_daily_offers(request: Request, country: Optional[str] = None):
    if not country:
        return {"products": []}
    now = now_iso()
    products = await db.products.find({
        "status": "ACTIVE",
        "moderation_status": "APPROVED",
        "daily_offer.status": "ACTIVE",
        "daily_offer.country": country,
        "daily_offer.ends_at": {"$gt": now},
    }).sort("daily_offer.starts_at", -1).to_list(100)
    user = await _optional_user(request)
    ctype_cache = {}
    shops = {}
    result = []
    disabled = await payapis.disabled_countries()
    for product in products:
        if product.get("stock", 0) <= 0 or not _daily_offer_live(product.get("daily_offer") or {}):
            continue
        shop_id = product.get("shop_id")
        if shop_id not in shops:
            shops[shop_id] = await db.shops.find_one({"id": shop_id})
        shop = shops[shop_id]
        if not shop or shop.get("status") != "APPROVED" or shop.get("suspended") or shop.get("country") in disabled:
            continue
        viewer_type = await viewer_ctype(shop_id, user, ctype_cache)
        result.append(_public_product(product, viewer_type))
    return {"products": result}


@api.get("/daily-offers/mine")
async def my_daily_offers(user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _my_shop(user)
    if not shop:
        return {"products": []}
    rows = await db.products.find({
        "shop_id": shop["id"],
        "daily_offer.status": {"$in": ["PENDING", "ACTIVE"]},
    }).sort("daily_offer.submitted_at", -1).to_list(100)
    return {"products": [serialize(product) for product in rows]}


async def _activate_daily_offer(product: dict, discount_percent: float, fixed_price: Optional[float],
                                automatic: bool = False) -> bool:
    offer = product.get("daily_offer") or {}
    if offer.get("status") != "PENDING":
        return False
    now = datetime.now(timezone.utc)
    settings = await get_settings()
    duration = int(settings.get("daily_offer_duration_hours") or 24)
    active_offer = {
        **offer,
        "status": "ACTIVE",
        "discount_percent": round(discount_percent, 2),
        "fixed_price": fixed_price,
        "automatic": automatic,
        "starts_at": now.isoformat(),
        "ends_at": (now + timedelta(hours=duration)).isoformat(),
    }
    result = await db.products.update_one(
        {"id": product["id"], "daily_offer.id": offer.get("id"), "daily_offer.status": "PENDING"},
        {"$set": {"daily_offer": active_offer}},
    )
    return result.modified_count > 0


@api.post("/daily-offers/{product_id}/approve")
async def approve_daily_offer(product_id: str, req: DailyOfferDecisionReq,
                              user: dict = Depends(require_roles("MERCHANT"))):
    product = await db.products.find_one({"id": product_id})
    if not product:
        raise HTTPException(status_code=404, detail="Produit introuvable")
    shop = await _shop_or_404(product["shop_id"])
    if shop["owner_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    offer = product.get("daily_offer") or {}
    if offer.get("id") != req.offer_id or offer.get("status") != "PENDING":
        raise HTTPException(status_code=409, detail="Cette proposition n'est plus en attente")
    try:
        deadline = datetime.fromisoformat(offer["review_deadline"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=409, detail="Délai de réponse de l'offre invalide")
    if deadline <= datetime.now(timezone.utc):
        await _activate_daily_offer(product, 0, None, automatic=True)
        raise HTTPException(status_code=409, detail="Le délai de 24 h est dépassé; l'offre est affichée au prix normal.")
    if req.discount_percent is not None and req.fixed_price is not None:
        raise HTTPException(status_code=400, detail="Choisissez un pourcentage ou un nouveau prix, pas les deux.")
    percent = float(req.discount_percent or 0)
    if not math.isfinite(percent) or not 0 <= percent < 100:
        raise HTTPException(status_code=400, detail="La réduction doit être comprise entre 0 et 99,99 %.")
    base_prices = [
        float(product.get(key) or 0)
        for key in ("price_simple", "price_partner", "price_pro", "price_enterprise")
    ]
    minimum_price = min((price for price in base_prices if price > 0), default=0)
    if percent > 0 and round(minimum_price * (1 - percent / 100), 2) <= 0:
        raise HTTPException(status_code=400, detail="La réduction doit conserver un prix positif.")
    fixed_price = None
    if req.fixed_price is not None:
        fixed_price = round(float(req.fixed_price), 2)
        if not math.isfinite(fixed_price) or fixed_price <= 0 or fixed_price > minimum_price:
            raise HTTPException(status_code=400, detail="Le nouveau prix doit être positif et ne pas dépasser le prix normal.")
        percent = round((minimum_price - fixed_price) * 100 / minimum_price, 2) if minimum_price else 0
    activated = await _activate_daily_offer(product, percent, fixed_price)
    if not activated:
        raise HTTPException(status_code=409, detail="Cette proposition a déjà été traitée.")
    await audit_log(user, "APPROVE_DAILY_OFFER", "product", product_id, None,
                    {"discount_percent": percent, "fixed_price": fixed_price})
    return {"message": "Offre activée", "discount_percent": percent, "fixed_price": fixed_price}


async def run_daily_offers() -> dict:
    now = datetime.now(timezone.utc)
    now_text = now.isoformat()
    settings = await get_settings()
    duration = int(settings.get("daily_offer_duration_hours") or 24)
    stats = {"activated_at_normal_price": 0, "expired": 0, "proposed": 0, "countries": 0}

    pending = await db.products.find({
        "daily_offer.status": "PENDING",
        "daily_offer.review_deadline": {"$lte": now_text},
    }).to_list(5000)
    for product in pending:
        if await _activate_daily_offer(product, 0, None, automatic=True):
            stats["activated_at_normal_price"] += 1
            shop = await db.shops.find_one({"id": product.get("shop_id")})
            if shop:
                await notify(shop["owner_id"], "DAILY_OFFER_AUTO_FEATURED", "Offre mise en avant",
                             f"Votre produit « {product.get('name', '')} » est mis en avant au prix normal après 24 h sans réponse.",
                             "/merchant/daily-offers")

    expired_result = await db.products.update_many(
        {"daily_offer.status": "ACTIVE", "daily_offer.ends_at": {"$lte": now_text}},
        {"$set": {"daily_offer.status": "EXPIRED"}},
    )
    stats["expired"] = expired_result.modified_count

    today = now.date().isoformat()
    generation_id = f"daily-offers-generated:{today}"
    await db.cron_runs.update_one(
        {"_id": generation_id},
        {"$setOnInsert": {"at": now_text, "name": "daily-offers-generated"}},
        upsert=True,
    )
    lock_id = new_id()
    generation = await db.cron_runs.find_one_and_update(
        {
            "_id": generation_id,
            "completed_at": {"$exists": False},
            "$or": [{"lease_until": {"$exists": False}}, {"lease_until": {"$lte": now_text}}],
        },
        {"$set": {"lease_until": (now + timedelta(minutes=30)).isoformat(), "lock_id": lock_id}},
        return_document=ReturnDocument.AFTER,
    )
    if not generation:
        return stats

    disabled_countries = set(await payapis.disabled_countries())
    shops = await db.shops.find({"status": "APPROVED", "suspended": {"$ne": True}}).to_list(5000)
    shops_by_country = {}
    for shop in shops:
        country = shop.get("country")
        if country and country not in disabled_countries:
            shops_by_country.setdefault(country, []).append(shop)
    stats["countries"] = len(shops_by_country)

    for country, country_shops in shops_by_country.items():
        shop_by_id = {shop["id"]: shop for shop in country_shops}
        products = await db.products.find({
            "shop_id": {"$in": list(shop_by_id)},
            "status": "ACTIVE",
            "moderation_status": "APPROVED",
            "stock": {"$gt": 0},
        }).to_list(10000)
        existing_today = sum(
            1 for product in products
            for offer in [product.get("daily_offer") or {}]
            if offer.get("country") == country
            and (
                (offer.get("submitted_at") or "").startswith(today)
                or (offer.get("starts_at") or "").startswith(today)
            )
        )
        eligible = []
        for product in products:
            offer = product.get("daily_offer") or {}
            if offer.get("status") == "PENDING" and offer.get("review_deadline", "") > now_text:
                continue
            if offer.get("status") == "ACTIVE" and offer.get("ends_at", "") > now_text:
                continue
            if (product.get("promo") or {}).get("enabled"):
                continue
            eligible.append(product)
        eligible.sort(key=lambda product: (
            int(product.get("sold") or 0),
            product.get("daily_offer_last_proposed_at") is not None,
            product.get("daily_offer_last_proposed_at") or "",
            product.get("created_at") or "",
        ))
        first_per_shop = []
        deferred = []
        seen_shops = set()
        for product in eligible:
            if product["shop_id"] in seen_shops:
                deferred.append(product)
            else:
                seen_shops.add(product["shop_id"])
                first_per_shop.append(product)
        selected = (first_per_shop + deferred)[:max(0, 4 - existing_today)]
        for product in selected:
            shop = shop_by_id[product["shop_id"]]
            offer = {
                "id": new_id(),
                "status": "PENDING",
                "country": country,
                "shop_id": shop["id"],
                "submitted_at": now_text,
                "review_deadline": (now + timedelta(hours=24)).isoformat(),
                "discount_percent": 0,
                "fixed_price": None,
            }
            result = await db.products.update_one(
                {"id": product["id"], "daily_offer_last_proposed_at": product.get("daily_offer_last_proposed_at")},
                {"$set": {"daily_offer": offer, "daily_offer_last_proposed_at": now_text}},
            )
            if result.modified_count:
                await notify(shop["owner_id"], "DAILY_OFFER_PROPOSAL", "Proposition d'offre du jour",
                             f"Votre produit « {product.get('name', '')} » peut être mis en avant. Choisissez une réduction, un nouveau prix ou 0 %.",
                             "/merchant/daily-offers")
                stats["proposed"] += 1
    await db.cron_runs.update_one(
        {"_id": generation_id, "lock_id": lock_id},
        {"$set": {"completed_at": now_iso(), "stats": stats},
         "$unset": {"lease_until": ""}},
    )
    return stats


async def _safe_run_daily_offers():
    try:
        await run_daily_offers()
    except Exception:
        logger.exception("Daily offer cycle failed")


@api.post("/cron/daily-offers")
async def cron_daily_offers(request: Request, background_tasks: BackgroundTasks):
    secret = os.environ.get("WEBHOOK_CRON_SECRET", "")
    auth = request.headers.get("authorization", "")
    token = auth[7:] if auth.lower().startswith("bearer ") else ""
    if not secret or not token or not secrets.compare_digest(token, secret):
        raise HTTPException(status_code=401, detail="Unauthorized")
    background_tasks.add_task(_safe_run_daily_offers)
    return {"status": "accepted"}


@api.get("/products/supplier-imports")
async def list_supplier_imports(user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _my_shop(user)
    if not shop:
        return {"sessions": []}
    sessions = await db.supplier_import_sessions.find(
        {"owner_id": user["id"], "shop_id": shop["id"]}
    ).sort("created_at", -1).to_list(100)
    result = []
    for session in sessions:
        view = _supplier_import_session_view(session)
        view["pending_count"] = await db.supplier_import_items.count_documents(
            {"import_id": session["id"], "status": "PENDING"}
        )
        result.append(view)
    return {"sessions": result}


@api.get("/products/{product_id}")
async def get_product(product_id: str, request: Request, for_client: bool = False):
    product = await db.products.find_one({"id": product_id})
    if not product or product.get("status") == "DELETED":
        raise HTTPException(status_code=404, detail="Article introuvable")
    if product.get("moderation_status", "APPROVED") != "APPROVED":
        raise HTTPException(status_code=404, detail="Article indisponible")
    shop_doc = await db.shops.find_one({"id": product["shop_id"]})
    if shop_doc and (shop_doc.get("suspended") or shop_doc.get("country") in await payapis.disabled_countries()):
        raise HTTPException(status_code=404, detail="Article indisponible")
    await db.products.update_one({"id": product_id}, {"$inc": {"views": 1}})
    user = await _optional_user(request)
    cache = {}
    if for_client:
        item = _public_product(product, "SIMPLE")
        rt = await reseller_type_for(product["shop_id"], user, cache)
        if rt:
            shop = await db.shops.find_one({"id": product["shop_id"]})
            mg = compute_margin(product, shop or {}, rt, 1)
            item["reseller_type"] = rt
            item["reseller_margin"] = mg["margin"]
        return {"product": item}
    ctype = await viewer_ctype(product["shop_id"], user, cache)
    return {"product": _public_product(product, ctype)}


# ---------------- Uploads & file serving (P1) ----------------
ALLOWED_IMG = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_UPLOAD = 6 * 1024 * 1024  # 6 MB


@api.post("/upload/image")
async def upload_image(file: UploadFile = File(...), user: dict = Depends(get_current_user)):
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="Image trop lourde (max 6 Mo)")
    ct = file.content_type or ""
    if ct not in ALLOWED_IMG:
        raise HTTPException(status_code=400, detail="Format non supporté (JPEG, PNG, WEBP, GIF)")
    ext = (file.filename.rsplit(".", 1)[-1] if "." in (file.filename or "") else "jpg").lower()
    path = f"{storage.APP_NAME}/uploads/{user['id']}/{new_id()}.{ext}"
    try:
        result = storage.put_object(path, data, ct)
    except Exception as e:
        logger.error(f"upload failed: {e}")
        raise HTTPException(status_code=502, detail="Échec de l'upload de l'image")
    await db.files.insert_one({
        "id": new_id(), "storage_path": result["path"], "original_filename": file.filename,
        "content_type": ct, "size": result.get("size", len(data)), "owner_id": user["id"],
        "is_deleted": False, "created_at": now_iso(),
    })
    return {"url": f"/api/files/{result['path']}", "path": result["path"], "size": result.get("size", len(data))}


@api.get("/files/{path:path}")
async def serve_file(path: str):
    record = await db.files.find_one({"storage_path": path, "is_deleted": False})
    if not record:
        raise HTTPException(status_code=404, detail="Fichier introuvable")
    try:
        content, ct = storage.get_object(path)
    except Exception:
        raise HTTPException(status_code=404, detail="Fichier introuvable")
    return Response(content=content, media_type=record.get("content_type") or ct,
                    headers={"Cache-Control": "public, max-age=86400"})


# ---------------- CSV/Excel product import (P1) ----------------
IMPORT_COLUMNS = ["name", "category", "short_description", "description", "image",
                  "stock", "alert_threshold", "price_simple", "price_partner",
                  "price_pro", "price_enterprise", "shipping_fee", "sku"]


@api.get("/products/import/template")
async def import_template(user: dict = Depends(require_roles("MERCHANT"))):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(IMPORT_COLUMNS)
    w.writerow(["T-shirt coton", "Mode", "T-shirt 100% coton", "Description complète...",
                "https://exemple.com/image.jpg", 50, 5, 5000, 4500, 4000, 3500, 500, ""])
    data = ("\ufeff" + buf.getvalue()).encode("utf-8")
    return StreamingResponse(io.BytesIO(data), media_type="text/csv",
                             headers={"Content-Disposition": 'attachment; filename="modele-import-produits.csv"'})


@api.post("/products/import")
async def import_products(file: UploadFile = File(...), user: dict = Depends(require_roles("MERCHANT"))):
    settings = await get_settings()
    if not settings.get("csv_import_enabled", False):
        raise HTTPException(status_code=403, detail="L'import CSV est désactivé par l'administrateur.")
    shop = await _my_shop(user)
    if not shop or shop["status"] != "APPROVED":
        raise HTTPException(status_code=403, detail="Votre boutique doit être approuvée")
    raw = await file.read()
    rows = []
    fname = (file.filename or "").lower()
    try:
        if fname.endswith(".xlsx"):
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True)
            ws = wb.active
            it = ws.iter_rows(values_only=True)
            headers = [str(h).strip() if h is not None else "" for h in next(it)]
            for r in it:
                rows.append({headers[i]: r[i] for i in range(min(len(headers), len(r)))})
        else:
            text = raw.decode("utf-8-sig")
            rows = list(csv.DictReader(io.StringIO(text)))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Fichier illisible : {e}")

    quota = shop.get("product_quota") or settings.get("default_product_quota", 0) or 0
    existing = await db.products.count_documents({"shop_id": shop["id"], "status": {"$ne": "DELETED"}})
    created, errors = 0, []

    def num(v, default=0.0):
        try:
            return float(str(v).replace(",", ".").strip())
        except Exception:
            return default

    for idx, row in enumerate(rows, start=2):
        name = str(row.get("name") or "").strip()
        if not name:
            errors.append({"row": idx, "message": "Nom manquant"})
            continue
        if quota > 0 and existing + created >= quota:
            errors.append({"row": idx, "message": "Quota de produits atteint"})
            continue
        try:
            stock = int(num(row.get("stock"), 0))
            doc = {
                "id": new_id(), "shop_id": shop["id"], "shop_name": shop["name"],
                "currency": shop["currency"], "currency_symbol": shop.get("currency_symbol", ""),
                "name": name, "short_description": str(row.get("short_description") or ""),
                "description": str(row.get("description") or ""), "image": str(row.get("image") or ""),
                "gallery": [], "category": str(row.get("category") or "") if await categories.valid_pair(str(row.get("category") or ""), "") else "", "subcategory": "", "genre": "", "usage": "",
                "attributes": {}, "weight": 0, "dimensions": "", "sku": str(row.get("sku") or "") or gen_sku(),
                "stock": stock, "alert_threshold": int(num(row.get("alert_threshold"), 5)),
                "price_simple": num(row.get("price_simple")), "price_partner": num(row.get("price_partner")),
                "price_pro": num(row.get("price_pro")), "price_enterprise": num(row.get("price_enterprise")),
                "shipping_fee": num(row.get("shipping_fee")), "promo": {}, "variants": [],
                "status": "ACTIVE", "moderation_status": "PENDING", "moderation_reason": "",
                "views": 0, "sold": 0, "flagged": False,
                "initial_stock": stock, "created_at": now_iso(), "is_demo": False,
            }
            await db.products.insert_one(doc)
            created += 1
        except Exception as e:
            errors.append({"row": idx, "message": str(e)})
    await audit_log(user, "IMPORT_PRODUCTS", "shop", shop["id"], None, f"{created} produits importés")
    if created:
        await _notify_moderators("PRODUCT_MODERATION", "Produits importés à valider",
                                 f"{created} produit(s) importé(s) par {shop['name']} en attente de modération.", "/admin/products")
    return {"created": created, "errors": errors, "total": len(rows)}


@api.get("/features")
async def get_features(user: dict = Depends(get_current_user)):
    settings = await get_settings()
    return {"csv_import_enabled": bool(settings.get("csv_import_enabled", False))}


def _supplier_import_session_view(session: dict) -> dict:
    result = serialize(session)
    for key in ("owner_id", "source_root", "pending_urls", "seen_urls", "visited_pages", "continuing"):
        result.pop(key, None)
    result["can_continue"] = bool(session.get("pending_urls") or session.get("next_url"))
    return result


async def _supplier_import_item_views(import_id: str):
    rows = await db.supplier_import_items.find({"import_id": import_id}).sort("position", 1).to_list(10000)
    result = []
    for row in rows:
        item = serialize(row)
        item.pop("owner_id", None)
        result.append(item)
    return result


async def _owned_supplier_import(import_id: str, user: dict):
    session = await db.supplier_import_sessions.find_one({"id": import_id, "owner_id": user["id"]})
    if not session:
        raise HTTPException(status_code=404, detail="Import fournisseur introuvable.")
    shop = await db.shops.find_one({"id": session["shop_id"], "owner_id": user["id"]})
    if not shop:
        raise HTTPException(status_code=403, detail="Accès refusé à cette boutique.")
    return session, shop


_FILES_MARK = "/api/files/"


def _public_file_url(path: str) -> str:
    return f"{os.environ.get('PUBLIC_BACKEND_URL', '').rstrip('/')}{_FILES_MARK}{path}"


def _file_path_from_url(url) -> Optional[str]:
    if isinstance(url, str) and _FILES_MARK in url:
        return url.split(_FILES_MARK, 1)[1].split("?", 1)[0] or None
    return None


def _product_image_urls(doc: dict) -> list:
    urls = [doc.get("image") or ""] + list(doc.get("gallery") or []) + list(doc.get("description_images") or [])
    urls += [v.get("image") or "" for v in doc.get("variants") or [] if isinstance(v, dict)]
    pending = doc.get("pending_update")
    if isinstance(pending, dict):
        urls += _product_image_urls(pending)
    return [u for u in urls if u]


async def _purge_files(paths, owner_id: str, keep_used_by_other_products: str = None):
    """Mark stored files deleted and remove them from object storage. Only the owner's files are touched."""
    for path in {p for p in paths if p}:
        record = await db.files.find_one({"storage_path": path, "owner_id": owner_id, "is_deleted": False})
        if not record:
            continue
        if keep_used_by_other_products:
            pattern = {"$regex": re.escape(path) + "$"}
            if await db.products.count_documents({
                "id": {"$ne": keep_used_by_other_products}, "status": {"$ne": "DELETED"},
                "$or": [{"image": pattern}, {"gallery": pattern}, {"description_images": pattern}, {"variants.image": pattern}],
            }):
                continue
        await db.files.update_one({"id": record["id"]}, {"$set": {"is_deleted": True, "deleted_at": now_iso()}})
        await asyncio.to_thread(storage.delete_object, path)


async def _store_import_image(data: bytes, content_type: str, ext: str, owner_id: str, import_id: str,
                              item_id: str, filename: str = "") -> Optional[dict]:
    path = f"{storage.APP_NAME}/imports/{owner_id}/{import_id}/{new_id()}.{ext}"
    try:
        result = await asyncio.to_thread(storage.put_object, path, data, content_type)
    except Exception as exc:
        logger.error(f"import image storage failed: {exc}")
        return None
    await db.files.insert_one({
        "id": new_id(), "storage_path": result["path"], "original_filename": filename,
        "content_type": content_type, "size": result.get("size", len(data)), "owner_id": owner_id,
        "import_id": import_id, "item_id": item_id, "is_deleted": False, "created_at": now_iso(),
    })
    return {"path": result["path"], "url": _public_file_url(result["path"])}


async def _download_item_images(product: dict, session: dict, item_id: str) -> dict:
    """Download every supplier image into our storage so the merchant can pick which ones to keep."""
    sources = {}
    for kind, urls in (("product", [product.get("image")] + list(product.get("gallery") or [])),
                       ("description", product.get("description_images") or []),
                       ("variant", [v.get("image") for v in product.get("variants") or []])):
        for url in urls:
            if url and url not in sources:
                sources[url] = kind
    semaphore = asyncio.Semaphore(6)

    async def fetch(url):
        async with semaphore:
            downloaded = await asyncio.to_thread(download_image, url)
            if not downloaded:
                return url, None
            data, content_type, ext = downloaded
            return url, await _store_import_image(data, content_type, ext, session["owner_id"], session["id"], item_id, url[-120:])

    stored = dict(await asyncio.gather(*(fetch(url) for url in sources)))
    candidates, mapping = [], {}
    for url, kind in sources.items():
        info = stored.get(url)
        local = info["url"] if info else url
        mapping[url] = local
        if kind != "variant" or not any(c["url"] == local for c in candidates):
            candidates.append({"id": new_id(), "url": local, "path": info["path"] if info else None,
                               "kind": kind, "stored": bool(info)})
    product = dict(product)
    product["image"] = mapping.get(product.get("image"), "")
    product["gallery"] = [mapping[u] for u in product.get("gallery") or []]
    product["description_images"] = [mapping[u] for u in product.get("description_images") or []]
    product["variants"] = [{**v, "image": mapping.get(v.get("image"), "")} for v in product.get("variants") or []]
    product["candidates"] = candidates
    return product


def _image_ref_ok(value: str, allowed_local: set) -> bool:
    if _file_path_from_url(value):
        return value in allowed_local
    return _is_https_image_url(value)


def _is_https_image_url(value: str) -> bool:
    if not isinstance(value, str) or not value or len(value) > 2048:
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme.lower() == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password
    except ValueError:
        return False


def _clean_import_variants(variants) -> list:
    """Keep only merchant-editable variant fields; supplier prices stay informational."""
    result = []
    for v in (variants or [])[:50]:
        if not isinstance(v, dict) or not str(v.get("label") or "").strip():
            continue
        row = {"label": str(v["label"]).strip()[:100], "image": str(v.get("image") or ""),
               "sku": str(v.get("sku") or "")[:100],
               "type": str(v.get("type") or "").strip()[:100], "description": str(v.get("description") or "").strip()[:1000],
               "source_currency": str(v.get("source_currency") or "")[:8]}
        try:
            source_price = float(v["source_price"]) if v.get("source_price") is not None else None
            row["source_price"] = source_price if source_price is not None and math.isfinite(source_price) and source_price > 0 else None
            for key in ("price_simple", "price_partner", "price_pro", "price_enterprise", "stock"):
                number = float(v.get(key) or 0)
                if not math.isfinite(number) or number < 0:
                    raise ValueError
                row[key] = int(number) if key == "stock" else number
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Stock et prix des variantes doivent être positifs.")
        result.append(row)
    return result


async def _save_supplier_import_batch(session: dict, urls: list, remaining_urls: list, next_url: Optional[str]):
    semaphore = asyncio.Semaphore(4)

    async def read_product(url):
        async with semaphore:
            try:
                page = await asyncio.to_thread(fetch_supplier_page, url, session["source_root"])
                if not page["product"]:
                    return url, None, "Aucune fiche produit publique lisible à cette adresse."
                return url, page["product"], None
            except SupplierPageError as exc:
                return url, None, str(exc)
            except requests.RequestException:
                return url, None, "Le fournisseur n'a pas répondu à la demande."

    results = await asyncio.gather(*(read_product(url) for url in urls))
    position = int(session.get("processed_count") or 0)
    successful = 0
    errors = list(session.get("errors") or [])
    for index, (url, product, error) in enumerate(results, start=1):
        if error:
            errors.append({"url": url, "message": error[:300]})
            continue
        item_id = new_id()
        product = await _download_item_images(product, session, item_id)
        item = {
            "id": item_id,
            "import_id": session["id"],
            "shop_id": session["shop_id"],
            "owner_id": session["owner_id"],
            "position": position + index,
            "source_url": url,
            **product,
            "description_images": product.get("description_images") or [],
            "variants": [
                {**v, "price_simple": 0, "price_partner": 0, "price_pro": 0, "price_enterprise": 0, "stock": 0}
                for v in product.get("variants") or []
            ],
            "category": "",
            "subcategory": "",
            "stock": 0,
            "price_simple": 0,
            "price_partner": 0,
            "price_pro": 0,
            "price_enterprise": 0,
            "shipping_fee": 0,
            "status": "PENDING",
            "product_id": None,
            "created_at": now_iso(),
            "updated_at": now_iso(),
        }
        await db.supplier_import_items.insert_one(item)
        successful += 1

    total_processed = position + len(urls)
    status = "AWAITING_DECISION" if (remaining_urls or next_url) else "COMPLETED"
    await db.supplier_import_sessions.update_one(
        {"id": session["id"], "owner_id": session["owner_id"]},
        {"$set": {
            "pending_urls": remaining_urls,
            "next_url": next_url,
            "processed_count": total_processed,
            "imported_count": int(session.get("imported_count") or 0) + successful,
            "batch_number": int(session.get("batch_number") or 0) + 1,
            "errors": errors[-100:],
            "seen_urls": session.get("seen_urls") or [],
            "visited_pages": session.get("visited_pages") or [],
            "status": status,
            "updated_at": now_iso(),
        }},
    )
    refreshed = await db.supplier_import_sessions.find_one({"id": session["id"]})
    return {"session": _supplier_import_session_view(refreshed), "items": await _supplier_import_item_views(session["id"])}


@api.post("/products/supplier-imports")
async def start_supplier_import(req: SupplierImportReq, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _my_shop(user)
    if not shop or shop.get("status") != "APPROVED" or shop.get("suspended"):
        raise HTTPException(status_code=403, detail="Votre boutique doit être approuvée et active.")
    try:
        source_url, root = await asyncio.to_thread(validate_supplier_url, req.source_url)
        page = await asyncio.to_thread(fetch_supplier_page, source_url, root)
    except SupplierPageError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except requests.RequestException:
        raise HTTPException(status_code=502, detail="Le fournisseur n'a pas répondu à la demande.")

    if page["product"]:
        kind = "PRODUCT"
        discovered_urls = [source_url]
        pending_urls = discovered_urls
    else:
        kind = "STORE"
        discovered_urls = list(dict.fromkeys(page["product_links"]))[:10000]
        pending_urls = discovered_urls
        if not pending_urls and not page["next_url"]:
            raise HTTPException(
                status_code=422,
                detail="Aucune fiche produit publique n’a été détectée. La boutique peut nécessiter une API officielle ou un accès non disponible.",
            )

    session = {
        "id": new_id(),
        "owner_id": user["id"],
        "shop_id": shop["id"],
        "shop_name": shop["name"],
        "source_url": source_url,
        "source_root": root,
        "kind": kind,
        "pending_urls": pending_urls,
        "seen_urls": discovered_urls,
        "visited_pages": [source_url],
        "next_url": page["next_url"] if kind == "STORE" else None,
        "processed_count": 0,
        "imported_count": 0,
        "batch_number": 0,
        "errors": [],
        "status": "IMPORTING",
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }
    await db.supplier_import_sessions.insert_one(session)
    batch = pending_urls[:20]
    remainder = pending_urls[len(batch):]
    if not batch:
        await db.supplier_import_sessions.update_one(
            {"id": session["id"]},
            {"$set": {"status": "AWAITING_DECISION", "updated_at": now_iso()}},
        )
        refreshed = await db.supplier_import_sessions.find_one({"id": session["id"]})
        return {"session": _supplier_import_session_view(refreshed), "items": []}
    return await _save_supplier_import_batch(session, batch, remainder, session["next_url"])


@api.get("/products/supplier-imports/{import_id}")
async def get_supplier_import(import_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    session, _ = await _owned_supplier_import(import_id, user)
    return {"session": _supplier_import_session_view(session), "items": await _supplier_import_item_views(import_id)}


@api.post("/products/supplier-imports/{import_id}/continue")
async def continue_supplier_import(import_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    session, _ = await _owned_supplier_import(import_id, user)
    if session.get("status") == "COMPLETED" or not (session.get("pending_urls") or session.get("next_url")):
        raise HTTPException(status_code=409, detail="Cet import est terminé.")
    lock = await db.supplier_import_sessions.update_one(
        {"id": import_id, "owner_id": user["id"], "continuing": {"$ne": True}},
        {"$set": {"continuing": True}},
    )
    if not lock.modified_count:
        raise HTTPException(status_code=409, detail="Une séquence d’import est déjà en cours.")
    try:
        pending_urls = list(session.get("pending_urls") or [])
        seen_urls = set(session.get("seen_urls") or [])
        visited_pages = set(session.get("visited_pages") or [])
        next_url = session.get("next_url")
        if len(pending_urls) < 20 and next_url and next_url not in visited_pages:
            page = await asyncio.to_thread(fetch_supplier_page, next_url, session["source_root"])
            visited_pages.add(next_url)
            seen_urls.add(next_url)
            for url in page["product_links"]:
                if url not in seen_urls:
                    pending_urls.append(url)
                    seen_urls.add(url)
            next_url = page["next_url"]
            if next_url in visited_pages:
                next_url = None
        if not pending_urls:
            await db.supplier_import_sessions.update_one(
                {"id": import_id},
                {"$set": {"pending_urls": [], "next_url": next_url, "seen_urls": list(seen_urls),
                          "visited_pages": list(visited_pages), "status": "COMPLETED", "updated_at": now_iso()},
                 "$unset": {"continuing": ""}},
            )
            refreshed = await db.supplier_import_sessions.find_one({"id": import_id})
            return {"session": _supplier_import_session_view(refreshed), "items": await _supplier_import_item_views(import_id)}
        batch = pending_urls[:20]
        remaining_urls = pending_urls[len(batch):]
        session.update({"seen_urls": list(seen_urls), "visited_pages": list(visited_pages)})
        response = await _save_supplier_import_batch(session, batch, remaining_urls, next_url)
        return response
    except SupplierPageError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except requests.RequestException:
        raise HTTPException(status_code=502, detail="Le fournisseur n'a pas répondu à la demande.")
    finally:
        await db.supplier_import_sessions.update_one({"id": import_id}, {"$unset": {"continuing": ""}})


@api.post("/products/supplier-imports/{import_id}/pause")
async def pause_supplier_import(import_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    session, _ = await _owned_supplier_import(import_id, user)
    await db.supplier_import_sessions.update_one(
        {"id": session["id"], "owner_id": user["id"], "continuing": {"$ne": True}},
        {"$set": {"status": "PAUSED", "updated_at": now_iso()}},
    )
    refreshed = await db.supplier_import_sessions.find_one({"id": session["id"]})
    return {"session": _supplier_import_session_view(refreshed)}


@api.put("/products/supplier-imports/{import_id}/items/{item_id}")
async def update_supplier_import_item(import_id: str, item_id: str, req: SupplierImportItemReq,
                                      user: dict = Depends(require_roles("MERCHANT"))):
    session, _ = await _owned_supplier_import(import_id, user)
    item = await db.supplier_import_items.find_one({
        "id": item_id, "import_id": session["id"], "owner_id": user["id"], "status": "PENDING",
    })
    if not item:
        raise HTTPException(status_code=404, detail="Produit à valider introuvable.")
    update = req.model_dump(exclude_unset=True)
    for key, limit in (("name", 200), ("short_description", 500), ("description", 10000),
                       ("category", 100), ("subcategory", 100)):
        if key in update:
            update[key] = str(update[key] or "").strip()[:limit]
    images = []
    if "image" in update:
        images.append(update["image"] or "")
    if "gallery" in update:
        if len(update["gallery"] or []) > 20:
            raise HTTPException(status_code=400, detail="Maximum 20 images par produit.")
        images.extend(update["gallery"] or [])
    if "description_images" in update:
        if len(update["description_images"] or []) > 40:
            raise HTTPException(status_code=400, detail="Maximum 40 images de description par produit.")
        images.extend(update["description_images"] or [])
    if "variants" in update:
        update["variants"] = _clean_import_variants(update["variants"])
        images.extend(v["image"] for v in update["variants"])
    allowed_local = {c["url"] for c in item.get("candidates") or []}
    for image in images:
        if image and not _image_ref_ok(image, allowed_local):
            raise HTTPException(status_code=400, detail="Chaque image doit provenir de l'import ou utiliser une adresse HTTPS valide.")
    for key in ("stock", "price_simple", "price_partner", "price_pro", "price_enterprise", "shipping_fee"):
        if key in update:
            if update[key] is None or not math.isfinite(float(update[key])) or float(update[key]) < 0:
                raise HTTPException(status_code=400, detail="Stock, prix et frais de transport doivent être positifs.")
    update["updated_at"] = now_iso()
    await db.supplier_import_items.update_one({"id": item_id}, {"$set": update})
    refreshed = await db.supplier_import_items.find_one({"id": item_id})
    result = serialize(refreshed)
    result.pop("owner_id", None)
    return {"item": result}


@api.post("/products/supplier-imports/{import_id}/items/{item_id}/publish")
async def publish_supplier_import_item(import_id: str, item_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    session, shop = await _owned_supplier_import(import_id, user)
    item = await db.supplier_import_items.find_one({
        "id": item_id, "import_id": session["id"], "owner_id": user["id"], "status": "PENDING",
    })
    if not item:
        raise HTTPException(status_code=404, detail="Produit à valider introuvable.")
    prices = [float(item.get(key) or 0) for key in ("price_simple", "price_partner", "price_pro", "price_enterprise")]
    if not item.get("name", "").strip() or any(not math.isfinite(price) or price <= 0 for price in prices):
        raise HTTPException(status_code=400, detail="Complétez le nom et les quatre prix de vente avant de publier.")
    if not item.get("variants") and int(item.get("stock") or 0) <= 0:
        raise HTTPException(status_code=400, detail="Indiquez un stock supérieur à zéro avant de publier.")
    if not math.isfinite(float(item.get("shipping_fee") or 0)) or float(item.get("shipping_fee") or 0) < 0:
        raise HTTPException(status_code=400, detail="Les frais de transport doivent être positifs ou égaux à zéro.")
    allowed_local = {c["url"] for c in item.get("candidates") or []}
    if any(not _image_ref_ok(image, allowed_local) for image in _product_image_urls(item)):
        raise HTTPException(status_code=400, detail="Toutes les images doivent provenir de l'import ou utiliser une adresse HTTPS valide.")
    await categories.check_pair(item.get("category") or "", item.get("subcategory") or "")
    settings = await get_settings()
    quota = shop.get("product_quota") or settings.get("default_product_quota", 0) or 0
    existing = await db.products.count_documents({"shop_id": shop["id"], "status": {"$ne": "DELETED"}})
    if quota > 0 and existing >= quota:
        raise HTTPException(status_code=403, detail=f"Quota de produits atteint ({quota}).")
    storage_quota_mb = shop.get("storage_quota_mb") or settings.get("default_storage_quota_mb", 0) or 0
    if storage_quota_mb > 0:
        used = await _shop_storage_bytes(shop["id"])
        if used + _product_img_bytes(item.get("image", ""), item.get("gallery", []), item.get("description_images", [])) > storage_quota_mb * 1024 * 1024:
            raise HTTPException(status_code=403, detail=f"Quota de stockage atteint ({storage_quota_mb} Mo).")

    variants = _normalize_variants([
        {**v, "price_simple": v.get("price_simple") or prices[0], "price_partner": v.get("price_partner") or prices[1],
         "price_pro": v.get("price_pro") or prices[2], "price_enterprise": v.get("price_enterprise") or prices[3]}
        for v in item.get("variants") or []
    ])
    product_stock = sum(v["stock"] for v in variants) if variants else int(item["stock"])
    if product_stock <= 0:
        raise HTTPException(status_code=400, detail="Indiquez un stock supérieur à zéro avant de publier.")
    product_id = item.get("product_id") or new_id()
    claim = await db.supplier_import_items.find_one_and_update(
        {"id": item_id, "import_id": session["id"], "owner_id": user["id"], "status": "PENDING"},
        {"$set": {"status": "PUBLISHING", "product_id": product_id, "updated_at": now_iso()}},
    )
    if not claim:
        raise HTTPException(status_code=409, detail="Ce produit a déjà été traité.")
    try:
        product = {
            "id": product_id, "shop_id": shop["id"], "shop_name": shop["name"],
            "currency": shop["currency"], "currency_symbol": shop.get("currency_symbol", ""),
            "name": item["name"].strip(), "short_description": item.get("short_description", ""),
            "description": item.get("description", ""), "image": item.get("image", ""),
            "gallery": item.get("gallery") or [], "description_images": item.get("description_images") or [],
            "category": item.get("category") or "",
            "subcategory": item.get("subcategory") or "", "genre": "", "usage": "",
            "attributes": {"brand": item.get("brand", "")},
            "weight": 0, "dimensions": "", "sku": item.get("sku") or gen_sku(),
            "stock": int(product_stock), "alert_threshold": 5,
            "price_simple": prices[0], "price_partner": prices[1], "price_pro": prices[2],
            "price_enterprise": prices[3], "shipping_fee": float(item.get("shipping_fee") or 0),
            "promo": {}, "variants": variants, "status": "ACTIVE", "moderation_status": "PENDING",
            "moderation_reason": "", "views": 0, "sold": 0, "flagged": False,
            "initial_stock": int(product_stock), "created_at": now_iso(), "is_demo": False,
        }
        if not await db.products.find_one({"id": product_id}):
            await db.products.insert_one(product)
        movement = {
            "id": f"SUPPLIER-{product_id}", "product_id": product_id, "shop_id": shop["id"],
            "type": "ENTREE", "quantity": product["stock"], "reason": "Import fournisseur",
            "actor_id": user["id"], "created_at": now_iso(),
        }
        await db.inventory_movements.update_one(
            {"id": movement["id"]}, {"$setOnInsert": movement}, upsert=True,
        )
        await db.supplier_import_items.update_one(
            {"id": item_id, "status": "PUBLISHING"},
            {"$set": {"status": "IMPORTED", "product_id": product["id"], "updated_at": now_iso()}},
        )
    except Exception:
        await db.supplier_import_items.update_one(
            {"id": item_id, "status": "PUBLISHING"},
            {"$set": {"status": "PENDING", "updated_at": now_iso()}},
        )
        raise
    kept = {_file_path_from_url(url) for url in _product_image_urls(item)}
    await _purge_files([c.get("path") for c in item.get("candidates") or [] if c.get("path") not in kept], user["id"])
    await db.supplier_import_items.update_one({"id": item_id}, {"$set": {"candidates": []}})
    await audit_log(user, "IMPORT_SUPPLIER_PRODUCT", "product", product["id"], None, item["source_url"])
    await _notify_moderators("PRODUCT_MODERATION", "Produit importé à valider",
                             f"Le produit « {product['name']} » importé par {shop['name']} attend une validation.", "/admin/products")
    return {"message": "Produit envoyé en modération", "product": serialize(product)}


@api.post("/products/supplier-imports/{import_id}/items/{item_id}/dismiss")
async def dismiss_supplier_import_item(import_id: str, item_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    session, _ = await _owned_supplier_import(import_id, user)
    item = await db.supplier_import_items.find_one_and_update(
        {"id": item_id, "import_id": session["id"], "owner_id": user["id"], "status": "PENDING"},
        {"$set": {"status": "DISMISSED", "candidates": [], "image": "", "gallery": [], "description_images": [],
                  "updated_at": now_iso()}},
    )
    if not item:
        raise HTTPException(status_code=404, detail="Produit à ignorer introuvable.")
    await _purge_files([c.get("path") for c in item.get("candidates") or []], user["id"])
    return {"message": "Produit ignoré"}


@api.post("/products/supplier-imports/{import_id}/items/{item_id}/images")
async def add_supplier_import_item_images(import_id: str, item_id: str, kind: str = Query("product"),
                                          files: List[UploadFile] = File(...),
                                          user: dict = Depends(require_roles("MERCHANT"))):
    """Let the merchant add pictures from their computer to an imported product draft."""
    session, _ = await _owned_supplier_import(import_id, user)
    item = await db.supplier_import_items.find_one({
        "id": item_id, "import_id": session["id"], "owner_id": user["id"], "status": "PENDING",
    })
    if not item:
        raise HTTPException(status_code=404, detail="Produit à valider introuvable.")
    if kind not in ("product", "description"):
        raise HTTPException(status_code=400, detail="Type d'image invalide.")
    field = "description_images" if kind == "description" else "gallery"
    limit = 40 if kind == "description" else 20
    if len(item.get(field) or []) + len(files) > limit or len(files) > 20:
        raise HTTPException(status_code=400, detail=f"Maximum {limit} images pour cette section.")
    added = []
    for upload in files:
        data = await upload.read()
        if len(data) > MAX_UPLOAD:
            raise HTTPException(status_code=413, detail="Image trop lourde (max 6 Mo)")
        sniffed = _sniff_image(data)
        if not sniffed:
            raise HTTPException(status_code=400, detail="Format non supporté (JPEG, PNG, WEBP, GIF)")
        info = await _store_import_image(data, sniffed[0], sniffed[1], user["id"], session["id"], item_id, upload.filename or "")
        if not info:
            raise HTTPException(status_code=502, detail="Échec de l'upload de l'image")
        added.append({"id": new_id(), "url": info["url"], "path": info["path"], "kind": kind, "stored": True})
    update = {"$push": {"candidates": {"$each": added}, field: {"$each": [c["url"] for c in added]}},
              "$set": {"updated_at": now_iso()}}
    if kind == "product" and not item.get("image"):
        update["$push"][field] = {"$each": [c["url"] for c in added][1:]}
        update["$set"]["image"] = added[0]["url"] if added else ""
    await db.supplier_import_items.update_one({"id": item_id}, update)
    refreshed = await db.supplier_import_items.find_one({"id": item_id})
    result = serialize(refreshed)
    result.pop("owner_id", None)
    return {"item": result}


class ImageLinksReq(BaseModel):
    urls: List[str]
    kind: str = "product"


@api.post("/products/supplier-imports/{import_id}/items/{item_id}/image-links")
async def add_supplier_import_item_image_links(import_id: str, item_id: str, req: ImageLinksReq,
                                               user: dict = Depends(require_roles("MERCHANT"))):
    """Download images from direct links, or from Kikuu/AliExpress/Alibaba product pages, into our storage."""
    session, _ = await _owned_supplier_import(import_id, user)
    item = await db.supplier_import_items.find_one({
        "id": item_id, "import_id": session["id"], "owner_id": user["id"], "status": "PENDING",
    })
    if not item:
        raise HTTPException(status_code=404, detail="Produit à valider introuvable.")
    if req.kind not in ("product", "description"):
        raise HTTPException(status_code=400, detail="Type d'image invalide.")
    raw = " ".join(u for u in req.urls if isinstance(u, str))
    urls = list(dict.fromkeys(
        normalize_image_url(u) if re.search(r"\.(?:jpe?g|png|webp|gif)(?:[_?/]|$)", urlsplit(u).path, re.I) else u
        for u in re.findall(r"https?://[^\s\"'<>()\[\]]+", raw)
    ))
    if not urls:
        raise HTTPException(status_code=400, detail="Ajoutez au moins un lien.")
    if len(urls) > 30:
        raise HTTPException(status_code=400, detail="Maximum 30 liens à la fois.")
    field = "description_images" if req.kind == "description" else "gallery"
    limit = 40 if req.kind == "description" else 20
    known = {c.get("source") for c in item.get("candidates") or [] if c.get("source")}

    async def expand(url):
        if re.search(r"\.(?:jpe?g|png|webp|gif)(?:\?|$)", urlsplit(url).path + ("?" if urlsplit(url).query else ""), re.I):
            return [url], None
        try:
            _root_for_host(urlsplit(url).hostname or "")
        except SupplierPageError:
            return [url], None
        try:
            clean, root = await asyncio.to_thread(validate_supplier_url, url)
            page = await asyncio.to_thread(fetch_supplier_page, clean, root)
        except (SupplierPageError, requests.RequestException) as exc:
            return [], f"{url[:80]} : {exc}"
        prod = page.get("product")
        if not prod:
            return [], f"{url[:80]} : aucune image produit détectée"
        found = ([prod.get("image")] + list(prod.get("gallery") or []) if req.kind == "product"
                 else list(prod.get("description_images") or []))
        return [u for u in found if u], None

    expanded = await asyncio.gather(*(expand(u) for u in urls))
    errors = [e for _, e in expanded if e]
    sources = [u for lst, _ in expanded for u in lst if u not in known]
    sources = list(dict.fromkeys(sources))[: max(0, limit * 2)]
    semaphore = asyncio.Semaphore(6)

    async def fetch(url):
        async with semaphore:
            got = await asyncio.to_thread(download_image, url)
            if not got:
                return url, None
            data, content_type, ext = got
            return url, await _store_import_image(data, content_type, ext, user["id"], session["id"], item_id, url[-120:])

    results = await asyncio.gather(*(fetch(u) for u in sources))
    added = []
    for url, info in results:
        if info:
            added.append({"id": new_id(), "url": info["url"], "path": info["path"], "kind": req.kind,
                          "stored": True, "source": url})
        else:
            errors.append(f"{url[:80]} : image introuvable ou non valide")
    if not added:
        raise HTTPException(status_code=422, detail="Aucune image téléchargée. " + " ; ".join(errors[:3]))
    update = {"$push": {"candidates": {"$each": added}}, "$set": {"updated_at": now_iso()}}
    room = max(0, limit - len(item.get(field) or []))
    urls_added = [c["url"] for c in added]
    if req.kind == "product" and not item.get("image"):
        update["$set"]["image"] = urls_added[0]
        urls_added = urls_added[1:]
    if urls_added[:room]:
        update["$push"][field] = {"$each": urls_added[:room]}
    await db.supplier_import_items.update_one({"id": item_id}, update)
    refreshed = await db.supplier_import_items.find_one({"id": item_id})
    result = serialize(refreshed)
    result.pop("owner_id", None)
    return {"item": result, "added": len(added), "errors": errors[:10]}


# ---------------- Checkout / Orders ----------------
async def _restore_stock(oi):
    """Restore stock (product and variant) when a checkout line fails mid-way."""
    if oi.get("variant_id"):
        await db.products.update_one(
            {"id": oi["product_id"], "variants.id": oi["variant_id"]},
            {"$inc": {"variants.$.stock": oi["qty"], "variants.$.sold": -oi["qty"],
                      "stock": oi["qty"], "sold": -oi["qty"]}},
        )
    else:
        await db.products.update_one({"id": oi["product_id"]},
                                     {"$inc": {"stock": oi["qty"], "sold": -oi["qty"]}})


async def _logistics(shop: dict, entries: list, subtotal: float, user: dict, settings: dict) -> dict:
    """Transport (shop currency), customs (buyer currency) and FX for one shop's part of a cart."""
    bcur = fx.buyer_currency(user) or shop["currency"]
    r = await fx.rate(shop["currency"], bcur)
    dest = user.get("country") or ""
    intl = bool(dest and shop.get("country") and dest != shop["country"])
    dw = float(settings.get("intl_default_weight_kg") or 0)
    weight = sum((float(p.get("weight") or 0) or dw) * q for p, q, _ in entries)
    km = fx.distance_km(shop["country"], dest) if intl else 0.0
    if intl:
        ref = (float(settings.get("intl_shipping_base") or 0) + float(settings.get("intl_shipping_per_kg") or 0) * weight
               + float(settings.get("intl_shipping_per_km") or 0) * km)
        shipping = ref * await fx.rate(settings.get("intl_shipping_currency") or "USD", shop["currency"])
    else:
        shipping = sum(float(p.get("shipping_fee", 0)) * q for p, q, _ in entries)
    customs_rate = 0.0
    if intl and settings.get("customs_enabled", True):
        rule = await db.customs_rules.find_one({"country": dest, "enabled": True})
        customs_rate = float(rule["rate_percent"]) if rule else 0.0
    rates = await fx.get_rates()
    return {"buyer_currency": bcur, "fx_rate": round(r, 8), "fx_updated_at": rates.get("updated_at"),
            "international": intl, "destination_country": dest, "distance_km": km, "weight_kg": round(weight, 3),
            "shipping": round(shipping, 2), "customs_rate": customs_rate,
            "customs_fee": round(subtotal * r * customs_rate / 100, 2)}


@api.post("/orders/quote")
async def checkout_quote(req: CheckoutReq, user: dict = Depends(get_current_user)):
    _deny_partner(user)
    await payapis.ensure_country_enabled(user)
    off = await payapis.disabled_countries()
    settings = await get_settings()
    is_private = bool(req.private_client and (req.private_client.get("name") or "").strip())
    by_shop = {}
    for it in req.items:
        product = await db.products.find_one({"id": it.product_id, "status": "ACTIVE", "moderation_status": "APPROVED",
                                              "available": {"$ne": False}})
        if not product or it.qty < 1:
            raise HTTPException(status_code=400, detail="Article indisponible")
        by_shop.setdefault(product["shop_id"], []).append((product, it.qty, it.variant_id))
    quotes = []
    for shop_id, entries in by_shop.items():
        shop = await db.shops.find_one({"id": shop_id})
        if not shop or shop.get("country") in off:
            raise HTTPException(status_code=400, detail="Boutique indisponible")
        ctype = await get_customer_type(shop_id, user["id"])
        if ctype == "SIMPLE" and user.get("is_partner"):
            ctype = "PARTENAIRE"
        subtotal = 0.0
        for product, qty, variant_id in entries:
            eff = product
            variant = next((v for v in (product.get("variants") or []) if v.get("id") == variant_id), None)
            if variant:
                eff = {**product, **{pk: float(variant.get(pk, product.get(pk, 0)))
                                     for pk in ("price_simple", "price_partner", "price_pro", "price_enterprise")}}
            if is_private:
                subtotal += compute_margin(eff, shop, "PARTENAIRE" if ctype == "SIMPLE" else ctype, qty)["line_total"]
            else:
                subtotal += compute_line(eff, shop, ctype, qty)["line_total"]
        try:
            lg = await _logistics(shop, entries, subtotal, user, settings)
        except Exception:
            raise HTTPException(status_code=503, detail="Service de conversion des devises indisponible, réessayez")
        r = lg["fx_rate"]
        b_sub, b_ship = round(subtotal * r, 2), round(lg["shipping"] * r, 2)
        quotes.append({**lg, "shop_id": shop_id, "shop_name": shop["name"], "shop_country": shop.get("country", ""),
                       "shop_currency": shop["currency"], "subtotal_shop": round(subtotal, 2),
                       "subtotal": b_sub, "shipping_buyer": b_ship,
                       "total_without_customs": round(b_sub + b_ship, 2),
                       "total_with_customs": round(b_sub + b_ship + lg["customs_fee"], 2)})
    bcur = quotes[0]["buyer_currency"] if quotes else (fx.buyer_currency(user) or "")
    return {"buyer_currency": bcur, "shops": quotes,
            "subtotal": round(sum(q["subtotal"] for q in quotes), 2),
            "shipping": round(sum(q["shipping_buyer"] for q in quotes), 2),
            "customs": round(sum(q["customs_fee"] for q in quotes), 2),
            "total_without_customs": round(sum(q["total_without_customs"] for q in quotes), 2),
            "total_with_customs": round(sum(q["total_with_customs"] for q in quotes), 2)}


def _deny_partner(user: dict):
    if user.get("role") in logistics.PARTNER_ROLES:
        raise HTTPException(status_code=403, detail="Les comptes points relais et transporteurs n'ont pas accès à la marketplace")


@api.post("/orders")
async def checkout(req: CheckoutReq, user: dict = Depends(get_current_user)):
    _deny_partner(user)
    if not req.items:
        raise HTTPException(status_code=400, detail="Panier vide")
    default_addr = next((a for a in user.get(_addr_field(user), []) if a.get("is_default")), None)
    if not default_addr:
        raise HTTPException(status_code=400, detail="Ajoutez une adresse de livraison par défaut dans Mon compte avant de commander")
    if not (req.address or "").strip():
        req.address = f"{default_addr['address']}, {default_addr['city']}"

    shops_items = {}
    for it in req.items:
        product = await db.products.find_one({"id": it.product_id, "status": "ACTIVE", "moderation_status": "APPROVED",
                                              "available": {"$ne": False}})
        if not product:
            raise HTTPException(status_code=400, detail="Article indisponible")
        if it.qty < 1:
            raise HTTPException(status_code=400, detail="Quantité invalide")
        if (product.get("variants") or []) and not it.variant_id:
            raise HTTPException(status_code=400, detail=f"Veuillez choisir une variante pour {product['name']}")
        shops_items.setdefault(product["shop_id"], []).append((product, it.qty, it.variant_id))

    order_refs = []
    is_private = bool(req.private_client and (req.private_client.get("name") or "").strip())
    private_info = None
    if is_private:
        pc = req.private_client
        private_info = {"name": (pc.get("name") or "").strip(), "phone": pc.get("phone", ""),
                        "city": pc.get("city", ""), "address": pc.get("address", "")}

    wallet_budget = 0.0
    if req.use_wallet:
        bal = await wallet_balances(user["id"], fx.buyer_currency(user) or None)
        wallet_budget = bal["total_available"]
        if req.wallet_amount is not None:
            wallet_budget = min(wallet_budget, max(0.0, float(req.wallet_amount)))

    await payapis.ensure_country_enabled(user)
    off = await payapis.disabled_countries()
    pay_api = await payapis.resolve_api(user, "PAYMENT", req.payment_api_id)
    settings = await get_settings()
    customs_mode = req.customs_payment if req.customs_payment in ("NOW", "ON_DELIVERY") else "NOW"

    for shop_id, entries in shops_items.items():
        shop = await db.shops.find_one({"id": shop_id})
        if not shop or shop.get("suspended") or shop.get("status") != "APPROVED" or shop.get("country") in off:
            raise HTTPException(status_code=400, detail="Boutique indisponible")
        buyer_type = await get_customer_type(shop_id, user["id"])
        if buyer_type == "SIMPLE":
            u = await db.users.find_one({"_id": ObjectId(user["id"])})
            if u and u.get("is_partner"):
                buyer_type = "PARTENAIRE"

        reseller_type = None
        if is_private:
            reseller_type = "PARTENAIRE" if buyer_type == "SIMPLE" else buyer_type
            ctype = "SIMPLE"  # facture au prix client simple
        else:
            ctype = buyer_type

        order_items = []
        total = 0.0
        total_bonus = 0.0
        total_margin = 0.0
        commission_accum = 0.0
        recette_accum = {}
        margin_accum = {}
        for product, qty, variant_id in entries:
            variant_label = ""
            item_image = product.get("image", "")
            eff = product
            if variant_id:
                variant = next((v for v in (product.get("variants") or []) if v.get("id") == variant_id), None)
                if not variant:
                    for oi in order_items:
                        await _restore_stock(oi)
                    raise HTTPException(status_code=400, detail=f"Variante introuvable pour {product['name']}")
                eff = {**product}
                for pk in ("price_simple", "price_partner", "price_pro", "price_enterprise"):
                    eff[pk] = float(variant.get(pk, product.get(pk, 0)))
                variant_label = variant.get("label", "")
                item_image = variant.get("image") or product.get("image", "")
                updated = await db.products.find_one_and_update(
                    {"id": product["id"], "variants.id": variant_id, "variants.stock": {"$gte": qty}},
                    {"$inc": {"variants.$.stock": -qty, "variants.$.sold": qty, "stock": -qty, "sold": qty}},
                )
            else:
                updated = await db.products.find_one_and_update(
                    {"id": product["id"], "stock": {"$gte": qty}},
                    {"$inc": {"stock": -qty, "sold": qty}},
                )
            if not updated:
                for oi in order_items:
                    await _restore_stock(oi)
                raise HTTPException(status_code=400, detail=f"Stock insuffisant pour {product['name']}")

            comm_rate = resolve_commission_rate(shop, product.get("category", ""), settings)
            if is_private:
                mg = compute_margin(eff, shop, reseller_type, qty)
                total += mg["line_total"]
                total_margin += mg["margin"]
                commission_accum += comm_rate * mg["line_total"]
                if mg["margin"] > 0 and mg["margin_wallet"]:
                    margin_accum[mg["margin_wallet"]] = margin_accum.get(mg["margin_wallet"], 0) + mg["margin"]
                order_items.append({
                    "product_id": product["id"], "name": product["name"], "image": item_image,
                    "variant_id": variant_id, "variant_label": variant_label,
                    "qty": qty, "unit_price": mg["unit_charged"], "line_total": mg["line_total"],
                    "bonus": 0, "recette": 0, "margin": mg["margin"],
                })
            else:
                fin = compute_line(eff, shop, ctype, qty)
                if fin["is_promo"]:
                    await db.products.update_one({"id": product["id"]}, {"$inc": {"promo.promo_sold": qty}})
                total += fin["line_total"]
                total_bonus += fin["bonus"]
                commission_accum += comm_rate * fin["line_total"]
                if fin["recette"] > 0 and fin["recette_wallet"]:
                    recette_accum[fin["recette_wallet"]] = recette_accum.get(fin["recette_wallet"], 0) + fin["recette"]
                order_items.append({
                    "product_id": product["id"], "name": product["name"], "image": item_image,
                    "variant_id": variant_id, "variant_label": variant_label,
                    "qty": qty, "unit_price": fin["unit_charged"], "line_total": fin["line_total"],
                    "bonus": fin["bonus"], "recette": fin["recette"], "margin": 0,
                })

        commission = round(commission_accum, 2)
        effective_comm_rate = round(commission / total, 4) if total > 0 else 0.0
        try:
            lg = await _logistics(shop, entries, total, user, settings)
        except Exception:
            for oi in order_items:
                await _restore_stock(oi)
            raise HTTPException(status_code=503, detail="Service de conversion des devises indisponible, réessayez")
        shipping = lg["shipping"]
        grand_total = round(total + shipping, 2)
        r = lg["fx_rate"]
        bcur = lg["buyer_currency"]
        b_sub, b_ship, customs = round(total * r, 2), round(shipping * r, 2), lg["customs_fee"]
        customs_now = customs if (customs > 0 and customs_mode == "NOW") else 0.0
        payable = round(b_sub + b_ship + customs_now, 2)
        wallet_applied = 0.0
        if wallet_budget > 0:
            wallet_applied = round(min(wallet_budget, payable), 2)
            wallet_budget = round(wallet_budget - wallet_applied, 2)
        provider_amount = round(payable - wallet_applied, 2)
        provider = pay_api["provider"] or pay_api["name"] if pay_api else shop.get("payment_provider") or "MONITY_WORLD"
        payment = await process_payment(provider, provider_amount, bcur)
        order = {
            "id": new_id(), "ref": gen_order_ref(), "tracking_number": gen_tracking(),
            "customer_id": user["id"], "customer_name": user["name"], "customer_type": ctype,
            "reseller_type": reseller_type, "shop_id": shop_id, "shop_name": shop["name"],
            "items": order_items, "subtotal": round(total, 2), "shipping": round(shipping, 2),
            "total": grand_total, "currency": shop["currency"], "currency_symbol": shop.get("currency_symbol", ""),
            "status": "NOUVELLE", "payment_method": req.payment_method, "payment_provider": provider, "payment_api": pay_api,
            "payment_status": payment["status"], "wallet_paid": wallet_applied, "provider_paid": provider_amount,
            "buyer_currency": bcur, "fx_rate": r, "fx_updated_at": lg["fx_updated_at"],
            "buyer_subtotal": b_sub, "buyer_shipping": b_ship, "buyer_total": round(b_sub + b_ship + customs, 2),
            "international": lg["international"], "distance_km": lg["distance_km"], "weight_kg": lg["weight_kg"],
            "destination_country": lg["destination_country"], "customs_rate": lg["customs_rate"],
            "customs_fee": customs, "customs_payment": customs_mode if customs > 0 else None,
            "customs_status": ("PAID" if customs_mode == "NOW" else "DUE_ON_DELIVERY") if customs > 0 else None,
            "amount_paid_now": payable, "amount_due_on_delivery": round(customs - customs_now, 2),
            "address": req.address, "bonus_total": round(total_bonus, 2), "margin_total": round(total_margin, 2),
            "commission": commission, "commission_rate": effective_comm_rate,
            "is_private": is_private, "private_client": private_info,
            "delivered_confirmed": False, "received_by": None,
            "status_history": [{"status": "NOUVELLE", "at": now_iso(), "by": user["id"]}],
            "created_at": now_iso(),
        }
        await db.orders.insert_one(order)
        order_refs.append(order["ref"])

        if wallet_applied > 0:
            await add_wallet_tx(user["id"], "general", wallet_applied, bcur, "WITHDRAWAL",
                                "WITHDRAWN", f"Paiement commande {order['ref']} avec le solde", shop_id, order["id"],
                                idem_key=f"order-pay:{order['id']}")

        await db.shop_customers.update_one(
            {"shop_id": shop_id, "user_id": user["id"]},
            {"$setOnInsert": {"created_at": now_iso()},
             "$set": {"type": reseller_type if is_private else buyer_type},
             "$inc": {"orders_count": 1, "total_spent": grand_total}},
            upsert=True,
        )

        if is_private:
            # Promote a SIMPLE buyer to PARTENAIRE globally on first resale
            if buyer_type == "SIMPLE":
                await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"is_partner": True}})
            for wallet, amt in margin_accum.items():
                await add_wallet_tx(user["id"], wallet, round(amt * r, 2), bcur, "PENDING", "PENDING",
                                    f"Marge revendeur commande {order['ref']}", shop_id, order["id"],
                                    idem_key=f"order-margin:{order['id']}:{wallet}")
        else:
            if total_bonus > 0:
                await add_wallet_tx(user["id"], "bonus_promo", round(total_bonus * r, 2), bcur, "PENDING",
                                    "PENDING", f"Bonus promotionnel commande {order['ref']}", shop_id, order["id"],
                                    idem_key=f"order-bonus:{order['id']}")
            for wallet, amt in recette_accum.items():
                await add_wallet_tx(user["id"], wallet, round(amt * r, 2), bcur, "PENDING", "PENDING",
                                    f"Recette commande {order['ref']}", shop_id, order["id"],
                                    idem_key=f"order-revenue:{order['id']}:{wallet}")

        await send_message(shop["owner_id"], "merchant_new_order", {"ref": order["ref"], "total": _m(grand_total, shop["currency"]),
                           "customer": order.get("customer_name", "")},
                           f"/merchant/orders?order_id={order['id']}", "NEW_ORDER")
        if str(payment.get("status", "")).startswith("PAID"):
            await send_message(shop["owner_id"], "merchant_payment_received", {"ref": order["ref"], "amount": _m(grand_total, shop["currency"])},
                               f"/merchant/orders?order_id={order['id']}", "PAYMENT")
        await send_message(user["id"], "client_order_confirmed", {"ref": order["ref"], "total": _m(payable, bcur)},
                           f"/account/orders?order_id={order['id']}", "ORDER_UPDATE")
        if customs > 0 and customs_mode == "ON_DELIVERY":
            await send_message(user["id"], "client_customs_due", {"ref": order["ref"], "amount": _m(customs, bcur)},
                               f"/account/orders?order_id={order['id']}", "ORDER_UPDATE")
        for p, _q, _v in entries:
            fresh = await db.products.find_one({"id": p["id"]}, {"stock": 1, "name": 1})
            if fresh and int(fresh.get("stock", 0)) <= LOW_STOCK:
                await send_message(shop["owner_id"], "merchant_low_stock", {"product": fresh["name"], "stock": fresh.get("stock", 0)},
                                   "/merchant/products", "STOCK")

    return {"message": "Commande passée avec succès", "orders": order_refs}


@api.get("/orders/mine")
async def my_orders(user: dict = Depends(get_current_user)):
    orders = await db.orders.find({"customer_id": user["id"]}).sort("created_at", -1).to_list(200)
    return {"orders": [serialize(o) for o in orders]}


@api.get("/orders/{order_id}")
async def get_order(order_id: str, user: dict = Depends(get_current_user)):
    order = await db.orders.find_one({"id": order_id})
    if not order:
        raise HTTPException(status_code=404, detail="Commande introuvable")
    shop = await db.shops.find_one({"id": order["shop_id"]})
    if order["customer_id"] != user["id"] and (not shop or shop["owner_id"] != user["id"]) and user["role"] not in ("SUPER_ADMIN", "ADMIN"):
        raise HTTPException(status_code=403, detail="Accès refusé")
    return {"order": serialize(order)}


@api.get("/shops/{shop_id}/orders")
async def shop_orders(shop_id: str, status: Optional[str] = None, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _shop_or_404(shop_id)
    if shop["owner_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    query = {"shop_id": shop_id}
    if status:
        query["status"] = status
    orders = await db.orders.find(query).sort("created_at", -1).to_list(300)
    return {"orders": [serialize(o) for o in orders]}


ALLOWED_TRANSITIONS = {
    "NOUVELLE": ["APPROUVEE", "REJETEE", "ANNULEE", "EN_ATTENTE"],
    "EN_ATTENTE": ["APPROUVEE", "REJETEE", "ANNULEE"],
    "APPROUVEE": ["EN_PREPARATION", "ANNULEE"],
    "EN_PREPARATION": ["PRETE", "ANNULEE"],
    "PRETE": ["EXPEDIEE", "ANNULEE"],
    "EXPEDIEE": ["LIVREE"],
    "LIVREE": ["REMBOURSEE", "PARTIELLEMENT_REMBOURSEE"],
    "REJETEE": [],
    "ANNULEE": [],
}


@api.put("/orders/{order_id}/status")
async def update_order_status(order_id: str, req: OrderStatusReq, user: dict = Depends(require_roles("MERCHANT"))):
    order = await db.orders.find_one({"id": order_id})
    if not order:
        raise HTTPException(status_code=404, detail="Commande introuvable")
    shop = await db.shops.find_one({"id": order["shop_id"]})
    if not shop or shop["owner_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    new_status = req.status
    if new_status not in ORDER_STATUSES:
        raise HTTPException(status_code=400, detail="Statut invalide")
    if new_status not in ALLOWED_TRANSITIONS.get(order["status"], []):
        raise HTTPException(status_code=400, detail=f"Transition non autorisée: {order['status']} -> {new_status}")

    if new_status in ("ANNULEE", "REJETEE"):
        res = await _cancel_order(order, user, new_status)
        return {"message": res["message"], "status": new_status, "refund": res["refund"]}

    await db.orders.update_one({"id": order_id}, {
        "$set": {"status": new_status},
        "$push": {"status_history": {"status": new_status, "at": now_iso(), "by": user["id"]}},
    })
    await audit_log(user, "ORDER_STATUS", "order", order_id, order["status"], new_status)

    if new_status == "EXPEDIEE" and not order.get("shipped_at"):
        shipped = datetime.now(timezone.utc)
        delay = 5
        if order.get("carrier_id"):
            c = await db.carriers.find_one({"id": order["carrier_id"]})
            if c:
                delay = int(c.get("delay_days", 5) or 5)
        expected = (shipped + timedelta(days=delay)).isoformat()
        await db.orders.update_one({"id": order_id}, {"$set": {"shipped_at": shipped.isoformat(), "expected_delivery": expected}})

    if new_status == "LIVREE":
        await _apply_delivered(order, shop)

    key = STATUS_TEMPLATES.get(new_status)
    if key:
        await send_message(order["customer_id"], key, {"ref": order["ref"], "carrier": order.get("carrier_name") or "—",
                           "tracking": order.get("tracking_number") or order["ref"]},
                           f"/account/orders?order_id={order['id']}", "ORDER_UPDATE")
    else:
        await notify(order["customer_id"], "ORDER_UPDATE", "Mise à jour commande",
                     f"Commande {order['ref']} : {new_status}.",
                     f"/account/orders?order_id={order['id']}")
    if order.get("carrier_id") and new_status in ("PRETE", "LIVREE"):
        await send_to_users({"role": "CARRIER_AGENT", "carrier_id": order["carrier_id"], "status": "ACTIVE"},
                            "carrier_parcel_ready" if new_status == "PRETE" else "carrier_parcel_delivered",
                            {"ref": order["ref"], "shop": order.get("shop_name", ""), "address": (shop or {}).get("address", "")},
                            f"/partner/parcels?order_id={order['id']}", "PARCEL")
    return {"message": "Statut mis à jour", "status": new_status}


STATUS_TEMPLATES = {"APPROUVEE": "client_order_approved", "EN_PREPARATION": "client_order_preparing",
                    "PRETE": "client_order_ready", "EXPEDIEE": "client_order_shipped", "LIVREE": "client_order_delivered"}
LOW_STOCK = 5


async def _apply_delivered(order: dict, shop: dict):
    order_id = order["id"]
    if order.get("customs_status") == "DUE_ON_DELIVERY":
        await db.orders.update_one({"id": order_id}, {"$set": {"customs_status": "PAID_ON_DELIVERY",
                                                               "customs_paid_at": now_iso()}})
    # Client earnings become validatable by an admin (they do NOT auto-become available).
    pending = await db.wallet_transactions.find({"order_id": order_id, "status": "PENDING"}).to_list(100)
    for tx in pending:
        await db.wallet_transactions.update_one(
            {"id": tx["id"]},
            {"$set": {"status": "AWAITING_VALIDATION", "kind": "AWAITING_VALIDATION", "delivered_at": now_iso()}})
    await _credit_seller_payout(order, shop)


CANCELLABLE = ["NOUVELLE", "EN_ATTENTE", "APPROUVEE", "EN_PREPARATION", "PRETE"]


async def _cancel_order(order: dict, actor: dict, new_status: str = "ANNULEE") -> dict:
    """Cancel before shipment: restore stock, drop pending earnings, refund what was paid to the general wallet."""
    claimed = await db.orders.find_one_and_update(
        {"id": order["id"], "status": {"$in": CANCELLABLE}, "route_events.0": {"$exists": False}},
        {"$set": {"status": new_status, "cancelled_at": now_iso(), "cancelled_by": actor["id"],
                  "cancelled_by_role": actor.get("role")},
         "$push": {"status_history": {"status": new_status, "at": now_iso(), "by": actor["id"]}}})
    if not claimed:
        raise HTTPException(status_code=400, detail="Commande déjà expédiée ou non annulable")
    for it in claimed["items"]:
        await _restore_stock(it)
    await db.wallet_transactions.delete_many(
        {"order_id": claimed["id"], "status": {"$in": ["PENDING", "AWAITING_VALIDATION"]}})
    if "amount_paid_now" in claimed:
        refund = float(claimed.get("amount_paid_now") or 0)
    else:
        refund = float(claimed.get("wallet_paid", 0) or 0) + float(claimed.get("provider_paid", 0) or 0)
    cur = claimed.get("buyer_currency") or claimed.get("currency")
    refund = round(refund, 2)
    upd = {"refund_amount": refund, "refund_currency": cur, "refunded_at": now_iso() if refund > 0 else None}
    if claimed.get("customs_status") == "PAID":
        upd["customs_status"] = "REFUNDED"
    elif claimed.get("customs_status") == "DUE_ON_DELIVERY":
        upd["customs_status"] = "CANCELLED"
    await db.orders.update_one({"id": claimed["id"]}, {"$set": upd})
    if refund > 0:
        await add_wallet_tx(claimed["customer_id"], "general", refund, cur, "REFUND", "AVAILABLE",
                            f"Remboursement commande {claimed['ref']} (annulation)", claimed["shop_id"], claimed["id"],
                            actor["id"], idem_key=f"order-refund:{claimed['id']}")
    await audit_log(actor, "ORDER_CANCEL", "order", claimed["id"], claimed["status"], f"{new_status} refund {refund} {cur}")
    label = "annulée" if new_status == "ANNULEE" else "rejetée"
    amount_txt = _m(refund, cur)
    await send_message(claimed["customer_id"], "client_order_cancelled", {"ref": claimed["ref"], "refund": amount_txt},
                       f"/account/orders?order_id={claimed['id']}", "ORDER_UPDATE")
    shop = await db.shops.find_one({"id": claimed["shop_id"]})
    if shop and shop.get("owner_id") != actor["id"]:
        await send_message(shop["owner_id"], "merchant_order_cancelled", {"ref": claimed["ref"]},
                           f"/merchant/orders?order_id={claimed['id']}", "ORDER_UPDATE")
    who = "votre solde" if actor["id"] == claimed["customer_id"] else "le solde du client"
    return {"message": f"Commande {label}" + (f", {amount_txt} remboursés sur {who}" if refund > 0 else ""),
            "refund": refund, "currency": cur}


@api.post("/orders/{order_id}/cancel")
async def cancel_order(order_id: str, user: dict = Depends(get_current_user)):
    order = await _order_or_404(order_id)
    shop = await db.shops.find_one({"id": order["shop_id"]})
    allowed = (user["id"] == order.get("customer_id") or (shop and shop.get("owner_id") == user["id"])
               or (rbac.is_staff(user) and (user.get("role") == "SUPER_ADMIN" or "orders" in effective_permissions(user))))
    if not allowed:
        raise HTTPException(status_code=403, detail="Accès refusé")
    return await _cancel_order(order, user)


# ---------------- Module 4: Finance (payouts, invoices, accounting export) ----------------
async def _credit_seller_payout(order: dict, shop: dict):
    # Atomically claim the payout so it can never be credited twice.
    claimed = await db.orders.find_one_and_update(
        {"id": order["id"], "payout_done": {"$ne": True}},
        {"$set": {"payout_done": True}},
    )
    if not claimed:
        return
    gross = float(order.get("subtotal", 0) or 0)
    commission = float(order.get("commission", 0) or 0)
    net = round(gross - commission, 2)
    owner = shop["owner_id"]
    await add_wallet_tx(owner, "seller_payout", net, order["currency"], "CREDIT", "AVAILABLE",
                        f"Reversement commande {order['ref']} (net après commission)", order["shop_id"], order["id"],
                        idem_key=f"order-payout:{order['id']}")
    await db.payouts.insert_one({
        "id": new_id(), "order_id": order["id"], "order_ref": order["ref"], "shop_id": order["shop_id"],
        "shop_name": order.get("shop_name", ""), "merchant_id": owner, "gross": round(gross, 2),
        "commission": round(commission, 2), "net": net, "currency": order["currency"],
        "status": "AVAILABLE", "created_at": now_iso(),
    })
    await send_message(owner, "merchant_payout_credited", {"ref": order["ref"], "amount": _m(net, order["currency"])},
                       "/merchant", "PAYOUT")


async def _order_or_404(order_id: str) -> dict:
    order = await db.orders.find_one({"id": order_id})
    if not order:
        raise HTTPException(status_code=404, detail="Commande introuvable")
    return order


@api.get("/orders/{order_id}/invoice")
async def order_invoice_pdf(order_id: str, user: dict = Depends(get_current_user)):
    order = await _order_or_404(order_id)
    shop = await db.shops.find_one({"id": order["shop_id"]})
    allowed = (user["id"] == order.get("customer_id") or (shop and shop.get("owner_id") == user["id"])
               or rbac.is_staff(user))
    if not allowed:
        raise HTTPException(status_code=403, detail="Accès refusé")
    pdf = finance.build_invoice_pdf(order, shop or {})
    return StreamingResponse(io.BytesIO(pdf), media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="Facture-{order["ref"]}.pdf"'})


@api.get("/merchant/payouts")
async def merchant_payouts(user: dict = Depends(require_roles("MERCHANT"))):
    rows = await db.payouts.find({"merchant_id": user["id"]}).sort("created_at", -1).to_list(500)
    total_net = sum(float(r.get("net", 0)) for r in rows)
    total_comm = sum(float(r.get("commission", 0)) for r in rows)
    bal = await wallet_balances(user["id"])
    return {"payouts": [serialize(r) for r in rows], "total_net": round(total_net, 2),
            "total_commission": round(total_comm, 2),
            "available": bal["wallets"].get("seller_payout", {}).get("available", 0.0)}


@api.get("/admin/payouts")
async def admin_payouts(shop_id: Optional[str] = None, user: dict = Depends(require_module("finance"))):
    query = {"shop_id": shop_id} if shop_id else {}
    rows = await db.payouts.find(query).sort("created_at", -1).to_list(1000)
    total_gross = sum(float(r.get("gross", 0)) for r in rows)
    total_commission = sum(float(r.get("commission", 0)) for r in rows)
    total_net = sum(float(r.get("net", 0)) for r in rows)
    return {"payouts": [serialize(r) for r in rows],
            "summary": {"gross": round(total_gross, 2), "commission": round(total_commission, 2),
                        "net": round(total_net, 2), "count": len(rows)}}


@api.get("/admin/export/accounting")
async def export_accounting(format: str = "csv", status: Optional[str] = None,
                            user: dict = Depends(require_module("finance"))):
    query = {} if not status else {"status": status}
    orders = await db.orders.find(query).sort("created_at", -1).to_list(5000)
    rows = finance.accounting_rows(orders)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    if format == "xlsx":
        data = finance.build_xlsx(rows)
        return StreamingResponse(io.BytesIO(data),
                                 media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                 headers={"Content-Disposition": f'attachment; filename="comptabilite-{stamp}.xlsx"'})
    data = finance.build_csv(rows)
    return StreamingResponse(io.BytesIO(data), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="comptabilite-{stamp}.csv"'})


# ---------------- Reporting (Module 8) ----------------
def _reporting_range(date_from: Optional[str], date_to: Optional[str]):
    """Return (date_from, date_to) as YYYY-MM-DD strings, defaulting to the current month."""
    today = datetime.now(timezone.utc).date()
    if not date_to:
        date_to = today.isoformat()
    if not date_from:
        date_from = today.replace(day=1).isoformat()
    return date_from[:10], date_to[:10]


def _compute_reporting(orders, date_from: str, date_to: str):
    def in_range(o):
        d = (o.get("created_at") or "")[:10]
        return date_from <= d <= date_to

    scoped = [o for o in orders if in_range(o)]
    valid = [o for o in scoped if o["status"] not in ("ANNULEE", "REJETEE")]

    by_cur = {}
    for o in valid:
        cur = o.get("currency", "") or ""
        c = by_cur.setdefault(cur, {"currency": cur, "ca": 0.0, "commission": 0.0,
                                    "net": 0.0, "orders": 0, "items": 0})
        comm = float(o.get("commission", 0) or 0)
        c["ca"] += float(o.get("total", 0) or 0)
        c["commission"] += comm
        c["net"] += float(o.get("subtotal", 0) or 0) - comm
        c["orders"] += 1
        c["items"] += sum(int(i.get("qty", 0) or 0) for i in o.get("items", []))
    kpi_by_currency = []
    for c in by_cur.values():
        c["ca"] = round(c["ca"], 2)
        c["commission"] = round(c["commission"], 2)
        c["net"] = round(c["net"], 2)
        c["avg_basket"] = round(c["ca"] / c["orders"], 2) if c["orders"] else 0
        kpi_by_currency.append(c)
    kpi_by_currency.sort(key=lambda x: x["ca"], reverse=True)

    shops = {}
    for o in valid:
        sid = o.get("shop_id")
        s = shops.setdefault(sid, {"shop_id": sid, "shop_name": o.get("shop_name", "—"),
                                   "currency": o.get("currency", ""), "ca": 0.0,
                                   "commission": 0.0, "orders": 0})
        s["ca"] += float(o.get("total", 0) or 0)
        s["commission"] += float(o.get("commission", 0) or 0)
        s["orders"] += 1
    top_shops = sorted(shops.values(), key=lambda x: x["ca"], reverse=True)[:10]
    for s in top_shops:
        s["ca"] = round(s["ca"], 2)
        s["commission"] = round(s["commission"], 2)

    prods = {}
    for o in valid:
        cur = o.get("currency", "")
        for i in o.get("items", []):
            pid = i.get("product_id") or i.get("name")
            p = prods.setdefault(pid, {"product_id": pid, "name": i.get("name", "—"),
                                       "shop_name": o.get("shop_name", "—"), "currency": cur,
                                       "qty": 0, "revenue": 0.0})
            p["qty"] += int(i.get("qty", 0) or 0)
            p["revenue"] += float(i.get("line_total", 0) or 0)
    top_products = sorted(prods.values(), key=lambda x: x["revenue"], reverse=True)[:10]
    for p in top_products:
        p["revenue"] = round(p["revenue"], 2)

    status_breakdown = {}
    for o in scoped:
        status_breakdown[o["status"]] = status_breakdown.get(o["status"], 0) + 1

    # Time series: daily if span <= 62 days, else monthly
    d0 = datetime.fromisoformat(date_from).date()
    d1 = datetime.fromisoformat(date_to).date()
    series = []
    if d1 >= d0:
        span = (d1 - d0).days
        if span <= 62:
            cur = d0
            while cur <= d1:
                ds = cur.isoformat()
                day_orders = [o for o in valid if (o.get("created_at") or "")[:10] == ds]
                series.append({"label": ds[5:], "revenue": round(sum(float(o.get("total", 0) or 0) for o in day_orders), 2),
                               "orders": len(day_orders)})
                cur += timedelta(days=1)
        else:
            buckets = {}
            for o in valid:
                key = (o.get("created_at") or "")[:7]
                if date_from[:7] <= key <= date_to[:7]:
                    b = buckets.setdefault(key, {"label": key, "revenue": 0.0, "orders": 0})
                    b["revenue"] += float(o.get("total", 0) or 0)
                    b["orders"] += 1
            for b in sorted(buckets.values(), key=lambda x: x["label"]):
                b["revenue"] = round(b["revenue"], 2)
                series.append(b)

    return {
        "date_from": date_from, "date_to": date_to,
        "kpi_by_currency": kpi_by_currency,
        "orders_total": len(scoped), "valid_orders": len(valid),
        "top_shops": top_shops, "top_products": top_products,
        "status_breakdown": status_breakdown, "series": series,
    }


def _detect_anomalies(orders, date_from: str, date_to: str, settings: dict):
    def in_range(o):
        d = (o.get("created_at") or "")[:10]
        return date_from <= d <= date_to

    scoped = [o for o in orders if in_range(o)]
    anomalies = []
    sigma = float(settings.get("fraud_basket_sigma", 3.0) or 3.0)
    cancel_rate_th = float(settings.get("fraud_cancel_rate", 0.30) or 0.30)
    cust_cancel_th = int(settings.get("fraud_customer_cancels", 3) or 3)
    refund_count_th = int(settings.get("fraud_refund_count", 3) or 3)

    valid = [o for o in scoped if o["status"] not in ("ANNULEE", "REJETEE")]
    cancelled = [o for o in scoped if o["status"] in ("ANNULEE", "REJETEE")]
    refunded = [o for o in scoped if o["status"] in ("REMBOURSEE", "PARTIELLEMENT_REMBOURSEE")]

    # 1) Abnormal baskets per currency (total > mean + sigma*std, guarded)
    by_cur = {}
    for o in valid:
        by_cur.setdefault(o.get("currency", ""), []).append(o)
    for cur, os_ in by_cur.items():
        totals = [float(o.get("total", 0) or 0) for o in os_]
        n = len(totals)
        if n < 3:
            continue
        mean = sum(totals) / n
        std = math.sqrt(sum((t - mean) ** 2 for t in totals) / n)
        if std <= 0:
            continue
        threshold = mean + sigma * std
        for o in os_:
            t = float(o.get("total", 0) or 0)
            if t > threshold and t > 1.5 * mean:
                anomalies.append({
                    "type": "abnormal_basket", "severity": "medium",
                    "title": "Panier anormalement élevé",
                    "message": f"Commande {o.get('ref')} de {o.get('customer_name', '?')} — {round(t)} {cur} (moyenne {round(mean)} {cur}).",
                    "ref": o.get("ref"), "shop_name": o.get("shop_name"),
                    "currency": cur, "amount": round(t, 2),
                })

    # 2) Cancellation spikes (global + per shop)
    total_orders = len(scoped)
    if total_orders >= 5:
        rate = len(cancelled) / total_orders
        if rate >= cancel_rate_th:
            anomalies.append({
                "type": "cancel_spike", "severity": "high",
                "title": "Pic d'annulations global",
                "message": f"{len(cancelled)}/{total_orders} commandes annulées/rejetées ({round(rate * 100)}%) — seuil {round(cancel_rate_th * 100)}%.",
            })
    shop_stats = {}
    for o in scoped:
        s = shop_stats.setdefault(o.get("shop_id"), {"name": o.get("shop_name", "—"), "total": 0, "cancel": 0})
        s["total"] += 1
        if o["status"] in ("ANNULEE", "REJETEE"):
            s["cancel"] += 1
    for s in shop_stats.values():
        if s["total"] >= 5:
            rate = s["cancel"] / s["total"]
            if rate >= cancel_rate_th:
                anomalies.append({
                    "type": "cancel_spike_shop", "severity": "high",
                    "title": "Pic d'annulations — boutique",
                    "message": f"{s['name']} : {s['cancel']}/{s['total']} annulées ({round(rate * 100)}%).",
                    "shop_name": s["name"],
                })

    # 3) Suspicious customers (repeated cancellations/rejections)
    cust = {}
    for o in cancelled:
        c = cust.setdefault(o.get("customer_id"), {"name": o.get("customer_name", "?"), "count": 0})
        c["count"] += 1
    for c in cust.values():
        if c["count"] >= cust_cancel_th:
            anomalies.append({
                "type": "suspicious_customer", "severity": "medium",
                "title": "Client à surveiller",
                "message": f"{c['name']} a {c['count']} commandes annulées/rejetées sur la période (seuil {cust_cancel_th}).",
            })

    # 4) Refund spike
    if len(refunded) >= refund_count_th:
        anomalies.append({
            "type": "refund_spike", "severity": "high",
            "title": "Pic de remboursements",
            "message": f"{len(refunded)} commandes remboursées / partiellement remboursées sur la période (seuil {refund_count_th}).",
        })

    sev_order = {"high": 0, "medium": 1, "low": 2}
    anomalies.sort(key=lambda a: sev_order.get(a["severity"], 3))
    return anomalies


@api.get("/admin/reporting")
async def admin_reporting(date_from: Optional[str] = None, date_to: Optional[str] = None,
                          user: dict = Depends(require_module("reporting"))):
    date_from, date_to = _reporting_range(date_from, date_to)
    orders = await db.orders.find({}).to_list(10000)
    settings = await get_settings()
    rep = _compute_reporting(orders, date_from, date_to)
    rep["anomalies"] = _detect_anomalies(orders, date_from, date_to, settings)
    return rep


class ExpenseReq(BaseModel):
    label: str
    category: str = "Autre"
    amount: float
    currency: str
    kind: str = "REGULAR"        # REGULAR (recurring) | TEMPORARY (one-off)
    frequency: str = "MONTHLY"   # MONTHLY | YEARLY (regular only)
    scope: str = "GENERAL"       # GENERAL | COUNTRY
    country: Optional[str] = None
    start_date: str
    end_date: Optional[str] = None


def _expense_for_period(e: dict, d_from: str, d_to: str) -> float:
    """Expense amount attributable to [d_from, d_to] (YYYY-MM-DD), prorated per day for regular charges."""
    amt = float(e.get("amount", 0) or 0)
    start, end = e.get("start_date", "")[:10], (e.get("end_date") or "")[:10]
    if e.get("kind") == "TEMPORARY":
        return amt if d_from <= start <= d_to else 0.0
    lo, hi = max(d_from, start), min(d_to, end or d_to)
    if lo > hi:
        return 0.0
    cur, last, total = datetime.fromisoformat(lo).date(), datetime.fromisoformat(hi).date(), 0.0
    while cur <= last:
        dim = calendar.monthrange(cur.year, cur.month)[1]
        total += amt / dim if e.get("frequency", "MONTHLY") == "MONTHLY" else amt / (366 if calendar.isleap(cur.year) else 365)
        cur += timedelta(days=1)
    return total


def _check_expense_scope(user: dict, scope: str, country: Optional[str]):
    allowed = _staff_countries(user)
    if scope == "GENERAL":
        if allowed is not None:
            raise HTTPException(status_code=403, detail="Seul un responsable général peut gérer les charges générales")
    elif not country or (allowed is not None and country not in allowed):
        raise HTTPException(status_code=403, detail="Pays hors de votre périmètre")


@api.get("/admin/expenses")
async def list_expenses(user: dict = Depends(require_module("reporting"))):
    allowed = _staff_countries(user)
    q = {"scope": "COUNTRY", "country": {"$in": allowed}} if allowed is not None else {}
    return [serialize(e) async for e in db.expenses.find(q).sort("start_date", -1)]


@api.post("/admin/expenses")
async def create_expense(req: ExpenseReq, user: dict = Depends(require_module("finance"))):
    if req.kind not in ("REGULAR", "TEMPORARY") or req.scope not in ("GENERAL", "COUNTRY") or req.frequency not in ("MONTHLY", "YEARLY"):
        raise HTTPException(status_code=400, detail="Paramètres invalides")
    if req.amount <= 0 or not req.label.strip() or not req.currency.strip():
        raise HTTPException(status_code=400, detail="Libellé, montant et devise requis")
    try:
        datetime.fromisoformat(req.start_date[:10])
        if req.end_date:
            datetime.fromisoformat(req.end_date[:10])
    except ValueError:
        raise HTTPException(status_code=400, detail="Date invalide")
    _check_expense_scope(user, req.scope, req.country)
    doc = {**req.model_dump(), "id": new_id(), "label": req.label.strip(), "amount": round(req.amount, 2),
           "country": req.country if req.scope == "COUNTRY" else None, "created_by": user["id"], "created_at": now_iso()}
    await db.expenses.insert_one(doc)
    await audit_log(user, "EXPENSE_CREATE", "expense", doc["id"], None, doc["amount"])
    return serialize(doc)


@api.delete("/admin/expenses/{expense_id}")
async def delete_expense(expense_id: str, user: dict = Depends(require_module("finance"))):
    e = await db.expenses.find_one({"id": expense_id})
    if not e:
        raise HTTPException(status_code=404, detail="Charge introuvable")
    _check_expense_scope(user, e.get("scope", "GENERAL"), e.get("country"))
    await db.expenses.delete_one({"id": expense_id})
    await audit_log(user, "EXPENSE_DELETE", "expense", expense_id, e.get("amount"), None)
    return {"ok": True}



@api.get("/admin/statistics")
async def admin_statistics(country: Optional[str] = None, date_from: Optional[str] = None,
                           date_to: Optional[str] = None, user: dict = Depends(require_module("reporting"))):
    """Platform statistics; staff restricted to countries only ever see those countries."""
    allowed = _staff_countries(user)
    if country:
        if allowed is not None and country not in allowed:
            raise HTTPException(status_code=403, detail="Ce pays ne fait pas partie de votre périmètre")
        scope = [country]
    else:
        scope = allowed
    date_from, date_to = _reporting_range(date_from, date_to)

    shop_q = {"country": {"$in": scope}} if scope is not None else {}
    shops = await db.shops.find(shop_q).to_list(10000)
    shop_country = {sh["id"]: sh.get("country") or "—" for sh in shops}
    user_q = {"country": {"$in": scope}} if scope is not None else {}
    users = await db.users.find(user_q, {"role": 1, "profiles": 1, "country": 1, "created_at": 1}).to_list(50000)
    prods = await db.products.find({"shop_id": {"$in": list(shop_country)}, "status": {"$ne": "DELETED"}},
                                   {"shop_id": 1, "status": 1, "moderation_status": 1, "stock": 1}).to_list(50000)
    orders = await db.orders.find({"shop_id": {"$in": list(shop_country)}}).to_list(50000)

    def in_range(d):
        return bool(d) and date_from <= d[:10] <= date_to

    def has(u, r):
        return u.get("role") == r or r in (u.get("profiles") or [])

    clients = [u for u in users if has(u, "CLIENT")]
    merchants = [u for u in users if has(u, "MERCHANT")]
    period_orders = [o for o in orders if in_range(o.get("created_at"))]
    valid = [o for o in period_orders if o.get("status") not in ("ANNULEE", "REJETEE")]
    active_buyers = {o.get("customer_id") for o in period_orders}

    by_cur = {}
    for o in valid:
        c = by_cur.setdefault(o.get("currency", ""), {"currency": o.get("currency", ""), "ca": 0.0, "commission": 0.0, "orders": 0})
        c["ca"] += float(o.get("total", 0) or 0)
        c["commission"] += float(o.get("commission", 0) or 0)
        c["orders"] += 1
    for c in by_cur.values():
        c["ca"] = round(c["ca"], 2)
        c["commission"] = round(c["commission"], 2)
        c["net"] = round(c["ca"] - c["commission"], 2)

    status_counts = {}
    for o in period_orders:
        status_counts[o.get("status", "?")] = status_counts.get(o.get("status", "?"), 0) + 1

    countries = {}

    def row(c):
        return countries.setdefault(c or "—", {"country": c or "—", "clients": 0, "merchants": 0, "shops": 0,
                                                "products": 0, "orders": 0, "ca": {}})
    for u in clients:
        row(u.get("country"))["clients"] += 1
    for u in merchants:
        row(u.get("country"))["merchants"] += 1
    for sh in shops:
        row(sh.get("country"))["shops"] += 1
    for pr in prods:
        if pr.get("status") == "ACTIVE":
            row(shop_country.get(pr.get("shop_id")))["products"] += 1
    for o in valid:
        r = row(shop_country.get(o.get("shop_id")))
        r["orders"] += 1
        r["ca"][o.get("currency", "")] = round(r["ca"].get(o.get("currency", ""), 0) + float(o.get("total", 0) or 0), 2)

    monthly = {}
    for o in valid:
        m = (o.get("created_at") or "")[:7]
        e = monthly.setdefault(m, {"month": m, "orders": 0})
        e["orders"] += 1
    shop_name = {sh["id"]: sh.get("name", "—") for sh in shops}
    top = {}
    for o in valid:
        t = top.setdefault(o.get("shop_id"), {"shop": shop_name.get(o.get("shop_id"), "—"), "orders": 0, "ca": 0.0, "currency": o.get("currency", "")})
        t["orders"] += 1
        t["ca"] += float(o.get("total", 0) or 0)
    for t in top.values():
        t["ca"] = round(t["ca"], 2)

    wq = {"status": {"$in": ["DEMANDE", "EN_VERIFICATION"]}}
    owner_ids = [sh["owner_id"] for sh in shops] if scope is not None else None
    if owner_ids is not None:
        wq["user_id"] = {"$in": owner_ids}
    withdrawals_pending = await db.withdrawal_requests.count_documents(wq)
    rev_q = {"product_id": {"$in": [pr["id"] for pr in prods]}} if scope is not None and prods else ({"product_id": {"$in": []}} if scope is not None else {})
    avg = await db.product_reviews.find(rev_q, {"rating": 1}).to_list(50000)


    exp_q = {"scope": "COUNTRY", "country": {"$in": scope}} if scope is not None else {}
    expenses = await db.expenses.find(exp_q).to_list(5000)
    exp_by_cur, exp_by_cat = {}, {}
    for e in expenses:
        v = _expense_for_period(e, date_from, date_to)
        if v <= 0:
            continue
        exp_by_cur[e["currency"]] = exp_by_cur.get(e["currency"], 0) + v
        k = f"{e.get('category') or 'Autre'}|{e['currency']}"
        exp_by_cat[k] = exp_by_cat.get(k, 0) + v

    owner_ids_all = [u["id"] if "id" in u else str(u["_id"]) for u in users]
    tq = {"wallet": {"$in": EARNING_WALLETS}}
    if scope is not None:
        tq["user_id"] = {"$in": owner_ids_all}
    earn = {}
    async for t in db.wallet_transactions.find(tq):
        if t.get("status") not in ("AVAILABLE", "PENDING", "WITHDRAWN") or not in_range(t.get("created_at")):
            continue
        key = (t["wallet"], t.get("currency", ""))
        e2 = earn.setdefault(key, {"wallet": t["wallet"], "label": EARNING_LABELS.get(t["wallet"], t["wallet"]),
                                   "currency": t.get("currency", ""), "pending": 0.0, "available": 0.0, "withdrawn": 0.0})
        e2["pending" if t["status"] == "PENDING" else "withdrawn" if t["status"] == "WITHDRAWN" else "available"] += float(t.get("amount", 0) or 0)
    wd_paid = {}
    wq2 = {"status": "APPROUVE"}
    if scope is not None:
        wq2["user_id"] = {"$in": owner_ids_all}
    async for w in db.withdrawal_requests.find(wq2):
        if in_range(w.get("created_at")):
            wd_paid[w.get("currency", "")] = wd_paid.get(w.get("currency", ""), 0) + float(w.get("amount", 0) or 0)
    merchant_net = {c["currency"]: c["net"] for c in by_cur.values()}
    profit = []
    for cur in sorted(set(by_cur) | set(exp_by_cur)):
        comm = by_cur.get(cur, {}).get("commission", 0.0)
        ex = round(exp_by_cur.get(cur, 0.0), 2)
        profit.append({"currency": cur, "commission": comm, "expenses": ex, "net_profit": round(comm - ex, 2),
                       "merchant_payable": merchant_net.get(cur, 0.0), "withdrawals_paid": round(wd_paid.get(cur, 0.0), 2)})
    result_extra = {
        "profit": profit,
        "expenses_by_category": [{"category": k.split("|")[0], "currency": k.split("|")[1], "amount": round(v, 2)} for k, v in sorted(exp_by_cat.items())],
        "payouts": [{**v, "pending": round(v["pending"], 2), "available": round(v["available"], 2), "withdrawn": round(v["withdrawn"], 2)} for v in earn.values()],
    }
    return {
        **result_extra,
        "scope": scope, "allowed_countries": allowed, "date_from": date_from, "date_to": date_to,
        "customers": {"total": len(clients), "new": sum(1 for u in clients if in_range(u.get("created_at"))),
                      "active_buyers": len(active_buyers)},
        "merchants": {"total": len(merchants), "new": sum(1 for u in merchants if in_range(u.get("created_at")))},
        "shops": {"total": len(shops), "approved": sum(1 for x in shops if x.get("status") == "APPROVED"),
                  "pending": sum(1 for x in shops if x.get("status") in ("SUBMITTED", "UNDER_REVIEW")),
                  "suspended": sum(1 for x in shops if x.get("suspended"))},
        "products": {"total": len(prods), "active": sum(1 for p in prods if p.get("status") == "ACTIVE"),
                     "pending_moderation": sum(1 for p in prods if p.get("moderation_status") == "PENDING"),
                     "approved": sum(1 for p in prods if p.get("moderation_status") == "APPROVED"),
                     "rejected": sum(1 for p in prods if p.get("moderation_status") == "REJECTED"),
                     "out_of_stock": sum(1 for p in prods if p.get("status") == "ACTIVE" and (p.get("stock") or 0) <= 0)},
        "orders": {"total": len(period_orders), "valid": len(valid), "by_status": status_counts,
                   "cancelled": sum(1 for o in period_orders if o.get("status") in ("ANNULEE", "REJETEE"))},
        "finance": {"by_currency": sorted(by_cur.values(), key=lambda x: -x["ca"]), "withdrawals_pending": withdrawals_pending},
        "reviews": {"count": len(avg), "average": round(sum(r.get("rating", 0) for r in avg) / len(avg), 2) if avg else None},
        "by_country": sorted(countries.values(), key=lambda x: -x["orders"]),
        "monthly_orders": sorted(monthly.values(), key=lambda x: x["month"]),
        "top_shops": sorted(top.values(), key=lambda x: -x["ca"])[:10],
    }


@api.get("/admin/reporting/export")
async def admin_reporting_export(date_from: Optional[str] = None, date_to: Optional[str] = None,
                                 user: dict = Depends(require_module("reporting"))):
    date_from, date_to = _reporting_range(date_from, date_to)
    orders = await db.orders.find({}).to_list(10000)
    rep = _compute_reporting(orders, date_from, date_to)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow([f"Rapport de ventes AfriMarket — du {date_from} au {date_to}"])
    w.writerow([])
    w.writerow(["Chiffre d'affaires par devise"])
    w.writerow(["Devise", "CA", "Commission", "Net vendeurs", "Commandes", "Articles", "Panier moyen"])
    for c in rep["kpi_by_currency"]:
        w.writerow([c["currency"], c["ca"], c["commission"], c["net"], c["orders"], c["items"], c["avg_basket"]])
    w.writerow([])
    w.writerow(["Top boutiques / vendeurs"])
    w.writerow(["Boutique", "Devise", "CA", "Commission", "Commandes"])
    for s in rep["top_shops"]:
        w.writerow([s["shop_name"], s["currency"], s["ca"], s["commission"], s["orders"]])
    w.writerow([])
    w.writerow(["Top produits"])
    w.writerow(["Produit", "Boutique", "Devise", "Quantité vendue", "CA généré"])
    for p in rep["top_products"]:
        w.writerow([p["name"], p["shop_name"], p["currency"], p["qty"], p["revenue"]])
    w.writerow([])
    w.writerow(["Commandes par statut"])
    for st, n in rep["status_breakdown"].items():
        w.writerow([st, n])
    data = ("\ufeff" + buf.getvalue()).encode("utf-8")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return StreamingResponse(io.BytesIO(data), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="rapport-ventes-{stamp}.csv"'})


# ---------------- Customers (merchant) ----------------
@api.get("/shops/{shop_id}/customers")
async def shop_customers(shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _shop_or_404(shop_id)
    if shop["owner_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    recs = await db.shop_customers.find({"shop_id": shop_id}).to_list(500)
    result = []
    for r in recs:
        u = await db.users.find_one({"_id": ObjectId(r["user_id"])}) if oid(r["user_id"]) else None
        result.append({**serialize(r),
                       "name": u["name"] if u else "?", "email": u["email"] if u else "",
                       "phone": u.get("phone", "") if u else ""})
    return {"customers": result}


@api.put("/shops/{shop_id}/customers/{user_id}/type")
async def set_customer_type(shop_id: str, user_id: str, req: CustomerTypeReq, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _shop_or_404(shop_id)
    if shop["owner_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    if req.type not in CUSTOMER_TYPES:
        raise HTTPException(status_code=400, detail="Type invalide")
    rec = await db.shop_customers.find_one({"shop_id": shop_id, "user_id": user_id})
    await db.shop_customers.update_one({"shop_id": shop_id, "user_id": user_id},
                                       {"$set": {"type": req.type}}, upsert=True)
    await audit_log(user, "CUSTOMER_TYPE", "customer", user_id, rec.get("type") if rec else None, req.type)
    await notify(user_id, "CUSTOMER_TYPE", "Statut client mis à jour",
                 f"Votre statut chez {shop['name']} est désormais {req.type}.", "/account/profile")
    return {"message": "Type client mis à jour"}


# ---------------- Wallet & Withdrawals ----------------
@api.get("/wallet")
async def get_wallet(user: dict = Depends(get_current_user)):
    bal = await wallet_balances(user["id"], fx.buyer_currency(user) or None)
    txs = await db.wallet_transactions.find({"user_id": user["id"]}).sort("created_at", -1).to_list(200)
    return {**bal, "transactions": [serialize(t) for t in txs]}


@api.post("/withdrawals")
async def request_withdrawal(req: WithdrawReq, user: dict = Depends(get_current_user)):
    _deny_partner(user)
    await payapis.ensure_country_enabled(user)
    pay_api = await payapis.resolve_api(user, "WITHDRAWAL", req.payment_api_id)
    if req.amount <= 0:
        raise HTTPException(status_code=400, detail="Montant invalide")
    bal = await wallet_balances(user["id"], fx.buyer_currency(user) or None)
    if req.amount > bal["total_available"]:
        raise HTTPException(status_code=400, detail="Solde disponible insuffisant")
    dup = await db.withdrawal_requests.find_one({
        "user_id": user["id"], "amount": round(req.amount, 2),
        "status": {"$in": ["DEMANDE", "EN_VERIFICATION", "APPROUVE"]},
    })
    if dup:
        raise HTTPException(status_code=400, detail="Une demande identique est déjà en cours")
    doc = {
        "id": new_id(), "user_id": user["id"], "user_name": user["name"],
        "amount": round(req.amount, 2), "currency": user.get("currency", ""),
        "method": req.method, "destination": req.destination,
        "bank_name": req.bank_name or "", "account_name": req.account_name or "",
        "reference": "", "status": "DEMANDE", "debited": False, "created_at": now_iso(), "payment_api": pay_api,
    }
    await db.withdrawal_requests.insert_one(doc)
    await audit_log(user, "WITHDRAW_REQUEST", "withdrawal", doc["id"], None, doc["amount"])
    async for a in db.users.find({"role": {"$in": ["SUPER_ADMIN", "ADMIN"]}}):
        await notify(str(a["_id"]), "WITHDRAWAL", "Demande de retrait",
                     f"{user['name']} demande un retrait de {doc['amount']} {doc['currency']}.",
                     f"/admin/withdrawals?withdrawal_id={doc['id']}")
    return {"message": "Demande de retrait enregistrée", "withdrawal": serialize(doc)}


@api.get("/withdrawals/mine")
async def my_withdrawals(user: dict = Depends(get_current_user)):
    ws = await db.withdrawal_requests.find({"user_id": user["id"]}).sort("created_at", -1).to_list(200)
    return {"withdrawals": [serialize(w) for w in ws]}


# ---------------- Notifications ----------------
@api.get("/notifications")
async def get_notifications(user: dict = Depends(get_current_user)):
    notifs = await db.notifications.find({"user_id": user["id"], "read": {"$ne": True}}).sort("created_at", -1).to_list(100)
    unread = len(notifs)
    return {"notifications": [serialize(n) for n in notifs], "unread": unread}


@api.put("/notifications/{notif_id}/read")
async def read_notification(notif_id: str, user: dict = Depends(get_current_user)):
    await db.notifications.update_one({"id": notif_id, "user_id": user["id"]}, {"$set": {"read": True}})
    return {"message": "ok"}


@api.put("/notifications/read-all")
async def read_all_notifications(user: dict = Depends(get_current_user)):
    await db.notifications.update_many({"user_id": user["id"]}, {"$set": {"read": True}})
    return {"message": "ok"}


# ---------------- Merchant stats ----------------
@api.get("/shops/{shop_id}/stats")
async def shop_stats(shop_id: str, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _shop_or_404(shop_id)
    if shop["owner_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    orders = await db.orders.find({"shop_id": shop_id}).to_list(2000)
    today = datetime.now(timezone.utc).date().isoformat()
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    valid_orders = [o for o in orders if o["status"] not in ("ANNULEE", "REJETEE")]
    revenue_today = sum(o["total"] for o in valid_orders if o["created_at"][:10] == today)
    revenue_month = sum(o["total"] for o in valid_orders if o["created_at"][:7] == month)
    ca_total = sum(o["total"] for o in valid_orders)
    n_tx = len(valid_orders)
    avg_basket = round(ca_total / n_tx, 2) if n_tx else 0
    total_items = sum(sum(i["qty"] for i in o["items"]) for o in valid_orders)
    idv = round(total_items / n_tx, 2) if n_tx else 0
    pending = sum(1 for o in orders if o["status"] in ("NOUVELLE", "EN_ATTENTE"))
    in_progress = sum(1 for o in orders if o["status"] in ("APPROUVEE", "EN_PREPARATION", "PRETE", "EXPEDIEE"))

    products = await db.products.find({"shop_id": shop_id, "status": "ACTIVE"}).to_list(500)
    out_of_stock = [serialize(p) for p in products if p.get("stock", 0) == 0]
    low_stock = [serialize(p) for p in products if 0 < p.get("stock", 0) <= p.get("alert_threshold", 5)]
    top = sorted(products, key=lambda p: p.get("sold", 0), reverse=True)[:5]
    flop = sorted([p for p in products if p.get("sold", 0) == 0], key=lambda p: p.get("stock", 0), reverse=True)[:5]
    n_customers = await db.shop_customers.count_documents({"shop_id": shop_id})

    series = []
    for i in range(6, -1, -1):
        d = (datetime.now(timezone.utc).date() - timedelta(days=i)).isoformat()
        val = sum(o["total"] for o in valid_orders if o["created_at"][:10] == d)
        series.append({"date": d[5:], "revenue": round(val, 2)})

    return {
        "currency": shop["currency"], "currency_symbol": shop.get("currency_symbol", ""),
        "revenue_today": round(revenue_today, 2), "revenue_month": round(revenue_month, 2),
        "ca_total": round(ca_total, 2), "avg_basket": avg_basket, "idv": idv,
        "orders_pending": pending, "orders_in_progress": in_progress, "orders_total": len(orders),
        "out_of_stock": out_of_stock, "low_stock": low_stock,
        "top_sellers": [serialize(p) for p in top], "flop_sellers": [serialize(p) for p in flop],
        "n_customers": n_customers, "series": series,
    }


# ---------------- Admin ----------------
@api.get("/admin/overview")
async def admin_overview(user: dict = Depends(require_module("overview"))):
    total_users = await db.users.count_documents({})
    clients = await db.users.count_documents({"$or": [{"role": "CLIENT"}, {"profiles": "CLIENT"}]})
    merchants = await db.users.count_documents({"$or": [{"role": "MERCHANT"}, {"profiles": "MERCHANT"}]})
    shops_total = await db.shops.count_documents({})
    shops_pending = await db.shops.count_documents({"status": {"$in": ["SUBMITTED", "UNDER_REVIEW"]}})
    shops_approved = await db.shops.count_documents({"status": "APPROVED"})
    products = await db.products.count_documents({"status": "ACTIVE"})
    orders = await db.orders.find({}).to_list(5000)
    valid = [o for o in orders if o["status"] not in ("ANNULEE", "REJETEE")]
    ca = sum(o["total"] for o in valid)
    commission_total = sum(float(o.get("commission", 0) or 0) for o in valid)
    by_shop = {}
    for o in valid:
        sid = o.get("shop_id")
        b = by_shop.setdefault(sid, {"shop_id": sid, "shop_name": o.get("shop_name", "—"),
                                     "commission": 0.0, "ca": 0.0, "currency": o.get("currency", "")})
        b["commission"] += float(o.get("commission", 0) or 0)
        b["ca"] += float(o.get("total", 0) or 0)
    commission_by_shop = sorted(by_shop.values(), key=lambda x: x["commission"], reverse=True)
    for b in commission_by_shop:
        b["commission"] = round(b["commission"], 2)
        b["ca"] = round(b["ca"], 2)
    withdrawals_pending = await db.withdrawal_requests.count_documents({"status": {"$in": ["DEMANDE", "EN_VERIFICATION"]}})
    txs = await db.wallet_transactions.find({}).to_list(5000)
    bonus_total = sum(t["amount"] for t in txs if t["wallet"] == "bonus_promo" and t["status"] in ("PENDING", "AVAILABLE"))
    recette_total = sum(t["amount"] for t in txs if t["wallet"].startswith("earning") and t["status"] in ("PENDING", "AVAILABLE"))
    approved_shops = await db.shops.find({"status": "APPROVED"}).to_list(500)
    all_shops = await db.shops.find({}).to_list(500)
    return {
        "total_users": total_users, "clients": clients, "merchants": merchants,
        "shops_total": shops_total, "shops_pending": shops_pending, "shops_approved": shops_approved,
        "products": products, "orders_total": len(orders), "ca_global": round(ca, 2),
        "commission_total": round(commission_total, 2),
        "commission_by_shop": commission_by_shop[:10],
        "withdrawals_pending": withdrawals_pending, "bonus_total": round(bonus_total, 2),
        "recette_total": round(recette_total, 2),
        "countries_active": len(set(s.get("country") for s in approved_shops)),
        "currencies_used": list(set(s.get("currency") for s in all_shops)),
    }


def _staff_countries(user: dict):
    """Countries a staff member is restricted to; None means unrestricted."""
    if user.get("role") in ("SUPER_ADMIN",):
        return None
    return list(user.get("countries") or []) or None


async def _staff_shop_ids(user: dict):
    countries = _staff_countries(user)
    if countries is None:
        return None
    return [s["id"] async for s in db.shops.find({"country": {"$in": countries}}, {"id": 1})]


async def _assert_shop_in_scope(user: dict, shop_id):
    ids = await _staff_shop_ids(user)
    if ids is not None and shop_id not in ids:
        raise HTTPException(status_code=403, detail="Ce pays ne fait pas partie de votre périmètre")


@api.get("/admin/shops")
async def admin_shops(status: Optional[str] = None, user: dict = Depends(require_module("shops"))):
    query = {}
    if status:
        query["status"] = status
    countries = _staff_countries(user)
    if countries is not None:
        query["country"] = {"$in": countries}
    shops = await db.shops.find(query).sort("created_at", -1).to_list(500)
    result = []
    for s in shops:
        owner = await db.users.find_one({"_id": oid(s["owner_id"])}, {"profiles": 1, "role": 1})
        owner_profiles = (owner.get("profiles") or [owner.get("role")]) if owner else []
        kyc = await db.merchant_verifications.find_one({"user_id": s["owner_id"]}) if "MERCHANT" in owner_profiles else None
        item = serialize(s)
        item["kyc_status"] = kyc["status"] if kyc else "NONE"
        item["product_count"] = await db.products.count_documents({"shop_id": s["id"], "status": {"$ne": "DELETED"}})
        item["storage_used_mb"] = _mb(await _shop_storage_bytes(s["id"]))
        result.append(item)
    return {"shops": result}


@api.get("/admin/my-merchant-access-request")
async def my_merchant_access_request(user: dict = Depends(require_roles("ADMIN"))):
    request_doc = await db.merchant_access_requests.find_one(
        {"user_id": user["id"]}, sort=[("created_at", -1)]
    )
    return {"request": serialize(request_doc) if request_doc else None}


@api.post("/admin/my-merchant-access-request")
async def request_merchant_access(req: MerchantAccessRequestReq, user: dict = Depends(require_roles("ADMIN"))):
    if not req.accept_terms:
        raise HTTPException(status_code=400, detail="L’acceptation des conditions commerçant est obligatoire.")
    profiles = user.get("profiles") or [user.get("role")]
    if "MERCHANT" in profiles:
        raise HTTPException(status_code=409, detail="Ce compte dispose déjà du profil commerçant.")
    existing = await db.merchant_access_requests.find_one(
        {"user_id": user["id"]}, sort=[("created_at", -1)]
    )
    if existing and existing["status"] in ("PENDING", "REVIEWING"):
        return {"request": serialize(existing)}
    if existing and existing["status"] == "APPROVED":
        raise HTTPException(status_code=409, detail="L’accès commerçant a déjà été autorisé.")
    doc = {
        "id": existing["id"] if existing else new_id(),
        "user_id": user["id"],
        "name": user.get("name", ""),
        "email": user.get("email", ""),
        "status": "PENDING",
        "reason": "",
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "reviewed_at": None,
        "reviewed_by": None,
    }
    if existing:
        await db.merchant_access_requests.update_one({"id": existing["id"]}, {"$set": doc})
    else:
        await db.merchant_access_requests.insert_one(doc)
    await audit_log(user, "REQUEST_MERCHANT_ACCESS", "merchant_access_request", doc["id"], None, "PENDING")
    async for super_admin in db.users.find({"role": "SUPER_ADMIN"}):
        await notify(str(super_admin["_id"]), "MERCHANT_ACCESS_REQUEST", "Demande d’accès commerçant",
                     f"{doc['name']} ({doc['email']}) demande l’autorisation d’ouvrir une boutique.", "/admin/shops")
    return {"request": serialize(doc)}


@api.get("/admin/merchant-access-requests")
async def list_merchant_access_requests(user: dict = Depends(require_roles("SUPER_ADMIN"))):
    requests = await db.merchant_access_requests.find({"status": "PENDING"}).sort("created_at", 1).to_list(500)
    return {"requests": [serialize(request_doc) for request_doc in requests]}


@api.put("/admin/merchant-access-requests/{request_id}/approve")
async def approve_merchant_access_request(request_id: str, request: Request,
                                          user: dict = Depends(require_roles("SUPER_ADMIN"))):
    request_doc = await db.merchant_access_requests.find_one({"id": request_id, "status": "PENDING"})
    if not request_doc:
        raise HTTPException(status_code=409, detail="Cette demande a déjà été traitée.")
    target = await db.users.find_one({"_id": ObjectId(request_doc["user_id"])})
    if not target or target.get("role") != "ADMIN":
        raise HTTPException(status_code=409, detail="Le compte administrateur associé à cette demande n’est plus disponible.")
    claim = await db.merchant_access_requests.update_one(
        {"id": request_id, "status": "PENDING"}, {"$set": {"status": "REVIEWING"}}
    )
    if not claim.modified_count:
        raise HTTPException(status_code=409, detail="Cette demande a déjà été traitée.")
    await db.users.update_one(
        {"_id": target["_id"]},
        {"$addToSet": {"profiles": {"$each": ["ADMIN", "MERCHANT"]}},
         "$set": {"merchant_terms_accepted_at": now_iso(), "merchant_terms_version": "2026-10-26"}},
    )
    now = now_iso()
    await db.merchant_access_requests.update_one(
        {"id": request_id, "status": "REVIEWING"},
        {"$set": {"status": "APPROVED", "reviewed_at": now, "reviewed_by": user["id"], "updated_at": now}},
    )
    await audit_log(user, "APPROVE_MERCHANT_ACCESS", "merchant_access_request", request_id, "PENDING", "APPROVED", _client_ip(request))
    await notify(request_doc["user_id"], "MERCHANT_ACCESS_APPROVED", "Accès commerçant autorisé",
                 "Le super-administrateur a autorisé la création de votre boutique. Vous pouvez maintenant ouvrir votre espace commerçant.",
                 "/admin/my-shop-request")
    return {"message": "Accès commerçant autorisé"}


@api.put("/admin/merchant-access-requests/{request_id}/reject")
async def reject_merchant_access_request(request_id: str, req: MerchantAccessDecisionReq, request: Request,
                                        user: dict = Depends(require_roles("SUPER_ADMIN"))):
    request_doc = await db.merchant_access_requests.find_one({"id": request_id, "status": "PENDING"})
    if not request_doc:
        raise HTTPException(status_code=409, detail="Cette demande a déjà été traitée.")
    reason = (req.reason or "").strip()[:500]
    claim = await db.merchant_access_requests.update_one(
        {"id": request_id, "status": "PENDING"}, {"$set": {"status": "REVIEWING"}}
    )
    if not claim.modified_count:
        raise HTTPException(status_code=409, detail="Cette demande a déjà été traitée.")
    now = now_iso()
    await db.merchant_access_requests.update_one(
        {"id": request_id, "status": "REVIEWING"},
        {"$set": {"status": "REJECTED", "reason": reason, "reviewed_at": now,
                  "reviewed_by": user["id"], "updated_at": now}},
    )
    await audit_log(user, "REJECT_MERCHANT_ACCESS", "merchant_access_request", request_id, "PENDING", reason, _client_ip(request))
    await notify(request_doc["user_id"], "MERCHANT_ACCESS_REJECTED", "Demande d’accès commerçant refusée",
                 reason or "Votre demande d’ouverture de boutique a été refusée.", "/admin/my-shop-request")
    return {"message": "Demande refusée"}


@api.put("/admin/shops/{shop_id}/suspend")
async def suspend_shop(shop_id: str, req: SuspendReq, request: Request, user: dict = Depends(require_module("shops"))):
    shop = await _shop_or_404(shop_id)
    await db.shops.update_one({"id": shop_id}, {"$set": {"suspended": True, "suspension_reason": req.reason or ""}})
    await audit_log(user, "SUSPEND_SHOP", "shop", shop_id, False, True, _client_ip(request))
    await send_message(shop["owner_id"], "merchant_shop_suspended", {"shop": shop["name"], "reason": req.reason or "—"},
                       "/merchant", "SHOP_SUSPENDED")
    return {"message": "Boutique suspendue"}


@api.put("/admin/shops/{shop_id}/reactivate")
async def reactivate_shop(shop_id: str, request: Request, user: dict = Depends(require_module("shops"))):
    shop = await _shop_or_404(shop_id)
    await db.shops.update_one({"id": shop_id}, {"$set": {"suspended": False, "suspension_reason": ""}})
    await audit_log(user, "REACTIVATE_SHOP", "shop", shop_id, True, False, _client_ip(request))
    await send_message(shop["owner_id"], "merchant_shop_reactivated", {"shop": shop["name"]}, "/merchant", "SHOP_REACTIVATED")
    return {"message": "Boutique réactivée"}


@api.put("/admin/shops/{shop_id}/commission")
async def set_shop_commission(shop_id: str, req: ShopCommissionReq, request: Request, user: dict = Depends(require_module("shops"))):
    shop = await _shop_or_404(shop_id)
    rate = None if req.commission_rate is None else round(min(1.0, max(0.0, float(req.commission_rate))), 4)
    await db.shops.update_one({"id": shop_id}, {"$set": {"commission_rate": rate}})
    await audit_log(user, "SET_SHOP_COMMISSION", "shop", shop_id, shop.get("commission_rate"), rate, _client_ip(request))
    return {"message": "Commission mise à jour", "commission_rate": rate}


@api.put("/admin/shops/{shop_id}/quota")
async def set_shop_quota(shop_id: str, req: ShopQuotaReq, request: Request, user: dict = Depends(require_module("shops"))):
    shop = await _shop_or_404(shop_id)
    upd = {"product_quota": max(0, int(req.product_quota)), "storage_quota_mb": max(0, int(req.storage_quota_mb))}
    await db.shops.update_one({"id": shop_id}, {"$set": upd})
    await audit_log(user, "SET_SHOP_QUOTA", "shop", shop_id, shop.get("product_quota"), upd["product_quota"], _client_ip(request))
    return {"message": "Quota mis à jour", **upd}


@api.get("/admin/shops/{shop_id}")
async def admin_shop_detail(shop_id: str, user: dict = Depends(require_module("shops"))):
    shop = await _shop_or_404(shop_id)
    owner = await db.users.find_one({"_id": ObjectId(shop["owner_id"])}, {"role": 1, "profiles": 1})
    owner_profiles = (owner.get("profiles") or [owner.get("role")]) if owner else []
    kyc = await db.merchant_verifications.find_one({"user_id": shop["owner_id"]}) if "MERCHANT" in owner_profiles else None
    kyc_out = serialize(kyc) if kyc else None
    shop_out = serialize(shop)
    shop_out["owner_role"] = owner.get("role") if owner else None
    shop_out["product_count"] = await db.products.count_documents({"shop_id": shop_id, "status": {"$ne": "DELETED"}})
    shop_out["storage_used_mb"] = _mb(await _shop_storage_bytes(shop_id))
    return {"shop": shop_out, "kyc": kyc_out}


@api.put("/admin/shops/{shop_id}/approve")
async def approve_shop(shop_id: str, request: Request, user: dict = Depends(require_module("shops"))):
    shop = await _shop_or_404(shop_id)
    if shop["status"] not in ("SUBMITTED", "UNDER_REVIEW"):
        raise HTTPException(status_code=400, detail="Seule une boutique soumise peut être approuvée")
    owner = await db.users.find_one({"_id": ObjectId(shop["owner_id"])}, {"role": 1})
    if owner and owner.get("role") == "ADMIN" and user.get("role") != "SUPER_ADMIN":
        raise HTTPException(status_code=403, detail="Seul le super-administrateur peut approuver la boutique d’un administrateur.")
    await db.shops.update_one({"id": shop_id}, {"$set": {"status": "APPROVED", "rejection_reason": ""}})
    await audit_log(user, "APPROVE_SHOP", "shop", shop_id, shop["status"], "APPROVED", _client_ip(request))
    await notify(shop["owner_id"], "SHOP_APPROVED", "Boutique approuvée",
                 f"Félicitations ! Votre boutique {shop['name']} est approuvée.", "/merchant")
    return {"message": "Boutique approuvée"}


@api.put("/admin/shops/{shop_id}/reject")
async def reject_shop(shop_id: str, payload: dict, request: Request, user: dict = Depends(require_module("shops"))):
    shop = await _shop_or_404(shop_id)
    if shop["status"] not in ("SUBMITTED", "UNDER_REVIEW"):
        raise HTTPException(status_code=400, detail="Seule une boutique soumise peut être rejetée")
    owner = await db.users.find_one({"_id": ObjectId(shop["owner_id"])}, {"role": 1})
    if owner and owner.get("role") == "ADMIN" and user.get("role") != "SUPER_ADMIN":
        raise HTTPException(status_code=403, detail="Seul le super-administrateur peut rejeter la boutique d’un administrateur.")
    reason = payload.get("reason", "Non conforme")
    await db.shops.update_one({"id": shop_id}, {"$set": {"status": "REJECTED", "rejection_reason": reason}})
    await audit_log(user, "REJECT_SHOP", "shop", shop_id, shop["status"], "REJECTED", _client_ip(request))
    await notify(shop["owner_id"], "SHOP_REJECTED", "Boutique rejetée",
                 f"Votre boutique {shop['name']} a été rejetée : {reason}", "/merchant")
    return {"message": "Boutique rejetée"}


@api.put("/admin/kyc/{user_id}")
async def admin_verify_kyc(user_id: str, payload: dict, user: dict = Depends(require_module("shops"))):
    target = await db.users.find_one({"_id": oid(user_id)})
    if not target or "MERCHANT" not in (target.get("profiles") or [target.get("role")]):
        raise HTTPException(status_code=404, detail="Compte commerçant introuvable")
    status = payload.get("status", "APPROUVE")
    if status not in ["EN_ATTENTE", "EN_VERIFICATION", "APPROUVE", "REJETE", "DOCUMENT_EXPIRE"]:
        raise HTTPException(status_code=400, detail="Statut invalide")
    await db.merchant_verifications.update_one({"user_id": user_id}, {"$set": {"status": status}})
    await db.users.update_one({"_id": ObjectId(user_id)}, {"$set": {"kyc_status": status}})
    await audit_log(user, "VERIFY_KYC", "kyc", user_id, None, status)
    await notify(user_id, "KYC", "Vérification d'identité", f"Statut KYC : {status}", "/account/profile")
    return {"message": "KYC mis à jour"}


@api.get("/admin/kyc/{user_id}/document")
async def admin_kyc_document(user_id: str, user: dict = Depends(require_module("shops"))):
    target = await db.users.find_one({"_id": oid(user_id)})
    if not target or "MERCHANT" not in (target.get("profiles") or [target.get("role")]):
        raise HTTPException(status_code=404, detail="Compte commerçant introuvable")
    kyc = await db.merchant_verifications.find_one({"user_id": user_id})
    if not kyc:
        raise HTTPException(status_code=404, detail="Document introuvable")
    await audit_log(user, "VIEW_KYC_DOC", "kyc", user_id, None, None)
    return {"file_data": kyc.get("file_data", ""), "doc_type": kyc.get("doc_type")}


@api.get("/admin/users")
async def admin_users(user: dict = Depends(require_module("users"))):
    countries = _staff_countries(user)
    users = await db.users.find({"country": {"$in": countries}} if countries is not None else {}).sort("created_at", -1).to_list(1000)
    return {"users": [_user_public(u) for u in users]}


@api.get("/admin/withdrawals")
async def admin_withdrawals(status: Optional[str] = None, user: dict = Depends(require_module("finance"))):
    query = {}
    if status:
        query["status"] = status
    ws = await db.withdrawal_requests.find(query).sort("created_at", -1).to_list(500)
    return {"withdrawals": [serialize(w) for w in ws]}


@api.put("/admin/withdrawals/{wid}")
async def admin_decide_withdrawal(wid: str, req: WithdrawDecisionReq, request: Request, user: dict = Depends(require_module("finance"))):
    w = await db.withdrawal_requests.find_one({"id": wid})
    if not w:
        raise HTTPException(status_code=404, detail="Demande introuvable")
    if w["status"] in ("TRAITE", "REFUSE", "ANNULE"):
        raise HTTPException(status_code=400, detail="Demande déjà clôturée")
    status = req.status
    if status not in ("APPROUVE", "REFUSE", "TRAITE", "EN_VERIFICATION"):
        raise HTTPException(status_code=400, detail="Statut invalide")
    if status == "TRAITE" and not (req.reference or "").strip():
        raise HTTPException(status_code=400, detail="Justificatif (référence) obligatoire pour marquer TRAITE")

    # Double-validation: large withdrawals need a second admin's approval.
    settings = await get_settings()
    threshold = float(settings.get("refund_threshold", 100000.0))
    if status == "TRAITE" and float(w.get("amount", 0)) > threshold and not w.get("double_validated"):
        existing = await db.approval_requests.find_one(
            {"kind": "WITHDRAWAL", "target_id": wid, "status": "PENDING"})
        if not existing:
            await _create_approval(user, "WITHDRAWAL", wid, {
                "reference": req.reference, "amount": w["amount"], "currency": w["currency"],
                "user_id": w["user_id"],
            }, f"Retrait de {w['amount']} {w['currency']} > seuil {threshold}", request)
        await db.withdrawal_requests.update_one(
            {"id": wid}, {"$set": {"status": "EN_VERIFICATION", "reference": req.reference}})
        await audit_log(user, "WITHDRAWAL_NEEDS_2ND_APPROVAL", "withdrawal", wid, w["status"], "EN_VERIFICATION")
        return {"message": "Montant élevé : une seconde validation administrateur est requise.",
                "requires_double_validation": True}

    upd = {"status": status}
    if req.reference:
        upd["reference"] = req.reference
    await db.withdrawal_requests.update_one({"id": wid}, {"$set": upd})
    if status == "TRAITE" and not w.get("debited"):
        await add_wallet_tx(w["user_id"], "general", w["amount"], w["currency"], "WITHDRAWAL",
                            "WITHDRAWN", f"Retrait traité #{wid[:8]}", actor_id=user["id"], idem_key=f"withdrawal-debit:{wid}")
        await db.withdrawal_requests.update_one({"id": wid}, {"$set": {"debited": True}})
    await audit_log(user, "WITHDRAWAL_DECISION", "withdrawal", wid, w["status"], status, _client_ip(request))
    await send_message(w["user_id"], "client_withdrawal_processed", {"amount": _m(w.get("amount"), w.get("currency")), "status": status},
                       "/account/withdrawals", "WITHDRAWAL")
    return {"message": "Décision enregistrée"}


@api.get("/admin/audit-logs")
async def admin_audit(user: dict = Depends(require_module("audit"))):
    logs = await db.audit_logs.find({}).sort("created_at", -1).to_list(300)
    return {"logs": [serialize(l) for l in logs]}


def _order_is_late(o: dict) -> bool:
    if o.get("delivered_confirmed") or o.get("status") in ("LIVREE", "ANNULEE", "REJETEE", "REMBOURSEE", "PARTIELLEMENT_REMBOURSEE"):
        return False
    exp = o.get("expected_delivery")
    if o.get("status") == "EXPEDIEE" and exp:
        return exp < now_iso()
    return False


@api.get("/admin/orders")
async def admin_orders(shop_id: Optional[str] = None, status: Optional[str] = None,
                       carrier_id: Optional[str] = None, date_from: Optional[str] = None,
                       date_to: Optional[str] = None, late: Optional[bool] = None,
                       user: dict = Depends(require_module("orders"))):
    query = {}
    if shop_id:
        query["shop_id"] = shop_id
    scope_ids = await _staff_shop_ids(user)
    if scope_ids is not None:
        query["shop_id"] = {"$in": [shop_id] if shop_id and shop_id in scope_ids else ([] if shop_id else scope_ids)}
    if status:
        query["status"] = status
    if carrier_id:
        query["carrier_id"] = carrier_id
    if date_from or date_to:
        query["created_at"] = {}
        if date_from:
            query["created_at"]["$gte"] = date_from
        if date_to:
            query["created_at"]["$lte"] = date_to + "T23:59:59"
    orders = await db.orders.find(query).sort("created_at", -1).to_list(1000)
    out = []
    late_count = 0
    for o in orders:
        item = serialize(o)
        item["is_late"] = _order_is_late(o)
        if item["is_late"]:
            late_count += 1
        out.append(item)
    if late:
        out = [o for o in out if o["is_late"]]
    return {"orders": out, "late_count": late_count, "total": len(orders)}


# ---------------- Module 5: Carriers (transporteurs modulaires) ----------------
@api.get("/carriers")
async def list_carriers(user: dict = Depends(get_current_user)):
    rows = await db.carriers.find({"active": True, "suspended": {"$ne": True}}).sort("name", 1).to_list(100)
    return {"carriers": [serialize(c) for c in rows]}


@api.get("/admin/carriers")
async def admin_list_carriers(user: dict = Depends(require_module("settings"))):
    rows = await db.carriers.find({}).sort("name", 1).to_list(100)
    return {"carriers": [serialize(c) for c in rows]}


@api.post("/admin/carriers")
async def create_carrier(req: CarrierReq, request: Request, user: dict = Depends(require_module("settings"))):
    doc = {"id": new_id(), **req.model_dump(), "suspended": False, "created_at": now_iso()}
    await db.carriers.insert_one(doc)
    await audit_log(user, "CREATE_CARRIER", "carrier", doc["id"], None, doc["name"], _client_ip(request))
    return {"carrier": serialize(doc)}


@api.put("/admin/carriers/{cid}")
async def update_carrier(cid: str, req: CarrierUpdateReq, request: Request, user: dict = Depends(require_module("settings"))):
    carrier = await db.carriers.find_one({"id": cid})
    if not carrier:
        raise HTTPException(status_code=404, detail="Transporteur introuvable")
    upd = {k: v for k, v in req.model_dump().items() if v is not None}
    if upd:
        await db.carriers.update_one({"id": cid}, {"$set": upd})
    await audit_log(user, "UPDATE_CARRIER", "carrier", cid, None, upd, _client_ip(request))
    fresh = await db.carriers.find_one({"id": cid})
    return {"carrier": serialize(fresh)}


@api.delete("/admin/carriers/{cid}")
async def delete_carrier(cid: str, request: Request, user: dict = Depends(require_module("settings"))):
    res = await db.carriers.delete_one({"id": cid})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Transporteur introuvable")
    await audit_log(user, "DELETE_CARRIER", "carrier", cid, None, None, _client_ip(request))
    return {"message": "Transporteur supprimé"}


@api.put("/orders/{order_id}/shipping")
async def assign_shipping(order_id: str, req: ShippingReq, user: dict = Depends(require_roles("MERCHANT"))):
    order = await _order_or_404(order_id)
    shop = await db.shops.find_one({"id": order["shop_id"]})
    if not shop or shop["owner_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    carrier = await db.carriers.find_one({"id": req.carrier_id})
    if not carrier or carrier.get("suspended") or not carrier.get("active", True):
        raise HTTPException(status_code=400, detail="Transporteur indisponible")
    upd = {"carrier_id": carrier["id"], "carrier_name": carrier["name"]}
    if req.tracking:
        upd["tracking_number"] = req.tracking
    await db.orders.update_one({"id": order_id}, {"$set": upd})
    await audit_log(user, "ASSIGN_CARRIER", "order", order_id, order.get("carrier_name"), carrier["name"])
    await notify(order["customer_id"], "ORDER_UPDATE", "Transporteur assigné",
                 f"Commande {order['ref']} confiée à {carrier['name']}. Suivi : {upd.get('tracking_number', order.get('tracking_number'))}",
                 f"/account/orders?order_id={order['id']}")
    await send_to_users({"role": "CARRIER_AGENT", "carrier_id": carrier["id"], "status": "ACTIVE"}, "carrier_new_parcel",
                        {"ref": order["ref"], "shop": order.get("shop_name", ""),
                         "destination": order.get("destination_country") or order.get("address", "")},
                        f"/partner/parcels?order_id={order['id']}", "PARCEL")
    return {"message": "Transporteur assigné", **upd}


@api.get("/orders/{order_id}/label")
async def order_label_pdf(order_id: str, user: dict = Depends(get_current_user)):
    order = await _order_or_404(order_id)
    shop = await db.shops.find_one({"id": order["shop_id"]})
    if not (rbac.is_staff(user) or (shop and shop.get("owner_id") == user["id"])):
        raise HTTPException(status_code=403, detail="Accès refusé")
    carrier = await db.carriers.find_one({"id": order["carrier_id"]}) if order.get("carrier_id") else None
    pdf = finance.build_label(order, shop or {}, carrier or {})
    return StreamingResponse(io.BytesIO(pdf), media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="Etiquette-{order["ref"]}.pdf"'})


# ---------------- Private clients (carnet) ----------------
@api.get("/private-clients")
async def list_private_clients(user: dict = Depends(get_current_user)):
    clients = await db.private_clients.find({"owner_id": user["id"]}).sort("created_at", -1).to_list(300)
    return {"clients": [serialize(c) for c in clients]}


@api.post("/private-clients")
async def create_private_client(req: PrivateClientReq, user: dict = Depends(get_current_user)):
    doc = {"id": new_id(), "owner_id": user["id"], **req.model_dump(), "created_at": now_iso()}
    await db.private_clients.insert_one(doc)
    return {"client": serialize(doc)}


@api.delete("/private-clients/{cid}")
async def delete_private_client(cid: str, user: dict = Depends(get_current_user)):
    await db.private_clients.delete_one({"id": cid, "owner_id": user["id"]})
    return {"message": "Client supprimé"}


# ---------------- Order receipt scan / shipping label ----------------
@api.post("/orders/{order_id}/confirm-receipt")
async def confirm_receipt(order_id: str, req: ConfirmReceiptReq, user: dict = Depends(get_current_user)):
    order = await db.orders.find_one({"id": order_id})
    if not order:
        raise HTTPException(status_code=404, detail="Commande introuvable")
    if order["customer_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    code = (req.code or "").strip()
    if code != order.get("tracking_number") and code != order.get("ref"):
        raise HTTPException(status_code=400, detail="Code de suivi invalide")
    await db.orders.update_one({"id": order_id}, {"$set": {"delivered_confirmed": True, "received_by": user["id"], "received_at": now_iso()}})
    await _deliver_last_mile(order, user)
    await audit_log(user, "CONFIRM_RECEIPT", "order", order_id, None, code)
    await notify(order["customer_id"], "ORDER_UPDATE", "Réception confirmée",
                 f"Réception de la commande {order['ref']} confirmée par scan.",
                 f"/account/orders?order_id={order['id']}")
    return {"message": "Réception confirmée"}


# ---------------- Shop payment provider ----------------
@api.put("/shops/{shop_id}/payment")
async def update_payment_provider(shop_id: str, req: PaymentProviderReq, user: dict = Depends(require_roles("MERCHANT"))):
    shop = await _shop_or_404(shop_id)
    if shop["owner_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Accès refusé")
    await db.shops.update_one({"id": shop_id}, {"$set": {
        "payment_provider": req.provider or "MONITY_WORLD",
        "payment_config": {"api_key": req.api_key or "", "account": req.account or ""},
    }})
    await audit_log(user, "UPDATE_PAYMENT_PROVIDER", "shop", shop_id, shop.get("payment_provider"), req.provider)
    return {"message": "Fournisseur de paiement mis à jour"}


@api.post("/orders/confirm-by-tracking")
async def confirm_by_tracking(req: ConfirmByTrackingReq, user: dict = Depends(get_current_user)):
    code = (req.code or "").strip()
    order = await db.orders.find_one({"customer_id": user["id"],
                                      "$or": [{"tracking_number": code}, {"ref": code}]})
    if not order:
        raise HTTPException(status_code=404, detail="Aucune commande ne correspond à ce code")
    if order.get("delivered_confirmed"):
        await _deliver_last_mile(order, user)
        return {"message": "Réception déjà confirmée", "ref": order["ref"]}
    await db.orders.update_one({"id": order["id"]}, {"$set": {"delivered_confirmed": True, "received_by": user["id"], "received_at": now_iso()}})
    await _deliver_last_mile(order, user)
    await audit_log(user, "CONFIRM_RECEIPT", "order", order["id"], None, code)
    return {"message": "Réception confirmée", "ref": order["ref"]}


async def _deliver_last_mile(order: dict, user: dict):
    """Relay pickup / local courier handover confirmed by the client's code -> order delivered."""
    if order.get("status") != "EXPEDIEE" or not order.get("last_mile"):
        return
    res = await db.orders.update_one({"id": order["id"], "status": "EXPEDIEE"}, {
        "$set": {"status": "LIVREE"},
        "$push": {"status_history": {"status": "LIVREE", "at": now_iso(), "by": user["id"]}}})
    if res.modified_count:
        shop = await db.shops.find_one({"id": order["shop_id"]})
        await _apply_delivered(order, shop)
        if shop:
            await send_message(shop["owner_id"], "merchant_order_delivered", {"ref": order["ref"]},
                               f"/merchant/orders?order_id={order['id']}", "ORDER_UPDATE")
            await send_message(order["customer_id"], "client_order_delivered", {"ref": order["ref"]},
                               f"/account/orders?order_id={order['id']}", "ORDER_UPDATE")
            if order.get("carrier_id"):
                await send_to_users({"role": "CARRIER_AGENT", "carrier_id": order["carrier_id"], "status": "ACTIVE"},
                                    "carrier_parcel_delivered", {"ref": order["ref"]},
                                    f"/partner/parcels?order_id={order['id']}", "PARCEL")


# ---------------- Module 3: Product moderation & reports (signalements) ----------------
@api.post("/products/{product_id}/report")
async def report_product(product_id: str, req: ProductReportReq, user: dict = Depends(get_current_user)):
    _deny_partner(user)
    product = await db.products.find_one({"id": product_id})
    if not product:
        raise HTTPException(status_code=404, detail="Article introuvable")
    doc = {
        "id": new_id(), "product_id": product_id, "product_name": product.get("name"),
        "shop_id": product.get("shop_id"), "shop_name": product.get("shop_name"),
        "reporter_id": user["id"], "reporter_name": user.get("name"), "auto": False,
        "reason": req.reason, "comment": req.comment or "", "status": "OPEN",
        "created_at": now_iso(),
    }
    await db.product_reports.insert_one(doc)
    open_count = await db.product_reports.count_documents({"product_id": product_id, "status": "OPEN"})
    # Automatic escalation: flag the product once it accumulates enough open reports.
    if open_count >= 3 and not product.get("flagged"):
        await db.products.update_one({"id": product_id}, {"$set": {"flagged": True}})
        await db.product_reports.insert_one({
            "id": new_id(), "product_id": product_id, "product_name": product.get("name"),
            "shop_id": product.get("shop_id"), "shop_name": product.get("shop_name"),
            "reporter_id": None, "reporter_name": "Système", "auto": True,
            "reason": "SEUIL_SIGNALEMENTS", "comment": f"{open_count} signalements ouverts", "status": "OPEN",
            "created_at": now_iso(),
        })
        await _notify_moderators("PRODUCT_REPORT", "Produit signalé (automatique)",
                                 f"Le produit « {product.get('name')} » a atteint {open_count} signalements.", "/admin/reports")
    else:
        await _notify_moderators("PRODUCT_REPORT", "Nouveau signalement",
                                 f"Signalement sur « {product.get('name')} » : {req.reason}", "/admin/reports")
    return {"message": "Signalement enregistré. Merci."}


async def _refresh_review_stats(product_id: str):
    reviews = await db.product_reviews.find({"product_id": product_id}).to_list(5000)
    count = len(reviews)
    negative = sum(1 for r in reviews if r["rating"] <= 2)
    avg = round(sum(r["rating"] for r in reviews) / count, 2) if count else 0
    await db.products.update_one({"id": product_id}, {"$set": {
        "review_count": count, "review_avg": avg, "negative_review_count": negative}})
    return count, negative, avg


@api.get("/products/{product_id}/reviews")
async def list_product_reviews(product_id: str):
    reviews = await db.product_reviews.find({"product_id": product_id}).sort("created_at", -1).to_list(200)
    count = len(reviews)
    avg = round(sum(r["rating"] for r in reviews) / count, 2) if count else 0
    return {"count": count, "average": avg, "reviews": [
        {"id": r["id"], "user_id": r["user_id"], "user_name": r.get("user_name") or "Client",
         "rating": r["rating"], "comment": r.get("comment", ""), "created_at": r["created_at"]}
        for r in reviews]}


@api.post("/products/{product_id}/reviews")
async def post_product_review(product_id: str, req: ProductReviewReq, user: dict = Depends(get_current_user)):
    _deny_partner(user)
    if not 1 <= req.rating <= 5:
        raise HTTPException(status_code=400, detail="La note doit être comprise entre 1 et 5")
    product = await db.products.find_one({"id": product_id, "status": "ACTIVE", "moderation_status": "APPROVED"})
    if not product:
        raise HTTPException(status_code=404, detail="Article introuvable")
    comment = (req.comment or "").strip()[:1000]
    now = now_iso()
    existing = await db.product_reviews.find_one({"product_id": product_id, "user_id": user["id"]})
    if existing:
        await db.product_reviews.update_one({"id": existing["id"]}, {"$set": {
            "rating": req.rating, "comment": comment, "updated_at": now}})
    else:
        await db.product_reviews.insert_one({
            "id": new_id(), "product_id": product_id, "product_name": product.get("name"),
            "shop_id": product.get("shop_id"), "user_id": user["id"],
            "user_name": (user.get("name") or "Client").split(" ")[0],
            "rating": req.rating, "comment": comment, "created_at": now})
    count, negative, avg = await _refresh_review_stats(product_id)
    if req.rating <= 2:
        open_auto = await db.product_reports.find_one(
            {"product_id": product_id, "reason": "AVIS_NEGATIFS", "status": "OPEN"})
        if not open_auto:
            await db.products.update_one({"id": product_id}, {"$set": {"flagged": True}})
            await db.product_reports.insert_one({
                "id": new_id(), "product_id": product_id, "product_name": product.get("name"),
                "shop_id": product.get("shop_id"), "shop_name": product.get("shop_name"),
                "reporter_id": None, "reporter_name": "Système", "auto": True,
                "reason": "AVIS_NEGATIFS", "comment": f"Avis négatif ({req.rating}/5) — moyenne {avg}/5 sur {count} avis",
                "status": "OPEN", "created_at": now})
            await _notify_moderators("PRODUCT_REPORT", "Avis négatif sur un produit",
                                     f"Le produit « {product.get('name')} » a reçu un avis négatif.", "/admin/reviews")
    return {"message": "Merci pour votre avis", "count": count, "average": avg}


@api.get("/admin/reviews")
async def admin_reviews(product_id: Optional[str] = None, negative: Optional[bool] = None,
                        user: dict = Depends(require_module("moderation"))):
    query = {}
    scope_ids = await _staff_shop_ids(user)
    if scope_ids is not None:
        query["shop_id"] = {"$in": scope_ids}
    if product_id:
        query["product_id"] = product_id
    if negative:
        query["rating"] = {"$lte": 2}
    reviews = await db.product_reviews.find(query).sort("created_at", -1).to_list(500)
    flagged = await db.products.find(
        {"negative_review_count": {"$gt": 0}, "status": {"$ne": "DELETED"},
         **({"shop_id": {"$in": scope_ids}} if scope_ids is not None else {})},
        {"id": 1, "name": 1, "shop_name": 1, "review_avg": 1, "review_count": 1, "negative_review_count": 1}
    ).sort("negative_review_count", -1).to_list(200)
    return {"reviews": [serialize(r) for r in reviews], "flagged_products": [serialize(p) for p in flagged]}


@api.delete("/admin/reviews/{review_id}")
async def admin_delete_review(review_id: str, user: dict = Depends(require_module("moderation"))):
    review = await db.product_reviews.find_one({"id": review_id})
    if not review:
        raise HTTPException(status_code=404, detail="Avis introuvable")
    await _assert_shop_in_scope(user, review.get("shop_id"))
    await db.product_reviews.delete_one({"id": review_id})
    count, negative, avg = await _refresh_review_stats(review["product_id"])
    return {"message": "Avis supprimé", "count": count, "average": avg}


@api.get("/admin/products")
async def admin_products(status: Optional[str] = None, flagged: Optional[bool] = None,
                         country: Optional[str] = None,
                         user: dict = Depends(require_module("products"))):
    query = {"status": {"$ne": "DELETED"}}
    if status == "PENDING":
        query["$or"] = [
            {"moderation_status": "PENDING"},
            {"pending_update": {"$exists": True}},
        ]
    elif status:
        query["moderation_status"] = status
    if flagged is not None:
        query["flagged"] = flagged
    allowed = _staff_countries(user)
    wanted = [country] if country else None
    if allowed is not None:
        wanted = [c for c in (wanted or allowed) if c in allowed]
    if wanted is not None:
        query["shop_id"] = {"$in": [sh["id"] async for sh in db.shops.find({"country": {"$in": wanted}}, {"id": 1})]}
    products = await db.products.find(query).sort("created_at", -1).to_list(500)
    out = []
    for p in products:
        item = serialize(p)
        item["has_pending_update"] = bool(p.get("pending_update"))
        item["report_count"] = await db.product_reports.count_documents({"product_id": p["id"], "status": "OPEN"})
        out.append(item)
    return {"products": out}


@api.get("/admin/products/{product_id}/preview")
async def admin_product_preview(product_id: str, user: dict = Depends(require_module("products"))):
    product = await db.products.find_one({"id": product_id, "status": {"$ne": "DELETED"}})
    if not product:
        raise HTTPException(status_code=404, detail="Article introuvable")
    await _assert_shop_in_scope(user, product.get("shop_id"))
    candidate = _pending_product_view(product)
    result = _public_product(candidate, "SIMPLE")
    result["preview"] = True
    result["has_pending_update"] = bool(product.get("pending_update"))
    return {"product": result}


@api.put("/admin/products/{product_id}/moderate")
async def moderate_product(product_id: str, req: ProductModerateReq, request: Request,
                           user: dict = Depends(require_module("products"))):
    product = await db.products.find_one({"id": product_id})
    if not product:
        raise HTTPException(status_code=404, detail="Article introuvable")
    await _assert_shop_in_scope(user, product.get("shop_id"))
    decision = req.decision.upper()
    if decision not in ("APPROVE", "REJECT"):
        raise HTTPException(status_code=400, detail="Décision invalide")
    if product.get("pending_update"):
        if decision == "APPROVE":
            update = dict(product["pending_update"])
            update["daily_offer.status"] = "EXPIRED"
            update["moderation_reason"] = ""
            await db.products.update_one({"id": product_id}, {
                "$set": update,
                "$unset": {"pending_update": "", "pending_update_at": "", "pending_update_reason": ""},
            })
            outcome = "validée"
            notification_type = "merchant_product_approved"
        else:
            await db.products.update_one({"id": product_id}, {
                "$set": {"pending_update_reason": req.reason or "", "updated_at": now_iso()},
                "$unset": {"pending_update": "", "pending_update_at": ""},
            })
            outcome = "refusée"
            notification_type = "merchant_product_rejected"
        shop = await db.shops.find_one({"id": product["shop_id"]})
        if shop:
            await send_message(shop["owner_id"], notification_type, {
                "product": product.get("name", ""), "reason": req.reason or "—",
            }, "/merchant/products", "PRODUCT_MODERATION")
        await audit_log(user, f"MODERATE_PRODUCT_UPDATE_{decision}", "product", product_id,
                        "PENDING_UPDATE", decision, _client_ip(request))
        return {"message": f"Modification du produit {outcome}"}
    new_status = "APPROVED" if decision == "APPROVE" else "REJECTED"
    await db.products.update_one({"id": product_id}, {"$set": {
        "moderation_status": new_status, "moderation_reason": req.reason or ""}})
    shop = await db.shops.find_one({"id": product["shop_id"]})
    if shop:
        msg = f"Votre produit « {product['name']} » a été {'validé' if new_status == 'APPROVED' else 'refusé'}."
        if new_status == "REJECTED" and req.reason:
            msg += f" Motif : {req.reason}"
        await send_message(shop["owner_id"], "merchant_product_approved" if new_status == "APPROVED" else "merchant_product_rejected",
                           {"product": product.get("name", ""), "reason": req.reason or "—"}, "/merchant/products", "PRODUCT_MODERATION")
    await audit_log(user, f"MODERATE_PRODUCT_{decision}", "product", product_id,
                    product.get("moderation_status"), new_status, _client_ip(request))
    return {"message": f"Produit {'validé' if new_status == 'APPROVED' else 'refusé'}"}


@api.get("/admin/reports")
async def admin_reports(status: Optional[str] = "OPEN", user: dict = Depends(require_module("moderation"))):
    query = {} if status == "ALL" else {"status": status or "OPEN"}
    scope_ids = await _staff_shop_ids(user)
    if scope_ids is not None:
        query["shop_id"] = {"$in": scope_ids}
    reports = await db.product_reports.find(query).sort("created_at", -1).to_list(500)
    return {"reports": [serialize(r) for r in reports]}


@api.put("/admin/reports/{report_id}")
async def resolve_report(report_id: str, req: ReportActionReq, request: Request,
                         user: dict = Depends(require_module("moderation"))):
    report = await db.product_reports.find_one({"id": report_id})
    if not report:
        raise HTTPException(status_code=404, detail="Signalement introuvable")
    await _assert_shop_in_scope(user, report.get("shop_id"))
    action = req.action.upper()
    if action not in ("DISMISS", "REJECT_PRODUCT"):
        raise HTTPException(status_code=400, detail="Action invalide")
    if action == "REJECT_PRODUCT":
        pid = report["product_id"]
        await db.products.update_one({"id": pid}, {"$set": {
            "moderation_status": "REJECTED", "moderation_reason": req.reason or "Produit signalé", "flagged": False}})
        await db.product_reports.update_many({"product_id": pid, "status": "OPEN"},
                                             {"$set": {"status": "RESOLVED", "resolved_by": user["id"], "resolved_at": now_iso()}})
        product = await db.products.find_one({"id": pid})
        shop = await db.shops.find_one({"id": report["shop_id"]})
        if shop:
            await send_message(shop["owner_id"], "merchant_product_rejected",
                               {"product": report.get("product_name", ""), "reason": req.reason or "signalements"},
                               "/merchant/products", "PRODUCT_MODERATION")
        await audit_log(user, "REPORT_REJECT_PRODUCT", "product", pid, None, req.reason, _client_ip(request))
    else:
        await db.product_reports.update_one({"id": report_id}, {"$set": {
            "status": "DISMISSED", "resolved_by": user["id"], "resolved_at": now_iso()}})
        remaining = await db.product_reports.count_documents({"product_id": report["product_id"], "status": "OPEN"})
        if remaining == 0:
            await db.products.update_one({"id": report["product_id"]}, {"$set": {"flagged": False}})
        await audit_log(user, "REPORT_DISMISS", "report", report_id, None, None, _client_ip(request))
    return {"message": "Signalement traité"}


# ---------------- Module 1 & 9: Security, RBAC, Staff, Double-validation ----------------
async def _create_approval(actor: dict, kind: str, target_id: str, payload: dict, reason: str, request: Request):
    doc = {
        "id": new_id(), "kind": kind, "target_id": target_id, "payload": payload,
        "reason": reason, "status": "PENDING",
        "requested_by": actor["id"], "requested_by_email": actor.get("email"),
        "created_at": now_iso(), "decided_by": None, "decided_at": None, "note": "",
    }
    await db.approval_requests.insert_one(doc)
    await audit_log(actor, "REQUEST_APPROVAL", kind.lower(), target_id, None, reason, _client_ip(request))
    async for a in db.users.find({"role": {"$in": ["SUPER_ADMIN", "ADMIN"]}, "_id": {"$ne": ObjectId(actor["id"])}}):
        await notify(str(a["_id"]), "APPROVAL", "Double validation requise", reason, "/admin/approvals")
    return doc


async def _execute_approval(appr: dict, approver: dict):
    kind = appr["kind"]
    p = appr.get("payload") or {}
    if kind == "WITHDRAWAL":
        wid = appr["target_id"]
        w = await db.withdrawal_requests.find_one({"id": wid})
        if w and not w.get("debited") and w["status"] not in ("TRAITE", "REFUSE", "ANNULE"):
            await add_wallet_tx(w["user_id"], "general", w["amount"], w["currency"], "WITHDRAWAL",
                                "WITHDRAWN", f"Retrait traité #{wid[:8]} (2e validation)", actor_id=approver["id"],
                                idem_key=f"withdrawal-debit:{wid}")
            await db.withdrawal_requests.update_one({"id": wid}, {"$set": {
                "status": "TRAITE", "debited": True, "double_validated": True,
                "reference": p.get("reference", "")}})
            await notify(w["user_id"], "WITHDRAWAL", "Retrait", "Votre retrait a été traité (TRAITE).",
                         "/account/withdrawals")
    elif kind == "DELETE_MERCHANT":
        uid = appr["target_id"]
        target = await db.users.find_one({"_id": ObjectId(uid)})
        profiles = target.get("profiles") or [target.get("role")] if target else []
        if "CLIENT" in profiles:
            await db.users.update_one(
                {"_id": ObjectId(uid)}, {"$pull": {"profiles": "MERCHANT"}, "$inc": {"token_version": 1}}
            )
            await notify(uid, "ACCOUNT", "Profil commerçant désactivé",
                         "Votre profil commerçant et ses boutiques ont été suspendus. Votre compte client reste actif.",
                         "/account")
        else:
            await db.users.update_one(
                {"_id": ObjectId(uid)}, {"$set": {"status": "DISABLED"}, "$inc": {"token_version": 1}}
            )
            await send_message(uid, "auth_account_suspended", {}, ntype="ACCOUNT")
        await db.shops.update_many({"owner_id": uid}, {"$set": {"suspended": True}})


@api.get("/admin/rbac/meta")
async def rbac_meta(user: dict = Depends(require_module("admins"))):
    return {
        "modules": [{"key": m, "label": rbac.MODULE_LABELS[m]} for m in rbac.MODULES],
        "roles": [{"key": r, "label": rbac.ROLE_LABELS[r]} for r in rbac.STAFF_ROLES if r != "SUPER_ADMIN"],
        "default_permissions": rbac.DEFAULT_ROLE_PERMISSIONS,
    }


@api.get("/admin/staff")
async def list_staff(user: dict = Depends(require_module("admins"))):
    users = await db.users.find({"role": {"$in": rbac.STAFF_ROLES}}).sort("created_at", -1).to_list(500)
    out = []
    for u in users:
        item = _user_public(u)
        item["default_permissions"] = rbac.DEFAULT_ROLE_PERMISSIONS.get(u.get("role"), [])
        item["is_self"] = str(u["_id"]) == user["id"]
        out.append(item)
    return {"staff": out}


@api.post("/admin/staff")
async def create_staff(req: StaffCreateReq, request: Request, user: dict = Depends(require_super())):
    role = req.role.upper()
    if role not in rbac.STAFF_ROLES or role == "SUPER_ADMIN":
        raise HTTPException(status_code=400, detail="Rôle invalide")
    email = req.email.lower().strip()
    if await db.users.find_one({"email": email}):
        raise HTTPException(status_code=400, detail="Cet e-mail est déjà utilisé")
    perms = req.permissions if isinstance(req.permissions, dict) else \
        {m: (m in rbac.DEFAULT_ROLE_PERMISSIONS.get(role, [])) for m in rbac.MODULES}
    doc = {
        "name": req.name.strip(), "email": email, "password_hash": hash_password(req.password),
        "phone": "", "role": role, "country": "", "currency": "", "token_version": 0,
        "phone_verified": True, "email_verified": True, "kyc_status": "NONE",
        "invite_code": gen_invite_code(), "is_partner": False,
        "status": "ACTIVE", "permissions": perms, "shop_ids": req.shop_ids or [],
        "countries": sorted({c.strip() for c in req.countries if c.strip()}),
        "delegation": {"enabled": False}, "two_factor_enabled": False, "two_factor_channel": "email",
        "created_at": now_iso(), "created_by": user["id"],
    }
    res = await db.users.insert_one(doc)
    doc["_id"] = res.inserted_id
    await audit_log(user, "CREATE_STAFF", "user", str(res.inserted_id), None, role, _client_ip(request))
    return {"staff": _user_public(doc)}


@api.put("/admin/staff/{sid}")
async def update_staff(sid: str, req: StaffUpdateReq, request: Request, user: dict = Depends(require_super())):
    target = await db.users.find_one({"_id": oid(sid)})
    if not target or target.get("role") not in rbac.STAFF_ROLES:
        raise HTTPException(status_code=404, detail="Gestionnaire introuvable")
    if target.get("role") == "SUPER_ADMIN":
        raise HTTPException(status_code=400, detail="Le super-administrateur ne peut pas être modifié")
    upd = {}
    bump = False
    if req.role is not None:
        r = req.role.upper()
        if r not in rbac.STAFF_ROLES or r == "SUPER_ADMIN":
            raise HTTPException(status_code=400, detail="Rôle invalide")
        upd["role"] = r; bump = True
    if req.permissions is not None:
        upd["permissions"] = {m: bool(req.permissions.get(m)) for m in rbac.MODULES}; bump = True
    if req.shop_ids is not None:
        upd["shop_ids"] = req.shop_ids
    if req.countries is not None:
        upd["countries"] = sorted({c.strip() for c in req.countries if c.strip()}); bump = True
    if req.status is not None:
        if req.status not in ("ACTIVE", "SUSPENDED", "DISABLED"):
            raise HTTPException(status_code=400, detail="Statut invalide")
        upd["status"] = req.status
        if req.status != "ACTIVE":
            bump = True
    if req.delegation is not None:
        upd["delegation"] = req.delegation; bump = True
    if req.password:
        upd["password_hash"] = hash_password(req.password); bump = True
    if not upd:
        return {"message": "Aucune modification"}
    ops = {"$set": upd}
    if bump:
        ops["$inc"] = {"token_version": 1}
    await db.users.update_one({"_id": target["_id"]}, ops)
    await audit_log(user, "UPDATE_STAFF", "user", sid, target.get("role"), upd.get("role", target.get("role")), _client_ip(request))
    fresh = await db.users.find_one({"_id": target["_id"]})
    return {"staff": _user_public(fresh)}


@api.delete("/admin/staff/{sid}")
async def delete_staff(sid: str, request: Request, user: dict = Depends(require_super())):
    if sid == user["id"]:
        raise HTTPException(status_code=400, detail="Vous ne pouvez pas désactiver votre propre compte")
    target = await db.users.find_one({"_id": oid(sid)})
    if not target or target.get("role") not in rbac.STAFF_ROLES:
        raise HTTPException(status_code=404, detail="Gestionnaire introuvable")
    if target.get("role") == "SUPER_ADMIN":
        raise HTTPException(status_code=400, detail="Le super-administrateur ne peut pas être désactivé")
    await db.users.update_one({"_id": target["_id"]}, {"$set": {"status": "DISABLED"}, "$inc": {"token_version": 1}})
    await audit_log(user, "DISABLE_STAFF", "user", sid, target.get("status"), "DISABLED", _client_ip(request))
    return {"message": "Gestionnaire désactivé"}


@api.get("/storefront/config")
async def public_storefront_config():
    settings = await get_settings()
    return {
        "homepage_images": settings.get("homepage_images") or [],
        "homepage_ads": settings.get("homepage_ads") or {
            "above_hero": False,
            "below_hero": True,
            "show_promotions": True,
            "show_popular": False,
        },
        "daily_offer_duration_hours": settings.get("daily_offer_duration_hours") or 24,
    }


@api.get("/admin/settings")
async def admin_get_settings(user: dict = Depends(require_module("settings"))):
    s = await get_settings()
    s.pop("_id", None)
    return {"settings": s, "channels": ["email", "sms", "whatsapp"]}


@api.put("/admin/settings")
async def admin_put_settings(req: SettingsReq, request: Request, user: dict = Depends(require_module("settings"))):
    upd = {}
    if req.two_factor_scope is not None:
        if req.two_factor_scope not in ("NONE", "STAFF", "CLIENT_ONLY", "MERCHANT_ONLY", "ALL"):
            raise HTTPException(status_code=400, detail="Portée 2FA invalide")
        upd["two_factor_scope"] = req.two_factor_scope
    if req.two_factor_delivery_disabled is not None:
        upd["two_factor_delivery_disabled"] = bool(req.two_factor_delivery_disabled)
    if req.two_factor_channels is not None:
        chans = [c for c in req.two_factor_channels if c in ("email", "sms", "whatsapp")]
        if not chans:
            raise HTTPException(status_code=400, detail="Au moins un canal 2FA requis")
        upd["two_factor_channels"] = chans
    if req.refund_threshold is not None:
        upd["refund_threshold"] = max(0.0, float(req.refund_threshold))
    if req.default_commission_rate is not None:
        upd["default_commission_rate"] = round(min(1.0, max(0.0, float(req.default_commission_rate))), 4)
    if req.category_commissions is not None:
        upd["category_commissions"] = {str(k): round(min(1.0, max(0.0, float(v))), 4) for k, v in req.category_commissions.items()}
    if req.default_product_quota is not None:
        upd["default_product_quota"] = max(0, int(req.default_product_quota))
    if req.default_storage_quota_mb is not None:
        upd["default_storage_quota_mb"] = max(0, int(req.default_storage_quota_mb))
    if req.fraud_basket_sigma is not None:
        upd["fraud_basket_sigma"] = max(0.0, float(req.fraud_basket_sigma))
    if req.fraud_cancel_rate is not None:
        upd["fraud_cancel_rate"] = min(1.0, max(0.0, float(req.fraud_cancel_rate)))
    if req.fraud_customer_cancels is not None:
        upd["fraud_customer_cancels"] = max(1, int(req.fraud_customer_cancels))
    if req.fraud_refund_count is not None:
        upd["fraud_refund_count"] = max(1, int(req.fraud_refund_count))
    if req.taxes_enabled is not None:
        upd["taxes_enabled"] = bool(req.taxes_enabled)
    if req.kyc_enabled is not None:
        if user.get("role") != "SUPER_ADMIN":
            raise HTTPException(status_code=403, detail="Seul le super-administrateur peut modifier l’obligation KYC.")
        upd["kyc_enabled"] = bool(req.kyc_enabled)
    if req.csv_import_enabled is not None:
        upd["csv_import_enabled"] = bool(req.csv_import_enabled)
    if req.customs_enabled is not None:
        upd["customs_enabled"] = bool(req.customs_enabled)
    if req.intl_shipping_currency is not None:
        code = req.intl_shipping_currency.strip().upper()
        try:
            known = (await fx.get_rates())["rates"]
        except Exception:
            raise HTTPException(status_code=503, detail="Taux de change indisponibles")
        if code not in known:
            raise HTTPException(status_code=400, detail="Devise non supportée par l'API de change")
        upd["intl_shipping_currency"] = code
    for k in ("intl_shipping_base", "intl_shipping_per_kg", "intl_shipping_per_km", "intl_default_weight_kg"):
        v = getattr(req, k)
        if v is not None:
            upd[k] = max(0.0, float(v))
    if req.legal_content is not None:
        clean = {}
        for k in LEGAL_KINDS:
            v = req.legal_content.get(k)
            if isinstance(v, dict):
                clean[k] = {"title": str(v.get("title", ""))[:200], "body": str(v.get("body", ""))[:20000]}
        upd["legal_content"] = clean
    if req.homepage_images is not None:
        images = [image.strip() for image in req.homepage_images if isinstance(image, str) and image.strip()]
        if len(images) > 10 or any(
            len(image) > 2048 or not image.startswith(("https://", "http://")) for image in images
        ):
            raise HTTPException(status_code=400, detail="Maximum 10 images web valides")
        upd["homepage_images"] = images
    if req.homepage_ads is not None:
        allowed = ("above_hero", "below_hero", "show_promotions", "show_popular")
        if any(key not in allowed for key in req.homepage_ads):
            raise HTTPException(status_code=400, detail="Configuration de bannière invalide")
        if any(not isinstance(value, bool) for value in req.homepage_ads.values()):
            raise HTTPException(status_code=400, detail="Les options de bannière doivent être booléennes.")
        current = await get_settings()
        existing_ads = current.get("homepage_ads") or {}
        upd["homepage_ads"] = {
            key: bool(req.homepage_ads.get(key, existing_ads.get(key, key == "below_hero" or key == "show_promotions")))
            for key in allowed
        }
    if req.daily_offer_duration_hours is not None:
        if not 24 <= req.daily_offer_duration_hours <= 336:
            raise HTTPException(status_code=400, detail="La durée des offres doit être comprise entre 24 h et 2 semaines.")
        upd["daily_offer_duration_hours"] = req.daily_offer_duration_hours
    if req.promo_email_enabled is not None:
        upd["promo_email_enabled"] = bool(req.promo_email_enabled)
    if req.promo_email_frequency_days is not None:
        if not 1 <= req.promo_email_frequency_days <= 90:
            raise HTTPException(status_code=400, detail="La fréquence doit être comprise entre 1 et 90 jours.")
        upd["promo_email_frequency_days"] = req.promo_email_frequency_days
    if req.promo_email_max_products is not None:
        if not 1 <= req.promo_email_max_products <= 12:
            raise HTTPException(status_code=400, detail="Le nombre de produits doit être compris entre 1 et 12.")
        upd["promo_email_max_products"] = req.promo_email_max_products
    await db.platform_settings.update_one({"_id": "global"}, {"$set": upd}, upsert=True)
    await audit_log(user, "UPDATE_SETTINGS", "settings", "global", None, upd, _client_ip(request))
    s = await get_settings(); s.pop("_id", None)
    return {"settings": s}


@api.get("/admin/login-journal")
async def admin_login_journal(user: dict = Depends(require_module("audit"))):
    rows = await db.login_journal.find({}).sort("created_at", -1).to_list(300)
    return {"entries": [serialize(r) for r in rows]}


@api.get("/admin/approvals")
async def admin_approvals(user: dict = Depends(require_admin_level())):
    rows = await db.approval_requests.find({}).sort("created_at", -1).to_list(300)
    return {"approvals": [serialize(r) for r in rows]}


@api.put("/admin/approvals/{aid}")
async def admin_decide_approval(aid: str, req: ApprovalDecisionReq, request: Request, user: dict = Depends(require_admin_level())):
    appr = await db.approval_requests.find_one({"id": aid})
    if not appr:
        raise HTTPException(status_code=404, detail="Demande introuvable")
    if appr["status"] != "PENDING":
        raise HTTPException(status_code=400, detail="Demande déjà traitée")
    if appr["requested_by"] == user["id"]:
        raise HTTPException(status_code=403, detail="Un second administrateur doit valider (pas le demandeur)")
    decision = req.decision.upper()
    if decision not in ("APPROVE", "REJECT"):
        raise HTTPException(status_code=400, detail="Décision invalide")
    if decision == "APPROVE":
        await _execute_approval(appr, user)
    await db.approval_requests.update_one({"id": aid}, {"$set": {
        "status": "APPROVED" if decision == "APPROVE" else "REJECTED",
        "decided_by": user["id"], "decided_at": now_iso(), "note": req.note or "",
    }})
    await audit_log(user, f"APPROVAL_{decision}", appr["kind"].lower(), appr["target_id"], None, req.note, _client_ip(request))
    return {"message": "Décision enregistrée"}


@api.delete("/admin/merchants/{user_id}")
async def request_delete_merchant(user_id: str, request: Request, user: dict = Depends(require_admin_level())):
    target = await db.users.find_one({"_id": oid(user_id)})
    profiles = (target.get("profiles") or [target.get("role")]) if target else []
    if not target or "MERCHANT" not in profiles:
        raise HTTPException(status_code=404, detail="Vendeur introuvable")
    existing = await db.approval_requests.find_one({"kind": "DELETE_MERCHANT", "target_id": user_id, "status": "PENDING"})
    if existing:
        raise HTTPException(status_code=400, detail="Une demande de suppression est déjà en attente")
    await _create_approval(user, "DELETE_MERCHANT", user_id,
                           {"name": target.get("name"), "email": target.get("email")},
                           f"Suppression du compte vendeur {target.get('email')}", request)
    return {"message": "Suppression soumise à double validation par un autre administrateur.",
            "requires_double_validation": True}


@api.put("/auth/2fa")
async def set_2fa_pref(req: TwoFAPrefReq, user: dict = Depends(get_current_user)):
    channel = req.channel if req.channel in ("email", "sms", "whatsapp") else "email"
    update = {"two_factor_enabled": bool(req.enabled), "two_factor_channel": channel}
    if user.get("role") in ("ADMIN", "SUPER_ADMIN"):
        update["two_factor_admin_opt_in"] = bool(req.enabled)
    await db.users.update_one({"_id": ObjectId(user["id"])},
                              {"$set": update})
    return {"message": "Préférences 2FA mises à jour", "two_factor_enabled": bool(req.enabled), "two_factor_channel": channel}


@api.get("/")
async def root():
    return {"message": "AfriMarket API", "status": "ok"}


@api.post("/admin/export/link")
async def create_export_link(user: dict = Depends(require_super())):
    """Mint a short-lived signed token for downloading the export archive (super-admin only)."""
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=30)
    await db.export_tokens.insert_one({
        "token": token, "created_by": user["id"], "created_at": now.isoformat(),
        "expires_at": expires.isoformat(), "downloads": 0,
    })
    # Best-effort cleanup of expired tokens
    await db.export_tokens.delete_many({"expires_at": {"$lt": now.isoformat()}})
    return {"token": token, "url": f"/api/download/export?token={token}",
            "expires_at": expires.isoformat(), "expires_in_minutes": 30}


@api.get("/download/export")
async def download_export(token: Optional[str] = None):
    from fastapi.responses import FileResponse
    if not token:
        raise HTTPException(status_code=403, detail="Lien invalide : un jeton de téléchargement sécurisé est requis.")
    rec = await db.export_tokens.find_one({"token": token})
    if not rec or rec.get("expires_at", "") < datetime.now(timezone.utc).isoformat():
        raise HTTPException(status_code=403, detail="Lien expiré ou invalide. Générez un nouveau lien depuis l'administration.")
    path = "/app/afrimarket_export.zip"
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Archive introuvable")
    await db.export_tokens.update_one({"token": token}, {"$inc": {"downloads": 1}})
    return FileResponse(path, media_type="application/zip", filename="afrimarket_export.zip")


# ---------------- Mobile customer API compatibility ----------------
@api.post("/mobile/auth/register")
async def mobile_register(req: RegisterReq, background_tasks: BackgroundTasks):
    if (req.role or "CLIENT").upper() != "CLIENT":
        raise HTTPException(status_code=400, detail="Mobile app: clients only")
    req.role = "CLIENT"
    return await register(req, background_tasks)


@api.post("/mobile/auth/login")
async def mobile_login(req: LoginReq, request: Request):
    existing = await db.users.find_one({"email": req.email.lower().strip()})
    if existing and existing.get("role") != "CLIENT":
        raise HTTPException(status_code=401, detail="E-mail ou mot de passe incorrect")
    result = await login(req, request)
    return result


@api.post("/mobile/auth/logout")
async def mobile_logout(user: dict = Depends(get_current_user)):
    if user.get("role") != "CLIENT":
        raise HTTPException(status_code=403, detail="Clients only")
    await db.users.update_one({"_id": ObjectId(user["id"])}, {"$inc": {"token_version": 1}})
    await db.login_attempts.delete_many({"email": user["email"]})
    return {"message": "Déconnecté"}


@api.get("/mobile/auth/me")
async def mobile_me(user: dict = Depends(get_current_user)):
    if user.get("role") != "CLIENT":
        raise HTTPException(status_code=403, detail="Clients only")
    return {"user": _user_public(user)}


@api.get("/mobile/products")
async def mobile_list_products(
    request: Request,
    q: Optional[str] = None,
    category: Optional[str] = None,
    user: dict = Depends(get_current_user),
):
    if user.get("role") != "CLIENT":
        raise HTTPException(status_code=403, detail="Clients only")
    return await list_products(request, q=q, category=category, for_client=True)


@api.get("/mobile/shops")
async def mobile_list_shops(
    q: Optional[str] = None,
    user: dict = Depends(get_current_user),
):
    if user.get("role") != "CLIENT":
        raise HTTPException(status_code=403, detail="Clients only")
    return await list_shops(q=q)


@api.get("/mobile/cart")
async def mobile_get_cart(user: dict = Depends(get_current_user)):
    if user.get("role") != "CLIENT":
        raise HTTPException(status_code=403, detail="Clients only")
    cart = await db.private_clients.find_one({"user_id": user["id"]})
    if not cart:
        return {"items": [], "count": 0, "total": 0}
    items = []
    for item in cart.get("items", []):
        product = await db.products.find_one({"id": item.get("product_id")})
        if product:
            quantity = item.get("quantity", 1)
            price = item.get("price", 0)
            items.append({
                "product_id": item["product_id"],
                "product_name": product.get("name"),
                "quantity": quantity,
                "price": price,
                "shop_id": product.get("shop_id"),
            })
    total = sum(float(i["price"] or 0) * int(i["quantity"] or 1) for i in items)
    return {"items": items, "count": len(items), "total": total}


# ---------------- Promotional e-mails ----------------
UNSUBSCRIBE_REASONS = {
    "TOO_FREQUENT": "Je reçois trop d'e-mails",
    "NOT_RELEVANT": "Les produits ne m'intéressent pas",
    "NEVER_SUBSCRIBED": "Je ne me suis jamais inscrit à ces e-mails",
    "NO_LONGER_USE": "Je n'utilise plus AfriMarket",
    "OTHER": "Autre motif",
}


async def _user_by_sid(sid: str):
    try:
        return await db.users.find_one({"_id": ObjectId(sid)})
    except Exception:
        return None


def _unsub_token(user_id: str) -> str:
    import hmac
    key = os.environ["JWT_SECRET"].encode()
    return hmac.new(key, f"unsubscribe:{user_id}".encode(), hashlib.sha256).hexdigest()[:40]


def _unsub_user_ok(user_id: str, token: str) -> bool:
    return bool(user_id and token) and secrets.compare_digest(_unsub_token(user_id), token)


def _promo_email_html(user: dict, products: list, base: str) -> str:
    from html import escape
    cards = []
    for p in products:
        img = p.get("image") or ""
        if img.startswith("/"):
            img = base + img
        img_tag = (f'<img src="{escape(img)}" alt="" width="160" style="display:block;margin:0 auto 8px;'
                   f'border-radius:8px">') if img.startswith("https://") else ""
        price = p.get("display_price") or p.get("price") or ""
        cards.append(
            f'<td style="padding:8px;text-align:center;vertical-align:top;width:50%">{img_tag}'
            f'<a href="{base}/products/{escape(p["id"])}" style="color:#171717;font-weight:bold;text-decoration:none">'
            f'{escape(p.get("name", ""))}</a><br><span style="color:#888">{escape(str(price))}</span></td>'
        )
    rows = "".join("<tr>" + "".join(cards[i:i + 2]) + "</tr>" for i in range(0, len(cards), 2))
    unsub = f"{base}/unsubscribe?u={user['id']}&t={_unsub_token(user['id'])}"
    return (
        '<table role="presentation" width="100%"><tr><td style="padding:24px;font-family:Arial,sans-serif;color:#171717">'
        f'<h2 style="margin:0 0 12px">Bonjour {escape(user.get("name") or "")}, nos sélections pour vous</h2>'
        f'<table role="presentation" width="100%">{rows}</table>'
        f'<p style="text-align:center;margin:20px 0"><a href="{base}/products" style="background:#171717;color:#fff;'
        f'padding:10px 20px;border-radius:20px;text-decoration:none">Voir plus de produits</a></p>'
        '<p style="font-size:12px;color:#888;margin-top:24px">Vous recevez ce message car vous avez un compte AfriMarket. '
        f'<a href="{unsub}" style="color:#888">Se désabonner</a></p>'
        '</td></tr></table>'
    )


async def _promo_products_for(user: dict, limit: int, disabled: set) -> list:
    country = user.get("country")
    shop_query = {"status": "APPROVED", "suspended": {"$ne": True}}
    if country:
        shop_query["country"] = country
    shops = await db.shops.find(shop_query, {"id": 1, "country": 1, "owner_id": 1}).to_list(5000)
    shop_ids = [sh["id"] for sh in shops if sh.get("country") not in disabled and sh.get("owner_id") != user["id"]]
    if not shop_ids:
        return []
    interest = set()
    orders = await db.orders.find({"customer_id": user["id"]}, {"items": 1}).sort("created_at", -1).to_list(20)
    ids = [it.get("product_id") for o in orders for it in (o.get("items") or []) if it.get("product_id")]
    if ids:
        for pr in await db.products.find({"id": {"$in": ids}}, {"category": 1}).to_list(200):
            if pr.get("category"):
                interest.add(pr["category"])
    base_q = {"shop_id": {"$in": shop_ids}, "status": "ACTIVE", "moderation_status": "APPROVED", "stock": {"$gt": 0}}
    picked = []
    if interest:
        picked = await db.products.find({**base_q, "category": {"$in": list(interest)}}).sort("sold", -1).to_list(limit)
    if len(picked) < limit:
        have = [x["id"] for x in picked]
        more = await db.products.find({**base_q, "id": {"$nin": have}}).sort("sold", -1).to_list(limit - len(picked))
        picked += more
    return [_public_product(x, "SIMPLE") for x in picked]


async def run_promo_emails() -> dict:
    """Sent regardless of browser cookie choices; only an unsubscribe stops it."""
    settings = await get_settings()
    stats = {"sent": 0, "skipped": 0}
    if not settings.get("promo_email_enabled", True):
        stats["last_error"] = "Envoi désactivé dans les paramètres"
        return stats
    now = datetime.now(timezone.utc)
    lease = await db.cron_runs.find_one_and_update(
        {"_id": "promo-emails", "$or": [{"lease_until": {"$exists": False}}, {"lease_until": {"$lte": now.isoformat()}}]},
        {"$set": {"lease_until": (now + timedelta(minutes=30)).isoformat()}}, upsert=False)
    if lease is None:
        try:
            await db.cron_runs.insert_one({"_id": "promo-emails", "lease_until": (now + timedelta(minutes=30)).isoformat()})
        except Exception:
            stats["last_error"] = "Un envoi est déjà en cours"
            return stats
    try:
        base = os.environ.get("FRONTEND_URL", "").rstrip("/")
        if not base.startswith("https://"):
            stats["last_error"] = "FRONTEND_URL doit commencer par https://"
            return stats
        freq = int(settings.get("promo_email_frequency_days") or 7)
        limit = int(settings.get("promo_email_max_products") or 4)
        cutoff = (now - timedelta(days=freq)).isoformat()
        disabled = set(await payapis.disabled_countries())
        users = await db.users.find({
            "role": {"$in": ["CLIENT", "MERCHANT"]},
            "status": {"$in": [None, "ACTIVE"]},
            "suspended": {"$ne": True},
            "promo_unsubscribed": {"$ne": True},
            "email": {"$exists": True, "$ne": ""},
            "$or": [{"promo_last_sent_at": {"$exists": False}}, {"promo_last_sent_at": {"$lte": cutoff}}],
        }).to_list(300)
        stats["eligible"] = len(users)
        for user in users:
            user["id"] = str(user["_id"])
            if user.get("country") in disabled:
                stats["skipped"] += 1
                continue
            try:
                products = await _promo_products_for(user, limit, disabled)
                if not products:
                    stats["skipped"] += 1
                    continue
                ok = await send_email(to=user["email"], subject="Nos sélections pour vous sur AfriMarket",
                                      html=_promo_email_html(user, products, base), country=user.get("country"))
            except Exception as exc:
                logger.exception("Promo email failed for %s", user.get("id"))
                stats["errors"] = stats.get("errors", 0) + 1
                stats["last_error"] = f"{type(exc).__name__}: {exc}"[:200]
                continue
            if ok:
                await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"promo_last_sent_at": now_iso()}})
                stats["sent"] += 1
            else:
                stats["skipped"] += 1
    except Exception as exc:
        logger.exception("Promo email run failed")
        stats["last_error"] = f"{type(exc).__name__}: {exc}"[:200]
    finally:
        await db.cron_runs.update_one({"_id": "promo-emails"}, {"$unset": {"lease_until": ""}, "$set": {"stats": stats, "at": now_iso()}})
    return stats


async def _promo_loop():
    await asyncio.sleep(120)
    while True:
        try:
            await run_promo_emails()
        except Exception:
            logger.exception("Promo email cycle failed")
        await asyncio.sleep(3600)


class UnsubscribeReq(BaseModel):
    u: str
    t: str
    reasons: List[str] = []
    reason_text: Optional[str] = ""


@api.get("/unsubscribe/info")
async def unsubscribe_info(u: str, t: str):
    if not _unsub_user_ok(u, t):
        raise HTTPException(status_code=400, detail="Lien de désabonnement invalide.")
    user = await _user_by_sid(u)
    if not user:
        raise HTTPException(status_code=404, detail="Compte introuvable.")
    email = user.get("email", "")
    name, _, domain = email.partition("@")
    return {"email": (name[:2] + "***@" + domain), "unsubscribed": bool(user.get("promo_unsubscribed")),
            "reasons": [{"code": k, "label": v} for k, v in UNSUBSCRIBE_REASONS.items()]}


@api.post("/unsubscribe")
async def unsubscribe(req: UnsubscribeReq):
    if not _unsub_user_ok(req.u, req.t):
        raise HTTPException(status_code=400, detail="Lien de désabonnement invalide.")
    user = await _user_by_sid(req.u)
    if not user:
        raise HTTPException(status_code=404, detail="Compte introuvable.")
    reasons = [r for r in req.reasons if r in UNSUBSCRIBE_REASONS]
    await db.users.update_one({"_id": ObjectId(req.u)}, {"$set": {"promo_unsubscribed": True, "promo_unsubscribed_at": now_iso()}})
    await db.promo_unsubscribes.insert_one({
        "id": new_id(), "user_id": req.u, "role": user.get("role"), "country": user.get("country"),
        "reasons": reasons, "reason_text": (req.reason_text or "")[:500], "created_at": now_iso()})
    return {"message": "Vous êtes désabonné des e-mails publicitaires."}


@api.post("/unsubscribe/resubscribe")
async def resubscribe(req: UnsubscribeReq):
    if not _unsub_user_ok(req.u, req.t):
        raise HTTPException(status_code=400, detail="Lien de désabonnement invalide.")
    await db.users.update_one({"_id": ObjectId(req.u)}, {"$set": {"promo_unsubscribed": False}})
    return {"message": "Vous êtes de nouveau abonné."}


@api.get("/admin/promo-emails/stats")
async def promo_email_stats(user: dict = Depends(require_module("settings"))):
    rows = await db.promo_unsubscribes.find({}).sort("created_at", -1).to_list(500)
    counts = {}
    for r in rows:
        for code in r.get("reasons", []):
            counts[code] = counts.get(code, 0) + 1
    others = [{"text": r["reason_text"], "at": r["created_at"], "country": r.get("country")}
              for r in rows if r.get("reason_text")][:30]
    return {
        "unsubscribed": await db.users.count_documents({"promo_unsubscribed": True}),
        "subscribed": await db.users.count_documents({"role": {"$in": ["CLIENT", "MERCHANT"]}, "promo_unsubscribed": {"$ne": True}}),
        "reasons": [{"code": k, "label": v, "count": counts.get(k, 0)} for k, v in UNSUBSCRIBE_REASONS.items()],
        "texts": others,
        "last_run": await db.cron_runs.find_one({"_id": "promo-emails"}, {"_id": 0, "stats": 1, "at": 1}),
    }


@api.post("/admin/promo-emails/run")
async def promo_email_run(background_tasks: BackgroundTasks, user: dict = Depends(require_module("settings"))):
    background_tasks.add_task(run_promo_emails)
    return {"message": "Envoi lancé"}


app.include_router(api)
app.include_router(logistics.router)
app.include_router(messaging.router)
app.include_router(payapis.router)
app.include_router(accounts.router)
app.include_router(categories.router)
app.include_router(sourcing_points.router)
app.include_router(sourcing_offers.router)
app.include_router(pricing_admin.router)
app.include_router(fx_sync.router)
app.include_router(sourcing_search.router)
app.include_router(sourcing_orders.router)
app.include_router(sourcing_cancellation.router)
app.include_router(sourcing_admin.router)
app.include_router(wallet_topup.router)
app.include_router(ui_prefs.router)
app.include_router(rbac_ext.router)
app.include_router(totp.router)
app.include_router(geo.router)
app.include_router(sms_relay.router)
import live
import live_cast
import live_auto
import live_auto_engine
app.include_router(live.router)
app.include_router(live_cast.router)
app.include_router(live_auto.router)
app.include_router(live_auto_engine.router)
app.add_middleware(
    CORSMiddleware,
    allow_credentials=False,
    allow_origins=hardening.cors_origins(),
    allow_methods=["*"],
    allow_headers=["*"],
)

hardening.install(app)


@app.on_event("startup")
async def startup():
    await sourcing_points.setup_sourcing()
    await sourcing_offers.setup_offers()
    await pricing_admin.setup_pricing()
    await sourcing_search.setup_sourcing_search()
    await sourcing_orders.setup_sourcing_orders()
    await sourcing_admin.setup_sourcing_admin()
    await wallet_topup.setup_topups()
    asyncio.create_task(fx_sync.fx_sync_loop(int(os.environ.get("FX_SYNC_INTERVAL_S", "3600"))))
    asyncio.create_task(sourcing_admin.reconcile_loop(int(os.environ.get("RECONCILE_INTERVAL_S", "3600"))))
    await geo.setup_geo()
    await live.setup_live()
    await live_cast.setup_cast()
    await live_auto.setup_auto()
    await live_auto_engine.setup_engine()
    asyncio.create_task(_promo_loop())
    await db.users.create_index("email", unique=True)
    await db.password_reset_tokens.create_index("expires_at", expireAfterSeconds=0)
    try:
        await db.password_reset_tokens.create_index("token_hash", unique=True)
    except Exception:
        pass
    await db.login_attempts.create_index("identifier")
    await db.login_attempts.create_index("email")
    await db.password_reset_requests.create_index("email")
    await db.password_reset_requests.create_index("created_at", expireAfterSeconds=900)
    await db.products.create_index("shop_id")
    await db.orders.create_index("shop_id")
    await db.orders.create_index("customer_id")
    await db.wallet_transactions.create_index("user_id")
    await db.otp_challenges.create_index("id")
    await db.login_journal.create_index("created_at")
    await db.approval_requests.create_index("status")
    await db.product_reports.create_index("product_id")
    await db.payouts.create_index("merchant_id")
    await db.carriers.create_index("id")
    try:
        storage.init_storage()
        logger.info("Object storage initialized")
    except Exception as e:
        logger.error(f"Storage init failed: {e}")
    if await db.carriers.count_documents({}) == 0:
        defaults = [
            {"name": "Colissimo", "code": "COLISSIMO", "delay_days": 4},
            {"name": "Chronopost", "code": "CHRONO", "delay_days": 2},
            {"name": "UPS", "code": "UPS", "delay_days": 3},
            {"name": "DHL", "code": "DHL", "delay_days": 3},
            {"name": "Livraison locale", "code": "LOCAL", "delay_days": 2},
        ]
        for d in defaults:
            await db.carriers.insert_one({"id": new_id(), "tracking_url": "", "active": True,
                                          "suspended": False, "created_at": now_iso(), **d})
    await seed_module.seed(db)
    await db.products.update_many({"moderation_status": {"$exists": False}},
                                  {"$set": {"moderation_status": "APPROVED", "moderation_reason": "", "flagged": False}})
    logger.info("Startup complete")


@app.on_event("shutdown")
async def shutdown():
    client.close()
