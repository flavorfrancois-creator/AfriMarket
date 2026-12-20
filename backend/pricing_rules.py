"""Pure pricing rules (D4): travel fees, operation fees, risk-zone matching and currency conversion.

No I/O here: callers pass the pricing configuration, the zones and the route segments, and the result keeps
a full breakdown so that it can be stored as a financial snapshot.
"""
import copy
import math
import re
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from geo_rules import haversine_m

RISK_LEVELS = ("LOW", "MEDIUM", "HIGH", "EXTREME")
ZONE_SHAPES = ("POLYGON", "CIRCLE", "POLYLINE")
ZONE_KINDS = ("ZONE", "DISTRICT", "ROAD", "JUNCTION")
SEGMENT_KINDS = ("SUPPLY", "DELIVERY")
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
SAMPLE_STEP_M = 100


def money(value) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _num(value, label, minimum=0.0, required=True):
    if value is None:
        if required:
            raise ValueError(f"{label} est obligatoire.")
        return None
    v = float(value)
    if not math.isfinite(v) or v < minimum:
        raise ValueError(f"{label} est invalide.")
    return v


# ---------------- configuration ----------------
def validate_config(raw: dict) -> dict:
    """Return a clean pricing configuration or raise ValueError."""
    country = (raw.get("country") or "").strip()
    currency = (raw.get("currency") or "").strip().upper()
    if not country or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("Pays et devise (code à 3 lettres) obligatoires.")
    cfg = {"country": country, "currency": currency,
           "base_km_rate": _num(raw.get("base_km_rate"), "Le tarif kilométrique"),
           "utc_offset_min": int(raw.get("utc_offset_min") or 0)}
    if abs(cfg["utc_offset_min"]) > 14 * 60:
        raise ValueError("Décalage horaire invalide.")

    periods = []
    for p in raw.get("time_periods") or []:
        if not (_HHMM.match(str(p.get("start", ""))) and _HHMM.match(str(p.get("end", "")))):
            raise ValueError("Les périodes horaires doivent être au format HH:MM.")
        if p["start"] == p["end"]:
            raise ValueError("Une période horaire ne peut pas être vide.")
        periods.append({"name": str(p.get("name") or "").strip() or "Période", "start": p["start"], "end": p["end"],
                        "coef": _num(p.get("coef"), "Le coefficient horaire", 0.01)})
    cfg["time_periods"] = periods
    cfg["time_default_coef"] = _num(raw.get("time_default_coef", 1.0), "Le coefficient horaire par défaut", 0.01)

    risk = {lvl: _num((raw.get("risk_coefs") or {}).get(lvl, 1.0), f"Le coefficient de risque {lvl}", 0.01) for lvl in RISK_LEVELS}
    cfg["risk_coefs"] = risk

    for key, unit in (("weight_bands", "max_kg"), ("volume_bands", "max_m3")):
        bands = sorted(({unit: _num(b.get(unit), "Le seuil"), "coef": _num(b.get("coef"), "Le coefficient", 0.01)}
                        for b in raw.get(key) or []), key=lambda b: b[unit])
        if len({b[unit] for b in bands}) != len(bands):
            raise ValueError("Seuils en double dans les tranches de poids ou de volume.")
        cfg[key] = bands
    cfg["default_load_coef"] = _num(raw.get("default_load_coef", 1.0), "Le coefficient de charge par défaut", 0.01)

    op = raw.get("operation") or {}
    cfg["operation"] = {"pct": _num(op.get("pct", 0), "Le pourcentage d'opération"), "fixed": _num(op.get("fixed", 0), "La marge fixe"),
                        "min": _num(op.get("min"), "Le minimum", required=False), "max": _num(op.get("max"), "Le maximum", required=False)}
    if cfg["operation"]["pct"] > 100:
        raise ValueError("Le pourcentage d'opération ne peut pas dépasser 100.")
    mn, mx = cfg["operation"]["min"], cfg["operation"]["max"]
    if mn is not None and mx is not None and mn > mx:
        raise ValueError("Le minimum d'opération dépasse le maximum.")

    canc = raw.get("cancellation") or {}
    cfg["cancellation"] = {"delivery_fee_pct": _num(canc.get("delivery_fee_pct", 0), "Le pourcentage de pénalité"),
                           "keep_operation_fee": bool(canc.get("keep_operation_fee", True))}
    if cfg["cancellation"]["delivery_fee_pct"] > 100:
        raise ValueError("Le pourcentage de pénalité ne peut pas dépasser 100.")
    cfg["import_fee_pct"] = _num(raw.get("import_fee_pct", 0), "Les frais d'importation")
    return cfg


def snapshot_config(cfg: dict) -> dict:
    """Frozen copy stored on an order so later tariff changes never alter it retroactively."""
    snap = copy.deepcopy({k: v for k, v in cfg.items() if k != "_id"})
    snap["config_id"] = cfg.get("id")
    snap["frozen_at"] = datetime.now(timezone.utc).isoformat()
    return snap


# ---------------- time ----------------
def _minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def time_coefficient(cfg: dict, when_utc: datetime) -> tuple:
    local = when_utc.astimezone(timezone.utc) + timedelta(minutes=cfg.get("utc_offset_min", 0))
    now = local.hour * 60 + local.minute
    for p in cfg["time_periods"]:
        s, e = _minutes(p["start"]), _minutes(p["end"])
        inside = s <= now < e if s < e else (now >= s or now < e)  # periods may wrap past midnight
        if inside:
            return p["coef"], p["name"]
    return cfg["time_default_coef"], "Défaut"


# ---------------- load ----------------
def _band_coef(bands: list, key: str, value: float, fallback: float) -> float:
    for b in bands:
        if value <= b[key]:
            return b["coef"]
    return bands[-1]["coef"] if bands else fallback


def load_coefficient(cfg: dict, items: list) -> dict:
    """Weight x volume coefficient for the whole load. Items without any measure fall back to the default."""
    weight = volume = 0.0
    unknown = known = 0
    for it in items or []:
        qty = max(float(it.get("qty") or 1), 0)
        w = it.get("weight_kg")
        dims = [it.get("length_cm"), it.get("width_cm"), it.get("height_cm")]
        has_dims = all(dims)
        if not w and not has_dims:
            unknown += 1
            continue
        known += 1
        weight += (w or 0) * qty
        if has_dims:
            volume += dims[0] * dims[1] * dims[2] / 1_000_000 * qty
    default = cfg["default_load_coef"]
    if not known:
        return {"coef": default, "weight_kg": None, "volume_m3": None, "defaulted": True}
    wc = _band_coef(cfg["weight_bands"], "max_kg", weight, 1.0) if weight else 1.0
    vc = _band_coef(cfg["volume_bands"], "max_m3", volume, 1.0) if volume else 1.0
    coef = wc * vc
    if unknown:
        coef = max(coef, default)
    return {"coef": round(coef, 4), "weight_kg": round(weight, 3) or None, "volume_m3": round(volume, 6) or None,
            "defaulted": bool(unknown)}


# ---------------- risk zones ----------------
def _in_polygon(lat: float, lon: float, poly: list) -> bool:
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        yi, xi, yj, xj = poly[i][0], poly[i][1], poly[j][0], poly[j][1]
        if (xi > lon) != (xj > lon) and lat < (yj - yi) * (lon - xi) / (xj - xi) + yi:
            inside = not inside
        j = i
    return inside


def _dist_to_polyline_m(lat: float, lon: float, line: list) -> float:
    best = float("inf")
    for a, b in zip(line, line[1:]):
        for t in range(0, 11):
            f = t / 10
            best = min(best, haversine_m(lat, lon, a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f))
    if len(line) == 1:
        best = haversine_m(lat, lon, line[0][0], line[0][1])
    return best


def point_in_zone(lat: float, lon: float, zone: dict) -> bool:
    shape = zone["shape"]
    if shape == "POLYGON":
        return _in_polygon(lat, lon, zone["points"])
    if shape == "CIRCLE":
        c = zone["points"][0]
        return haversine_m(lat, lon, c[0], c[1]) <= zone["radius_m"]
    return _dist_to_polyline_m(lat, lon, zone["points"]) <= zone["radius_m"]  # POLYLINE: radius = half road width


def zone_active_at(zone: dict, when_utc: datetime, offset_min: int = 0) -> bool:
    if not zone.get("active", True):
        return False
    periods = zone.get("periods") or []
    if not periods:
        return True
    local = when_utc + timedelta(minutes=offset_min)
    now = local.hour * 60 + local.minute
    for p in periods:
        s, e = _minutes(p["start"]), _minutes(p["end"])
        if (s <= now < e) if s < e else (now >= s or now < e):
            return True
    return False


def densify(geometry: list, step_m: int = SAMPLE_STEP_M) -> list:
    """Points along a path at most `step_m` apart, so thin zones are not skipped between vertices."""
    out = []
    for a, b in zip(geometry, geometry[1:]):
        n = max(1, int(haversine_m(a[0], a[1], b[0], b[1]) // step_m))
        out.extend([a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n] for i in range(n))
    if geometry:
        out.append(list(geometry[-1]))
    return out


def segment_risk(cfg: dict, zones: list, geometry: list, when_utc: datetime) -> dict:
    """Highest-coefficient active zone crossed by the path (zones are not multiplied together)."""
    live = [z for z in zones if zone_active_at(z, when_utc, cfg.get("utc_offset_min", 0))]
    hits = []
    pts = densify(geometry)
    for z in live:
        if any(point_in_zone(p[0], p[1], z) for p in pts):
            hits.append(z)
    if not hits:
        return {"coef": 1.0, "level": None, "zones": []}
    worst = max(hits, key=lambda z: (cfg["risk_coefs"].get(z["level"], 1.0) if not z.get("coef") else z["coef"]))
    coef = worst.get("coef") or cfg["risk_coefs"].get(worst["level"], 1.0)
    return {"coef": coef, "level": worst["level"], "zones": [{"id": z.get("id"), "name": z["name"], "level": z["level"]} for z in hits]}


# ---------------- fees ----------------
def travel_fee(km: float, base_rate: float, time_coef: float, risk_coef: float, load_coef: float) -> float:
    """Distance x base rate x time coefficient x risk coefficient x load coefficient."""
    return money(Decimal(str(km)) * Decimal(str(base_rate)) * Decimal(str(time_coef)) * Decimal(str(risk_coef)) * Decimal(str(load_coef)))


def operation_fee(cfg: dict, eligible_amount: float) -> dict:
    op = cfg["operation"]
    raw = Decimal(str(eligible_amount)) * Decimal(str(op["pct"])) / 100 + Decimal(str(op["fixed"]))
    fee = raw
    if op.get("min") is not None:
        fee = max(fee, Decimal(str(op["min"])))
    if op.get("max") is not None:
        fee = min(fee, Decimal(str(op["max"])))
    if eligible_amount <= 0:
        fee = Decimal(0)
    return {"eligible_amount": money(eligible_amount), "pct": op["pct"], "fixed": op["fixed"], "unclamped": money(raw), "fee": money(fee)}


def _seg_key(s: dict) -> tuple:
    a, b = s["from"], s["to"]
    return tuple(sorted(((round(a[0], 5), round(a[1], 5)), (round(b[0], 5), round(b[1], 5)))))


def quote_delivery(cfg: dict, segments: list, when_utc: datetime, items: list, zones: list,
                   eligible_amount: float = 0.0, imported_amount: float = 0.0) -> dict:
    """Full fee breakdown. Each segment needs from/to, km, duration_min, geometry and kind (SUPPLY/DELIVERY).

    A segment already present (same endpoints, either direction) is billed once.
    """
    time_coef, period = time_coefficient(cfg, when_utc)
    load = load_coefficient(cfg, items)
    seen, lines = set(), []
    totals = {"SUPPLY": 0.0, "DELIVERY": 0.0}
    km_total = duration = 0.0
    for s in segments:
        kind = s.get("kind", "DELIVERY")
        if kind not in SEGMENT_KINDS:
            raise ValueError("Type de segment invalide.")
        key = _seg_key(s)
        if key in seen:
            lines.append({**{k: s[k] for k in ("from", "to", "km")}, "kind": kind, "fee": 0.0, "duplicate": True})
            continue
        seen.add(key)
        risk = segment_risk(cfg, zones, s.get("geometry") or [s["from"], s["to"]], when_utc)
        fee = travel_fee(s["km"], cfg["base_km_rate"], time_coef, risk["coef"], load["coef"])
        totals[kind] = money(Decimal(str(totals[kind])) + Decimal(str(fee)))
        km_total += s["km"]
        duration += s.get("duration_min", 0)
        lines.append({"from": s["from"], "to": s["to"], "km": s["km"], "kind": kind, "risk_coef": risk["coef"],
                      "risk_level": risk["level"], "risk_zones": risk["zones"], "fee": fee, "duplicate": False,
                      "geometry": s.get("geometry") or [s["from"], s["to"]]})
    op = operation_fee(cfg, eligible_amount)
    imp = money(Decimal(str(imported_amount)) * Decimal(str(cfg["import_fee_pct"])) / 100)
    delivery_fees = money(Decimal(str(totals["SUPPLY"])) + Decimal(str(totals["DELIVERY"])))
    return {
        "currency": cfg["currency"], "supply_travel_fee": totals["SUPPLY"], "delivery_travel_fee": totals["DELIVERY"],
        "delivery_fees": delivery_fees, "operation": op, "import_fee": imp,
        "total_fees": money(Decimal(str(delivery_fees)) + Decimal(str(op["fee"])) + Decimal(str(imp))),
        "time": {"coef": time_coef, "period": period}, "load": load, "km_total": round(km_total, 3),
        "duration_min": round(duration, 1), "segments": lines,
    }


# ---------------- currency ----------------
def convert(amount: float, src: str, dst: str, rate_doc: Optional[dict]) -> dict:
    """Convert with an explicit stored rate; never guess. The rate doc is {base, quote, rate, source, as_of}."""
    src, dst = src.upper(), dst.upper()
    if src == dst:
        return {"amount": money(amount), "rate": 1.0, "source": None, "as_of": None}
    if not rate_doc or rate_doc["rate"] <= 0:
        raise ValueError(f"Aucun taux de change enregistré pour {src} → {dst}.")
    if (rate_doc["base"], rate_doc["quote"]) == (src, dst):
        rate = rate_doc["rate"]
    elif (rate_doc["base"], rate_doc["quote"]) == (dst, src):
        rate = 1 / rate_doc["rate"]
    else:
        raise ValueError("Le taux de change ne correspond pas aux devises demandées.")
    return {"amount": money(Decimal(str(amount)) * Decimal(str(rate))), "rate": rate,
            "source": rate_doc.get("source"), "as_of": rate_doc.get("as_of")}
