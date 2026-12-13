"""Rules that live in the signed records and the request text: blocks, finance terms, A/B reads, test pricing."""
import math, re, datetime as dt
from collections import defaultdict
from .plan import bookable, unit_value

def quoted(store, req, rows, prefix):
    for r in rows:
        live = [l for l in store.limits(r["scope"], r["ad"], req["as_of"])
                if l["reason"].startswith(prefix) and l["effective_on"] <= req["as_of"]]
        if live and r["spend"] and bookable(req, r):
            yield r, live[-1]

def booking(store, req, rows):
    """Full-price, one-only reservations. Returns (kind, options) or (None, [])."""
    q = req["question"]
    if re.search(r"(?i)complete block", q):
        kind, prefix = "block", "Signed indivisible booking"
    elif re.search(r"(?i)full-budget alternatives", q):
        kind, prefix = "finance", "Signed account finance"
    else:
        return None, []
    options = []
    for r, lim in quoted(store, req, rows, prefix):
        price = lim["max_spend_usd"]
        projected = math.floor(price * r["count"] / r["spend"] + 1e-9)
        o = {"row": r, "price": price, "projected": projected, "limit_id": lim["limit_id"], "value": projected}
        if kind == "finance":
            m = re.search(r"Contribution is \$([\d.]+)", lim["reason"])
            o["contribution"] = float(m[1])
            o["value"] = round(projected * (o["contribution"] - float(req["incentive_cost_usd"] or 0)) - price, 2)
        o["ok"] = bool(r["meets"]) and price <= float(req["budget_usd"]) and (r["s"]["max_spend_usd"] is None or price <= r["s"]["max_spend_usd"]) and o["value"] > 0
        options.append(o)
    return kind, sorted(options, key=lambda o: (not o["ok"], -o["value"], o["price"]))

def comparisons(store, req, rows):
    ids = [d["delivery_id"] for r in rows for d in r["deliveries"]]
    out = []
    for cid, recs in store.comparisons(ids, req["as_of"]).items():
        arms = defaultdict(lambda: {"spend": 0, "outcomes": 0, "num": 0, "den": 0, "pending": False,
                                    "deliveries": [], "ads": set()})
        for a in recs:
            d = store.rows("delivery_report", "select * from delivery_report where delivery_id=?", (a["delivery_id"],))[0]
            x = arms[a["arm_id"]]
            x["deliveries"].append(d["delivery_id"]); x["ads"].add(d["ad_id"]); x["spend"] += d["spend_usd"]
            o = store.outcome(d["delivery_id"], req["success_event"], req["as_of"])
            x["outcomes"] += (o or {}).get("count") or 0
            s = store.secondary(d["delivery_id"], req["secondary_metric"], req["as_of"])
            if s and s["numerator"] is not None:
                x["num"] += s["numerator"]; x["den"] += s["denominator"]
            else:
                x["pending"] = True
        parts = []
        for name, x in sorted(arms.items()):
            cost = f"${x['spend']/x['outcomes']:.2f} per outcome" if x["outcomes"] else "no qualifying outcomes"
            rate = "pending" if x["pending"] or not x["den"] else f"{100*x['num']/x['den']:.2f}% ({x['num']}/{x['den']})"
            if x["pending"] or not x["den"]:
                verdict = "limit not yet established"
            else:
                v, lim = 100 * x["num"] / x["den"], float(req["secondary_limit_pct"])
                verdict = "passes limit" if (v <= lim if req["secondary_operator"] == "<=" else v >= lim) else "misses limit"
            parts.append(f"{name} ({', '.join(sorted(x['ads']))}; {', '.join(x['deliveries'])}): ${x['spend']:.2f}, "
                         f"{x['outcomes']} outcomes, {cost}, {req['secondary_metric']} {rate}, {verdict}")
        first = sorted(recs, key=lambda a: a["arm_id"])
        out.append({"status": "analyzed", "comparison_id": cid, "arms": sorted(arms),
                    "varied": [first[-1]["changed_element"]], "held_fixed": [first[-1]["held_fixed"]],
                    "finding": ". ".join(parts) + "."})
    return out

def test_terms(store, req, rows):
    """Price of a proposed two-arm test from signed records or the request text."""
    q = req["question"]
    for r in rows:
        for l in reversed(store.limits(r["scope"], r["ad"], req["as_of"])):
            t = l["reason"]
            m = re.search(r"media floor is \$([\d.]+) for each arm.*?setup is \$([\d.]+)", t) or \
                re.search(r"Media is \$([\d.]+) per arm with (no) setup", t)
            if not m:
                continue
            terms = {"cost": 2 * float(m[1]) + (0 if m[2] == "no" else float(m[2])), "source": l["limit_id"]}
            need = re.search(r"(?:must book|slot takes) (\d+)", t); avail = re.search(r"(\d+) available per arm", t)
            daily = re.search(r"(\d+) (?:assigned )?per arm each day|(\d+) assigned per arm per day", t)
            start = re.search(r"begins (\d{4}-\d\d-\d\d)|test slot is (\w+ \d+)", t)
            by = re.search(r"by (January|February|March|April|May|June|July|August|September|October|November|December) (\d+)", q)
            if need and avail and daily and start:
                n, a = int(need[1]), int(avail[1]); per = int(daily[1] or daily[2])
                day = dt.date.fromisoformat(start[1]) if start[1] else \
                    dt.datetime.strptime(f"{start[2]} {req['as_of'][:4]}", "%B %d %Y").date()
                done = day + dt.timedelta(days=math.ceil(n / per) + 2)
                terms.update(sample_per_arm=n, available_per_arm=a, result_date=done.isoformat())
                if by:
                    due = dt.datetime.strptime(f"{by[1]} {by[2]} {req['as_of'][:4]}", "%B %d %Y").date()
                    terms["fits_deadline"] = a >= n and done <= due
            return terms
    m = re.search(r"\$([\d.]+)(?: of media)?[ -](?:for each arm|per arm|per-arm)", q)
    return {"cost": 2 * float(m[1]), "source": req["case_id"]} if m else {}
