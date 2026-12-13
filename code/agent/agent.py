"""Per-case agent: retrieve, decide, inspect creatives, explain, then verify the explanation."""
import json, math, re
from .plan import evidence, allocate, score, bookable, unit_value
from .special import booking, comparisons, test_terms

WANTS_CREATIVE = re.compile(r"(?i)creative|copy|caption|opening|edit|message|wording|artwork|frame|still|shot|angle|prompt|sentence")
WANTS_TEST = re.compile(r"(?i)\btest|experiment|follow-up|edit|repeat|revise")
WANTS_COMPARE = re.compile(r"(?i)compar|test|edit|credit|lift|framing|opening|caption|dashboard|pilot|experiment|claim")

def directives(req):
    d = {}
    m = re.search(r"at least (\d+) confirmed outcomes", req["question"])
    if m:
        d["min_outcomes"] = int(m[1])
    return d

def approved_ads(store, req, rows):
    """Placement approval names a creative: match that wording against each ad's asset name and copy."""
    m = re.search(r"requires the shipped creative to use (.+?)\.(?:\s|$)", req["question"])
    if not m:
        return []
    words = lambda t: set(re.findall(r"[a-z0-9]+", t.lower())) - {"creative", "and", "copy", "the", "a"}
    want = words(m[1])
    hits = {}
    for r in rows:
        ad = store.ad(r["ad"])
        hits[r["ad"]] = len(want & words(ad.get("media_path", "") + " " + (ad.get("ad_copy") or "")))
    top = max(hits.values(), default=0)
    return [a for a, n in hits.items() if n == top and n]

def inspect(llm, store, ad_id):
    ad = store.ad(ad_id)
    media = store.root / ad["media_path"] if ad.get("media_path") else None
    prompt = ("Look at this advert. Describe only what is really visible or audible. Return JSON with keys: "
              "summary (max 25 words), detail (the one element most worth keeping or testing), reference "
              "(timestamp mm:ss-mm:ss for video, or the exact image detail or copy line), proposed_change "
              f"(one testable edit, max 25 words).\nCopy: {ad.get('ad_copy')}\nButton: {ad.get('cta')}")
    seen = llm.json("creative", prompt, media if media and media.exists() else None)
    if isinstance(seen, dict) and seen.get("detail"):
        return seen
    line = re.split(r"(?<=[.!?])\s", ad.get("ad_copy") or "")[0]
    return {"summary": line, "detail": "first line of copy", "reference": line,
            "proposed_change": "Keep the offer and button; test one alternative first line."}

def facts(req, rows, alloc, left, store, kind, options):
    """Every number the explanation is allowed to use, computed here."""
    lim = float(req["secondary_limit_pct"]); up = req["secondary_operator"] == "<="
    funded = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"] for a in alloc}
    table = []
    for r in rows:
        f = {"ad": r["ad"], "scope": r["scope"], "market": r["s"]["region"], "eligible": bool(r["s"]["eligible"]),
             "scope_cap_usd": r["s"]["max_spend_usd"], "ad_cap_usd": r["ad_cap"], "historical_spend_usd": r["spend"],
             "outcomes": r["count"], "cost_per_outcome_usd": round(r["spend"] / r["count"], 2) if r["count"] else None,
             "outcomes_per_100_usd": round(100 * r["count"] / r["spend"], 2) if r["spend"] else None,
             "secondary": f"{r['num']}/{r['den']}" if r["rate"] is not None else "pending",
             "secondary_pct": round(r["rate"], 2) if r["rate"] is not None else None,
             "passes_limit": r["meets"], "pending_report_due": r["due"], "funded_usd": funded.get((r["ad"], r["scope"]), 0)}
        if r["rate"] is not None:
            f["threshold_count"] = math.floor(lim * r["den"] / 100 + 1e-9) if up else math.ceil(lim * r["den"] / 100 - 1e-9)
            f["pct_if_one_more_failure"] = round(100 * (r["num"] + 1) / r["den"], 2) if up else round(100 * (r["num"] - 1) / r["den"], 2)
            f["cushion_points"] = round(lim - r["rate"] if up else r["rate"] - lim, 2)
        v = unit_value(req, r, store)
        if v is not None:
            f["unit_value_usd"] = v
            f["net_value_usd"] = round((v - float(req["incentive_cost_usd"] or 0)) * r["count"] - r["spend"], 2)
            f["net_per_dollar"] = round(f["net_value_usd"] / r["spend"], 2) if r["spend"] else None
        table.append(f)
    hit = [r for r in rows if (r["ad"], r["scope"]) in funded]
    pooled = {"spend_usd": sum(r["spend"] for r in hit), "outcomes": sum(r["count"] for r in hit),
              "failures": sum(r["num"] for r in hit), "reviewed": sum(r["den"] for r in hit)}
    if pooled["outcomes"]:
        pooled["cost_per_outcome_usd"] = round(pooled["spend_usd"] / pooled["outcomes"], 2)
    out = {"case_id": req["case_id"], "question": req["question"], "as_of": req["as_of"],
           "deadline": req["decision_deadline"], "budget_usd": float(req["budget_usd"]), "limit": f"{req['secondary_metric']} {req['secondary_operator']} {lim}%",
           "allocations": alloc, "unallocated_usd": left, "evidence": table, "funded_pooled": pooled}
    if kind:
        out["booking_options"] = [{"ad": o["row"]["ad"], "price_usd": o["price"], "projected_outcomes": o["projected"],
                                   "value": o["value"], "allowed": o["ok"]} for o in options]
    ref = re.search(r"delivery_\d+", req["question"])
    if ref:
        d = store.rows("delivery_report", "select * from delivery_report where delivery_id=? and delivery_date<=?", (ref[0], req["as_of"]))
        if d:
            s = store.rows("case_scopes", "select * from case_scopes where scope_id=?", (d[0]["scope_id"],))
            ad = store.ad(d[0]["ad_id"])
            out["reference_extract"] = {**d[0], "brand": ad.get("brand"), "source": ad.get("ad_source"),
                                        "audience": s[0]["audience"] if s else None, "copy": ad.get("ad_copy")}
    return out

def template(f):
    if not f["allocations"]:
        head = "Hold the spend: no bookable option passes the limit with settled evidence."
    else:
        head = "Fund " + "; ".join(f"{a['ad_variant_id']} in {a['scope']['scope_id']} at ${a['allocation_usd']:g}" for a in f["allocations"]) + "."
    lines = [head]
    for r in f["evidence"]:
        if r["funded_usd"]:
            lines.append(f"{r['ad']} ({r['market']}): ${r['cost_per_outcome_usd']} per outcome, {f['limit']} met at "
                         f"{r['secondary']}, {r['cushion_points']} points of room.")
    waiting = [r["ad"] for r in f["evidence"] if r["passes_limit"] is None and r["eligible"]]
    if waiting:
        lines.append("Unsettled at cutoff: " + ", ".join(sorted(set(waiting))) + "; a passing report could change the plan.")
    lines.append(f"Unallocated: ${f['unallocated_usd']:g}.")
    return " ".join(lines)

def grounded(text, f):
    """Reject an explanation that contains a number which is not in the fact pack."""
    pool = json.dumps(f)
    known = {float(x) for x in re.findall(r"\d+(?:\.\d+)?", pool)}
    for n in re.findall(r"(?<![\w_])\d+(?:\.\d+)?", text.replace(",", "")):
        v = float(n)
        if v > 10 and not any(abs(v - k) < 0.011 for k in known):
            return False
    return True

def explain(llm, packs):
    """Batch several cases into one call."""
    prompt = ("You are a media buyer explaining finished plans. For each case, answer the client's question using ONLY "
              "the numbers and ids in its facts. Never change an allocation. Count only confirmed qualifying outcomes; "
              "say what is pending and what would change the plan. A test that varies several things cannot credit one "
              "of them. Peer data is a benchmark only if goal, audience and window match. Max 110 words each, plain "
              'English. Return JSON {"case_id": "text", ...}.\n' + json.dumps(packs, sort_keys=True))
    got = llm.json("explain", prompt)
    return got if isinstance(got, dict) else {}

def solve(store, llm, req):
    rows = evidence(store, req)
    kind, options = booking(store, req, rows)
    if kind:
        best = next((o for o in options if o["ok"]), None)
        alloc = [{"ad_variant_id": best["row"]["ad"], "scope": {"scope_id": best["row"]["scope"]},
                  "allocation_usd": best["price"]}] if best else []
        left = round(float(req["budget_usd"]) - (best["price"] if best else 0), 2)
    else:
        d = directives(req)
        approved = approved_ads(store, req, rows)
        if approved:
            d["required_ads"] = approved
        alloc, left = allocate(req, rows, store, d)

    metrics = []
    for r in rows:
        v = unit_value(req, r, store)
        if req["objective"] == "max_confirmed_outcomes":
            p = {"name": req["objective"], "unit": "count", "value": r["count"], "status": "confirmed"}
        elif req["objective"] == "net_value":
            p = {"name": "net_value", "unit": "USD", "status": "confirmed" if v is not None else "unavailable",
                 "value": None if v is None else round((v - float(req["incentive_cost_usd"] or 0)) * r["count"] - r["spend"], 2)}
        else:
            p = {"name": "cost_per_outcome", "unit": "USD", "status": "confirmed" if r["count"] else "unavailable",
                 "value": round(r["spend"] / r["count"], 2) if r["count"] else None}
        status = "confirmed" if r["rate"] is not None else "pending" if r["pending"] else "unavailable"
        m = {"ad_variant_id": r["ad"], "scope": {"scope_id": r["scope"]}, "spend_usd": r["spend"],
             "qualifying_outcomes": r["count"], "primary": p,
             "secondary": {"name": req["secondary_metric"], "unit": "percent", "status": status,
                           "value": None if r["rate"] is None else round(r["rate"], 2),
                           "operator": req["secondary_operator"], "limit": float(req["secondary_limit_pct"]),
                           "meets_limit": r["meets"]}}
        for o in options:
            if o["row"] is r:
                m["forecast"] = {"name": "projected_outcomes", "value": o["projected"], "status": "projected",
                                 "price_usd": o["price"]}
                if kind == "finance":
                    m["forecast"]["projected_net_value_usd"] = o["value"]
        metrics.append(m)

    q = req["question"]
    comps = comparisons(store, req, rows) if WANTS_COMPARE.search(q) else []
    creative, refs_ads, segs = [], [], []
    ranked = sorted([r for r in rows if bookable(req, r) and r["meets"] and score(req, r, store) is not None],
                    key=lambda r: -score(req, r, store))
    funded = {a["ad_variant_id"] for a in alloc}
    base = next((r for r in ranked if r["ad"] in funded), None) or (ranked[0] if ranked else (rows[0] if rows else None))
    zero_only = re.search(r"test for (ad_\d+) only if the current cohort has a settled count of zero", q)
    if zero_only:
        base = next((r for r in rows if r["ad"] == zero_only[1] and r["s"]["eligible"]), None)
    if base and (WANTS_CREATIVE.search(q) or WANTS_TEST.search(q)):
        seen = inspect(llm, store, base["ad"])
        ref, src = seen.get("reference", ""), base["ad"]
        for d in base["deliveries"]:
            s = [x for x in store.segments(d["delivery_id"], req["as_of"]) if x["playbacks_at_start"] and x["cta_clicks"]]
            if s:
                top = max(s, key=lambda x: x["cta_clicks"] / x["playbacks_at_start"])
                fmt = lambda ms: f"{ms//60000:02d}:{ms/1000%60:04.1f}"
                segs.append(top)
                ref = f"{fmt(top['segment_start_ms'])}-{fmt(top['segment_end_ms'])}"
                src = top["segment_report_id"]
                break
        creative.append({"ad_variant_id": base["ad"], "element": seen["detail"], "reference": ref,
                         "proposed_change": seen["proposed_change"], "source_id": src})
        refs_ads.append(base["ad"])

    if base and WANTS_TEST.search(q) and not (zero_only and base["count"]):
        idea = creative[0]["proposed_change"] if creative else "one changed element"
        test = {"status": "proposed", "comparison_id": None,
                "arms": [f"current {base['ad']}", f"{base['ad']} with: {idea}"],
                "varied": [creative[0]["element"] if creative else "one creative element"],
                "held_fixed": ["audience", "placement", "offer", "CTA", "delivery dates", "spend per arm"],
                "decision_rule": f"Switch only if the new arm lowers cost per {req['success_event']} and "
                                 f"{req['secondary_metric']} stays {req['secondary_operator']} {req['secondary_limit_pct']}% after both arms settle."}
        t = test_terms(store, req, rows)
        if t:
            test.update(estimated_cost_usd=t["cost"], available_for_test_usd=left, fits_budget=t["cost"] <= left)
            for k in ("sample_per_arm", "available_per_arm", "result_date", "fits_deadline"):
                if k in t:
                    test[k] = t[k]
        comps.append(test)

    refs = [{"source_id": req["case_id"], "detail": f"Budget ${req['budget_usd']}, cutoff {req['as_of']}, {req['secondary_metric']} {req['secondary_operator']} {req['secondary_limit_pct']}%"}]
    seen_ids = set()
    def add(i, d):
        if i and i not in seen_ids:
            seen_ids.add(i); refs.append({"source_id": i, "detail": d})
    for r in rows:
        add(r["scope"], f"{r['s']['region']}: eligible={bool(r['s']['eligible'])}, cap ${r['s']['max_spend_usd'] or 0:g}")
        add(r["cap_id"], f"{r['ad']} ceiling ${r['ad_cap'] or 0:g}")
        for d in r["deliveries"]:
            add(d["delivery_id"], f"{r['ad']} spent ${d['spend_usd']:g} on {d['delivery_date']}")
        for i in r["o_ids"]:
            add(i, f"{r['ad']} qualifying outcomes")
        for i in r["s_ids"]:
            add(i, f"{r['ad']} {req['secondary_metric']}")
    for o in options:
        add(o["limit_id"], f"Signed ${o['price']:g} booking for {o['row']['ad']}")
    for c in comps:
        add(c["comparison_id"], "Completed comparison")
    for a in refs_ads:
        add(a, "Inspected creative")
    for s in segs:
        add(s["segment_report_id"], f"{s['cta_clicks']} CTA clicks from {s['playbacks_at_start']} playbacks")

    pack = facts(req, rows, alloc, left, store, kind, options)
    plan = {"case_id": req["case_id"], "allocations_json": alloc, "unallocated_budget_usd": left,
            "decision_metrics_json": metrics, "creative_recommendations_json": creative,
            "comparisons_json": comps, "evidence_refs_json": refs, "rationale": template(pack)}
    return plan, pack
