"""Deterministic money logic. A model may describe evidence but can never set a dollar amount."""
import math, re
from collections import defaultdict

def ceiling(limit_rows, as_of):
    """Current ad-level ceiling: newest effective signed record; drafts and future windows are ignored."""
    live = [l for l in limit_rows if l["effective_on"] <= as_of
            and not re.match(r"(?i)(earlier provisional|provisional|next |signed indivisible|signed account finance)", l["reason"])]
    if not live:
        return None, None
    newest = max((l["effective_on"], l["reported_on"]) for l in live)
    best = min((l for l in live if (l["effective_on"], l["reported_on"]) == newest and l["max_spend_usd"] is not None),
               key=lambda l: l["max_spend_usd"], default=None)
    return (best["max_spend_usd"], best["limit_id"]) if best else (None, None)

def evidence(store, req):
    """One record per (ad, scope) in this case, pooled over its deliveries."""
    as_of, out = req["as_of"], []
    for s in store.scopes(req["case_id"]):
        by_ad = defaultdict(list)
        for d in store.deliveries(s["scope_id"], as_of):
            by_ad[d["ad_id"]].append(d)
        for ad_id, ds in sorted(by_ad.items()):
            spend = count = num = den = 0
            used, o_ids, s_ids, pending, due = [], [], [], False, None
            for d in ds:
                o = store.outcome(d["delivery_id"], req["success_event"], as_of)
                if not o or o["count"] is None:
                    continue
                used.append(d); o_ids.append(o["report_id"])
                spend += d["spend_usd"]; count += o["count"]
                q = store.secondary(d["delivery_id"], req["secondary_metric"], as_of)
                if q and q["numerator"] is not None:
                    num += q["numerator"]; den += q["denominator"]; s_ids.append(q["report_id"])
                else:
                    pending = True
                    if q:
                        s_ids.append(q["report_id"]); due = q["settles_on"]
            if not used:
                continue
            rate = None if pending or not den else 100 * num / den
            limit = float(req["secondary_limit_pct"])
            meets = None if rate is None else (rate <= limit + 1e-9 if req["secondary_operator"] == "<=" else rate >= limit - 1e-9)
            cap, cap_id = ceiling(store.limits(s["scope_id"], ad_id, as_of), as_of)
            out.append({"ad": ad_id, "scope": s["scope_id"], "s": s, "spend": spend, "count": count,
                        "num": num, "den": den, "rate": rate, "meets": meets, "pending": pending, "due": due,
                        "ad_cap": cap, "cap_id": cap_id, "deliveries": used, "o_ids": o_ids, "s_ids": s_ids})
    return out

def unit_value(req, row, store):
    """Contribution per qualifying unit, from the request text or a signed finance term."""
    for l in reversed(store.limits(row["scope"], row["ad"], req["as_of"])):
        m = re.search(r"Contribution is \$([\d.]+) per qualifying order", l["reason"])
        if m and l["reason"].startswith("Signed account finance"):
            return float(m[1])
    m = re.search(r"\$([\d.]+) per qualifying unit for " + row["ad"], req["question"])
    if m:
        return float(m[1])
    return float(req["outcome_value_usd"]) if req["outcome_value_usd"] else None

def score(req, row, store):
    """Higher is better. None means the row cannot support spend."""
    if not row["spend"] or not row["count"]:
        return None
    if req["objective"] == "max_confirmed_outcomes":
        return row["count"] / row["spend"]
    if req["objective"] == "net_value":
        v = unit_value(req, row, store)
        if v is None:
            return None
        net = (v - float(req["incentive_cost_usd"] or 0)) * row["count"] - row["spend"]
        return net / row["spend"] if net > 0 else None
    return row["count"] / row["spend"]

def bookable(req, row):
    s = row["s"]
    # A blank scope cap means no market-level ceiling; ad-level records and the budget still bind.
    return bool(s["eligible"]) and s["max_spend_usd"] != 0 and row["ad_cap"] != 0

def allocate(req, rows, store, directives=None):
    directives = directives or {}
    budget = float(req["budget_usd"])
    ranked = []
    for r in rows:
        v = score(req, r, store)
        if v is None or not r["meets"] or not bookable(req, r):
            continue
        if r["ad"] in directives.get("excluded_ads", []) or r["scope"] in directives.get("excluded_scopes", []):
            continue
        if directives.get("required_ads") and r["ad"] not in directives["required_ads"]:
            continue
        if r["count"] < directives.get("min_outcomes", 0):
            continue
        ranked.append((v, r))
    ranked.sort(key=lambda x: (-x[0], x[1]["scope"], x[1]["ad"]))
    left, room, out = budget, {}, []
    for _, r in ranked:
        sid = r["scope"]
        room.setdefault(sid, math.inf if r["s"]["max_spend_usd"] is None else r["s"]["max_spend_usd"])
        amt = min(left, room[sid], r["ad_cap"] if r["ad_cap"] is not None else math.inf)
        if amt <= 0:
            continue
        out.append({"ad_variant_id": r["ad"], "scope": {"scope_id": sid}, "allocation_usd": round(amt, 2)})
        left -= amt; room[sid] -= amt
    return out, round(left, 2)
