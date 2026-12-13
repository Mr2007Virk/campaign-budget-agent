"""python3 code/main.py  ->  output.csv (500 plans) + code/traces.jsonl"""
import argparse, csv, json, re
from pathlib import Path
from agent.data import Store
from agent.llm import Gemini
from agent.agent import solve, explain, grounded

COLUMNS = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
           "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]

def usable(t):
    return isinstance(t, str) and len(t.strip()) >= 60 and t.count(" ") >= 8

def tidy(text, pack):
    if not isinstance(text, str):
        return text
    waiting = sorted({e["ad"] for e in pack["evidence"] if e["eligible"] and e["passes_limit"] is None})
    note = ("Results are still unsettled at the cutoff for " + ", ".join(waiting) + ".") if waiting else "There are no pending reports."
    out = []
    for s in re.split(r"(?<=[.!?])\s+", text.strip()):
        if re.search(r"\bnull\b|(?i:\b(?:is|are|due)\s+none\b)", s):
            if re.search(r"(?i)pending|report", s) and note not in out:
                out.append(note)
            continue
        out.append(s)
    return " ".join(out)

def main():
    root = Path(__file__).resolve().parents[1]
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=root / "dataset")
    ap.add_argument("--requests", default="marketing_requests.csv")
    ap.add_argument("--out", default=root / "output.csv")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--batch", type=int, default=8)
    a = ap.parse_args()
    store = Store(a.data)
    llm = Gemini(root / "code" / ".cache")
    if a.no_llm:
        llm.key, llm.cache = "", root / "code" / ".cache_off"
        llm.cache.mkdir(exist_ok=True)
    elif not llm.key:
        print("WARNING: GEMINI_API_KEY not set, running on rules only")
    reqs = store.requests(a.requests)[: a.limit]
    done = []
    for i in range(0, len(reqs), a.batch):
        solved = [solve(store, llm, r) for r in reqs[i:i + a.batch]]
        # the model does not need the full evidence table to be enormous: eligible rows and funded rows only
        packs = [{**p, "evidence": [e for e in p["evidence"] if e["eligible"] or e["funded_usd"]]} for _, p in solved]
        text = explain(llm, packs) if llm.key else {}
        # ask once more for any missing or stub explanation
        retry = [p for p in packs if llm.key and not usable(tidy(text.get(p["case_id"]), p))]
        if retry:
            again = explain(llm, [{**p, "note": "Answer the question in full sentences."} for p in retry])
            text.update({k: v for k, v in again.items() if usable(v)})
        for (plan, pack), small in zip(solved, packs):
            t = text.get(plan["case_id"])
            status = "rules"
            t = tidy(t, pack)
            if usable(t):
                status = "model" if grounded(t, pack) else "rejected_ungrounded"
                if status == "model":
                    plan["rationale"] = t
            done.append((plan, {"case_id": plan["case_id"], "rationale_source": status, "facts": pack}))
        print(f"{min(i + a.batch, len(reqs))}/{len(reqs)}")
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        for plan, _ in done:
            w.writerow({k: json.dumps(v, ensure_ascii=False, separators=(",", ":")) if k.endswith("_json") else v for k, v in plan.items()})
    (root / "code" / "traces.jsonl").write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for _, t in done), encoding="utf-8")
    usage, n = llm.usage(), len(done)
    rep = ["# Token usage", f"Requests in run: {n}", "Provider: Google Gemini API (free tier). Cached responses are counted once, at their original token cost.", ""]
    ti = to = calls = 0
    for m, u in usage.items():
        rep.append(f"- {m}: {u['calls']} calls, {u['input_tokens']} input, {u['output_tokens']} output tokens")
        calls += u["calls"]; ti += u["input_tokens"]; to += u["output_tokens"]
    cost = ti / 1e6 * 0.30 + to / 1e6 * 2.50
    rep += ["", f"Total: {calls} calls, {ti + to} tokens ({(ti + to) / max(n, 1):.1f} per request).",
            f"Estimated list-price cost: ${cost:.4f} (${cost / max(n, 1):.6f} per request) at $0.30 / $2.50 per 1M for gemini-3.5-flash-lite; free tier billed $0."]
    (root / "code" / "evaluation" / "usage_report.md").write_text("\n".join(rep) + "\n")

if __name__ == "__main__":
    main()
