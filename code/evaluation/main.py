"""Independent audit of output.csv: recomputes from the databases instead of trusting the agent's numbers."""
import argparse, csv, json, re, sys
from collections import Counter, defaultdict
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))
from agent.data import Store

DATED = {"outcome-report_": ("outcome_reports", "outcome_reports", "report_id", "reported_on"),
         "secondary-report_": ("secondary_reports", "secondary_reports", "report_id", "reported_on"),
         "delivery_": ("delivery_report", "delivery_report", "delivery_id", "delivery_date"),
         "ad-limit_": ("ad_limits", "ad_limits", "limit_id", "reported_on")}

def audit(store, req, row):
    bad = []
    as_of, budget = req["as_of"], float(req["budget_usd"])
    J = {k: json.loads(row[k]) for k in row if k.endswith("_json")}
    scopes = {s["scope_id"]: s for s in store.scopes(req["case_id"])}
    per_scope, total = defaultdict(float), 0
    for a in J["allocations_json"]:
        sid, ad, amt = a["scope"]["scope_id"], a["ad_variant_id"], a["allocation_usd"]
        total += amt; per_scope[sid] += amt
        s = scopes.get(sid)
        if not s or not s["eligible"]:
            bad.append(f"decision: {sid} not eligible for this case"); continue
        num = den = 0
        ds = [d for d in store.deliveries(sid, as_of) if d["ad_id"] == ad]
        if not ds:
            bad.append(f"evidence: no delivery for {ad} in {sid} by cutoff")
        for d in ds:
            if (store.outcome(d["delivery_id"], req["success_event"], as_of) or {}).get("count") is None:
                continue
            q = store.secondary(d["delivery_id"], req["secondary_metric"], as_of)
            if not q or q["numerator"] is None:
                bad.append(f"decision: {ad} funded on unsettled {req['secondary_metric']}")
            else:
                num += q["numerator"]; den += q["denominator"]
        if den:
            rate, lim = 100 * num / den, float(req["secondary_limit_pct"])
            if (rate > lim + 1e-9) if req["secondary_operator"] == "<=" else (rate < lim - 1e-9):
                bad.append(f"decision: {ad} breaks the limit at {rate:.2f}%")
    for sid, amt in per_scope.items():
        cap = scopes.get(sid, {}).get("max_spend_usd")
        if cap is not None and amt > cap + 1e-6:
            bad.append(f"decision: {sid} over its cap")
    if abs(total + float(row["unallocated_budget_usd"]) - budget) > 0.01 or total > budget + 1e-6:
        bad.append("decision: budget does not reconcile")
    for a in J["allocations_json"]:
        ceilings = [l["max_spend_usd"] for l in store.limits(a["scope"]["scope_id"], a["ad_variant_id"], as_of)
                    if l["effective_on"] <= as_of and l["max_spend_usd"] is not None]
        if ceilings and a["allocation_usd"] > max(ceilings) + 1e-6:
            bad.append(f"decision: {a['ad_variant_id']} above every ad-level record")
    cited = {r["source_id"] for r in J["evidence_refs_json"]}
    for i in cited:
        for prefix, (db, table, col, date) in DATED.items():
            if i.startswith(prefix):
                r = store.rows(db, f"select {date} d from {table} where {col}=?", (i,))
                if not r:
                    bad.append(f"evidence: cited {i} does not exist")
                elif r[0]["d"] > as_of:
                    bad.append(f"evidence: {i} is after the cutoff")
    for c in J["comparisons_json"]:
        if c["status"] == "analyzed" and len(c["arms"]) < 2:
            bad.append("reasoning: completed comparison with fewer than two arms")
        if c["status"] == "proposed" and not c.get("decision_rule"):
            bad.append("reasoning: proposed test without a decision rule")
        if "fits_budget" in c and c["fits_budget"] != (c["estimated_cost_usd"] <= c["available_for_test_usd"]):
            bad.append("reasoning: wrong test feasibility")
    for r in J["creative_recommendations_json"]:
        if r.get("source_id") not in cited:
            bad.append("reasoning: creative claim without a cited source")
    text = row["rationale"].strip()
    if len(text) < 60 or text == req["case_id"]:
        bad.append("reasoning: rationale is a stub")
    if re.search(r"\bnull\b|(?i:\b(?:is|are|due)\s+none\b)", text):
        bad.append("reasoning: raw none/null in rationale")
    if not J["decision_metrics_json"]:
        bad.append("evidence: no metrics retrieved")
    return bad

def key(s):
    return sorted((x["ad_variant_id"], x["scope"]["scope_id"], float(x["allocation_usd"])) for x in json.loads(s))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=ROOT / "dataset")
    ap.add_argument("--requests", default="marketing_requests.csv")
    ap.add_argument("--out", default=ROOT / "output.csv")
    ap.add_argument("--gold", help="sample_output.csv, to score agreement")
    ap.add_argument("--report", default=ROOT / "code" / "evaluation" / "evaluation.md")
    a = ap.parse_args()
    store = Store(a.data)
    reqs = {r["case_id"]: r for r in store.requests(a.requests)}
    csv.field_size_limit(10**7)
    rows = list(csv.DictReader(open(a.out, encoding="utf-8")))
    lines, fails, kinds = [], 0, Counter()
    for row in rows:
        bad = audit(store, reqs[row["case_id"]], row)
        fails += bool(bad); kinds.update(b.split(":")[0] for b in bad)
        lines.append(f"| {row['case_id']} | {'FAIL' if bad else 'PASS'} | {'; '.join(bad)} |")
    head = [f"# Evaluation: {len(rows) - fails}/{len(rows)} pass",
            f"Missing cases: {len(set(reqs) - {r['case_id'] for r in rows})}. Failures by stage: {dict(kinds)}",
            "Checks cover evidence (scope, cutoff, citations), reasoning (comparisons, test feasibility, creative citations) "
            "and decision (eligibility, caps, secondary limit, budget). They do not judge how persuasive the prose is.", ""]
    traces = ROOT / "code" / "traces.jsonl"
    if traces.exists() and not a.gold:
        src = Counter(json.loads(l)["rationale_source"] for l in open(traces, encoding="utf-8"))
        head += [f"Rationale source: {dict(src)}", ""]
    if a.gold:
        gold = {r["case_id"]: r for r in csv.DictReader(open(a.gold, encoding="utf-8"))}
        hit = sum(key(r["allocations_json"]) == key(gold[r["case_id"]]["allocations_json"]) for r in rows)
        head += [f"Allocation agreement with worked plans: {hit}/{len(rows)}", ""]
    Path(a.report).write_text("\n".join(head + ["| case_id | verdict | issues |", "|---|---|---|"] + lines) + "\n", encoding="utf-8")
    print("\n".join(head))

if __name__ == "__main__":
    main()
