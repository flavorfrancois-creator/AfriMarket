"""Pure rules matching a supplier offer to a catalogue product (no I/O).

Similar names are never enough: a conflicting size or brand makes two items INCOMPATIBLE, and every
suggestion must still be confirmed by a person.
"""
import re
from typing import Optional

from geo_rules import norm_text

# Size units grouped by family and converted to a base unit (kg, l).
_UNITS = {
    "kg": ("mass", 1.0), "kilo": ("mass", 1.0), "kilos": ("mass", 1.0), "kilogramme": ("mass", 1.0),
    "kilogrammes": ("mass", 1.0), "g": ("mass", 0.001), "gr": ("mass", 0.001), "gramme": ("mass", 0.001),
    "grammes": ("mass", 0.001),
    "l": ("vol", 1.0), "litre": ("vol", 1.0), "litres": ("vol", 1.0), "cl": ("vol", 0.01), "ml": ("vol", 0.001),
}
FORMAT_WORDS = {"sac": "sac", "sacs": "sac", "carton": "carton", "cartons": "carton", "paquet": "paquet",
                "paquets": "paquet", "bouteille": "bouteille", "bouteilles": "bouteille", "bidon": "bidon",
                "bidons": "bidon", "boite": "boite", "boites": "boite", "pack": "pack", "lot": "lot", "sachet": "sachet",
                "sachets": "sachet"}
STOPWORDS = {"de", "du", "des", "la", "le", "les", "d", "l", "en", "et", "a", "au", "aux", "un", "une", "x"}
SIZE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*([a-z]+)")
TOLERANCE = 0.02


def parse_size(text: str) -> Optional[tuple]:
    """First '<number> <unit>' found, as (family, quantity in base unit)."""
    for num, unit in SIZE_RE.findall(norm_text(text).replace(",", ".")):
        if unit in _UNITS:
            family, factor = _UNITS[unit]
            return family, round(float(num) * factor, 6)
    return None


def _name_tokens(text: str) -> set:
    out = set()
    for tok in norm_text(text).split():
        if tok in STOPWORDS or tok in FORMAT_WORDS or tok.isdigit():
            continue
        if tok in _UNITS:
            continue
        out.add(tok[:-1] if len(tok) > 3 and tok.endswith("s") else tok)
    return out


def _format_of(text: str) -> Optional[str]:
    for tok in norm_text(text).split():
        if tok in FORMAT_WORDS:
            return FORMAT_WORDS[tok]
    return None


def _brand(item: dict) -> str:
    attrs = item.get("attributes") or {}
    return norm_text(item.get("brand") or attrs.get("brand") or attrs.get("marque") or "")


def _close(a: Optional[float], b: Optional[float]) -> Optional[bool]:
    if not a or not b:
        return None
    return abs(a - b) / max(a, b) <= TOLERANCE


def _dims(item: dict) -> Optional[list]:
    d = [item.get("length_cm"), item.get("width_cm"), item.get("height_cm")]
    return sorted(d) if all(d) else None


def level_for(score: float, conflicts: list) -> str:
    if conflicts:
        return "INCOMPATIBLE"
    return "HIGH" if score >= 0.8 else "MEDIUM" if score >= 0.55 else "LOW"


def score_match(offer: dict, product: dict) -> dict:
    """Compare two items. Returns score (0-1), level, matched criteria and conflicts."""
    reasons, conflicts = [], []
    weights = {}

    a, b = _name_tokens(offer.get("label", "")), _name_tokens(product.get("name", ""))
    jac = len(a & b) / len(a | b) if (a | b) else 0.0
    weights["name"] = (0.40, jac)
    if jac:
        reasons.append(f"nom: {round(jac * 100)} % de mots communs")

    ba, bb = _brand(offer), _brand(product)
    if ba and bb:
        if ba == bb:
            weights["brand"] = (0.20, 1.0); reasons.append("même marque")
        else:
            weights["brand"] = (0.20, 0.0); conflicts.append("marques différentes")

    ca, cb = norm_text(offer.get("category")), norm_text(product.get("category"))
    if ca and cb:
        weights["category"] = (0.10, 1.0 if ca == cb else 0.0)
        if ca == cb:
            reasons.append("même catégorie")

    sa = parse_size(offer.get("label", "")) or (("mass", offer["weight_kg"]) if offer.get("weight_kg") else None)
    sb = parse_size(product.get("name", "")) or (("mass", product["weight_kg"]) if product.get("weight_kg") else None)
    if sa and sb:
        if sa[0] == sb[0] and _close(sa[1], sb[1]):
            weights["size"] = (0.20, 1.0); reasons.append("même format/contenance")
        else:
            weights["size"] = (0.20, 0.0); conflicts.append("formats ou poids différents")

    fa, fb = _format_of(offer.get("label", "")), _format_of(product.get("name", ""))
    if fa and fb:
        weights["format"] = (0.05, 1.0 if fa == fb else 0.0)
        if fa == fb:
            reasons.append(f"même conditionnement ({fa})")

    da, db_ = _dims(offer), _dims(product)
    if da and db_:
        same = all(_close(x, y) for x, y in zip(da, db_))
        weights["dims"] = (0.05, 1.0 if same else 0.0)
        if same:
            reasons.append("mêmes dimensions")
        else:
            conflicts.append("dimensions différentes")

    # Criteria that cannot be compared are left out instead of counting as a mismatch.
    total_w = sum(w for w, _ in weights.values())
    score = sum(w * v for w, v in weights.values()) / total_w if total_w else 0.0
    # Fewer than two comparable criteria cannot justify a high score.
    if len(weights) < 2:
        score = min(score, 0.5)
    if conflicts:
        score = min(score, 0.3)
    score = round(score, 3)
    return {"score": score, "level": level_for(score, conflicts), "reasons": reasons, "conflicts": conflicts,
            "auto_confirmable": False}
