"""Multi-shop sourcing optimizer (D5). Pure: no I/O, distances come from a callable.

Search stage uses cheap distance estimates and prunes candidates; the caller refines the best few
solutions with real road routes and the full pricing engine.
"""
import itertools
from typing import Callable, Optional

from geo_rules import haversine_m

DETOUR = 1.4  # straight-line to road estimate, only used to rank candidates before real routing
SPEED_KMH = 30.0
EXHAUSTIVE_MAX_POINTS = 12


def estimate_km(a: tuple, b: tuple) -> float:
    return haversine_m(a[0], a[1], b[0], b[1]) / 1000 * DETOUR


def _eligible(items: list, offers: list) -> dict:
    """item_id -> offers that are available and cover the full quantity (unknown stock counts, flagged by caller)."""
    qty = {i["id"]: i["qty"] for i in items}
    out = {i["id"]: [] for i in items}
    for o in offers:
        if o["item_id"] not in qty or not o.get("available", True):
            continue
        stock = o.get("qty_available")
        if stock is None or stock >= qty[o["item_id"]]:
            out[o["item_id"]].append(o)
    return out


def _best_route(stops: list, points: dict, start, end, km: Callable) -> tuple:
    """Cheapest visiting order of a few stops (brute force, <= 6 stops) from `start` (optional) to `end`."""
    best = None
    for perm in itertools.permutations(stops):
        path = ([start] if start else []) + [points[s] for s in perm] + [end]
        total = sum(km(a, b) for a, b in zip(path, path[1:]))
        if best is None or total < best[0]:
            best = (total, list(perm))
    return best


def _assign(items: list, eligible: dict, chosen: set, points: dict, end, km: Callable) -> Optional[dict]:
    """Cheapest offer per item among the chosen sale points; None if one item cannot be covered."""
    pick = {}
    for it in items:
        cands = [o for o in eligible[it["id"]] if o["sale_point_id"] in chosen]
        if not cands:
            return None
        pick[it["id"]] = min(cands, key=lambda o: (o["unit_price"] * it["qty"], km(points[o["sale_point_id"]], end)))
    return pick


def _build(items, pick, points, start, end, km, params) -> dict:
    used = {o["sale_point_id"] for o in pick.values()}
    dist, order = _best_route(sorted(used), points, start, end, km)
    goods = round(sum(pick[i["id"]]["unit_price"] * i["qty"] for i in items), 2)
    minutes = dist / SPEED_KMH * 60
    travel = dist * params["cost_per_km"]
    total = goods + travel + params["stop_penalty"] * len(used) + params["time_cost_per_min"] * minutes
    return {
        "stops": [{"sale_point_id": sp, "items": [
            {"item_id": i["id"], "offer_id": pick[i["id"]]["id"], "qty": i["qty"], "unit_price": pick[i["id"]]["unit_price"],
             "line_total": round(pick[i["id"]]["unit_price"] * i["qty"], 2)}
            for i in items if pick[i["id"]]["sale_point_id"] == sp]} for sp in order],
        "goods_total": goods, "km_total": round(dist, 2), "duration_min": round(minutes, 1),
        "travel_cost_est": round(travel, 2), "total_est": round(total, 2),
    }


def _candidate_points(items, eligible, points, end, k) -> list:
    stats = {}
    for it in items:
        for o in eligible[it["id"]]:
            s = stats.setdefault(o["sale_point_id"], {"covers": 0, "cost": 0.0})
            s["covers"] += 1
            s["cost"] += o["unit_price"] * it["qty"]
    ranked = sorted(stats, key=lambda p: (-stats[p]["covers"], stats[p]["cost"], estimate_km(points[p], end)))
    chosen = ranked[:k]
    # Every item keeps its cheapest and its nearest source in the pool, whatever the ranking says.
    for it in items:
        offs = eligible[it["id"]]
        for o in (min(offs, key=lambda o: o["unit_price"]), min(offs, key=lambda o: estimate_km(points[o["sale_point_id"]], end))):
            if o["sale_point_id"] not in chosen:
                chosen.append(o["sale_point_id"])
    return chosen


def _greedy(items, eligible, points, end, max_points=6) -> Optional[set]:
    """Set cover: repeatedly take the sale point covering most uncovered items (cheaper, then nearer, on ties)."""
    uncovered = {i["id"] for i in items}
    qty = {i["id"]: i["qty"] for i in items}
    chosen = set()
    while uncovered and len(chosen) < max_points:
        score = {}
        for iid in uncovered:
            for o in eligible[iid]:
                s = score.setdefault(o["sale_point_id"], [0, 0.0])
                s[0] += 1
                s[1] += o["unit_price"] * qty[iid]
        if not score:
            return None
        best = min(score, key=lambda p: (-score[p][0], score[p][1], estimate_km(points[p], end)))
        chosen.add(best)
        uncovered -= {iid for iid in uncovered if any(o["sale_point_id"] == best for o in eligible[iid])}
    return chosen if not uncovered else None


def optimize(items: list, offers: list, points: dict, end: tuple, start: Optional[tuple] = None,
             cost_per_km: float = 0.0, max_stops: int = 3, top_n: int = 5, k_points: int = 8,
             stop_penalty: float = 0.0, time_cost_per_min: float = 0.0, km: Callable = estimate_km) -> dict:
    """Return ranked sourcing solutions. Never picks the cheapest or nearest shop per item on its own:
    every solution is a full assignment whose total includes goods, travel, stops and time."""
    params = {"cost_per_km": cost_per_km, "stop_penalty": stop_penalty, "time_cost_per_min": time_cost_per_min}
    eligible = _eligible(items, offers)
    missing = [i["id"] for i in items if not eligible[i["id"]]]
    todo = [i for i in items if eligible[i["id"]]]
    if not todo:
        return {"solutions": [], "missing_items": missing, "partial": False, "evaluated": 0}

    cands = _candidate_points(todo, eligible, points, end, k_points)
    seen, sols = set(), []

    def add(chosen: set):
        pick = _assign(todo, eligible, chosen, points, end, km)
        if not pick:
            return
        if {o["sale_point_id"] for o in pick.values()} != set(chosen):
            return  # a stop that supplies nothing is wasted: the smaller subset covers this case
        sig = tuple(sorted((i, o["id"]) for i, o in pick.items()))
        if sig in seen:
            return
        seen.add(sig)
        sols.append(_build(todo, pick, points, start, end, km, params))

    evaluated = 0
    if len(cands) <= EXHAUSTIVE_MAX_POINTS:
        for size in range(1, min(max_stops, len(cands)) + 1):
            for subset in itertools.combinations(cands, size):
                evaluated += 1
                add(set(subset))
    g = _greedy(todo, eligible, points, end)
    if g:
        add(g)
    if not sols:
        return {"solutions": [], "missing_items": missing, "partial": bool(missing), "evaluated": evaluated}

    sols.sort(key=lambda s: (s["total_est"], len(s["stops"]), s["km_total"]))
    for s in sols:
        s["tags"] = []
    cheapest = min(sols, key=lambda s: s["goods_total"])
    shortest = min(sols, key=lambda s: s["km_total"])
    fewest = min(sols, key=lambda s: (len(s["stops"]), s["total_est"]))
    sols[0]["tags"].append("BEST_OVERALL")
    cheapest["tags"].append("CHEAPEST_GOODS")
    shortest["tags"].append("SHORTEST_ROUTE")
    fewest["tags"].append("FEWEST_STOPS")
    top = sols[:top_n]
    for extra in (cheapest, shortest, fewest):  # keep the tagged alternatives visible even when ranked lower
        if extra not in top:
            top.append(extra)
    for rank, s in enumerate(top, 1):
        s["rank"] = rank
    return {"solutions": top, "missing_items": missing, "partial": bool(missing), "evaluated": evaluated}
