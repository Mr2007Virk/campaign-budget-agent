# Are the Campaigns Working? (HackerRank Orchestrate, December 2026)

An agent that splits each client's remaining budget across eligible ads and placements, using only evidence available at `as_of`.

## Run
Python 3.10+, standard library only. Keep `code/` beside the supplied `dataset/`.

    export GEMINI_API_KEY=...            # free key from Google AI Studio
    python3 code/main.py                 # writes output.csv, code/traces.jsonl, usage_report.md
    python3 code/evaluation/main.py      # writes code/evaluation/evaluation.md

In Colab, run `run_in_colab.ipynb`.

## Design
| Step | File | Done by |
|---|---|---|
| Retrieve brief, scopes, deliveries, reports, limits, tests, video segments | `agent/data.py` | code, cut off at `as_of` |
| Eligibility, secondary limit, ranking, caps, block and finance bookings | `agent/plan.py`, `agent/special.py` | code |
| Read the image or video and suggest one testable edit | `agent/agent.py: inspect` | Gemini (multimodal) |
| Explain the decision in the client's terms | `agent/agent.py: explain` | Gemini |
| Reject explanations containing unsupported numbers above 10 | `agent/agent.py: grounded` | code |
| Audit every plan against the databases | `evaluation/main.py` | code |

The model never sets a dollar amount, so it cannot break a budget or limit.

## Comparisons
Completed tests touching a case's deliveries are pooled per arm (spend, outcomes, secondary counts) and reported with the recorded changed and fixed elements. Proposed tests carry a decision rule, and cost and date feasibility when signed terms give prices.

## Evaluation and its limits
The evaluator rechecks scope eligibility, evidence dates, citations, caps, the secondary limit and budget totals. The engine's allocations were developed against the 37 worked plans, so agreement with them is a development score, not a held-out one. The evaluator does not judge prose quality or whether a creative idea is good.

## Reproducibility
Money decisions are deterministic. Model text can vary between fresh runs; responses are cached in `code/.cache`. If the model is unavailable, a plain rule-based explanation is used and recorded in `traces.jsonl`.

## AI use
Built with Claude (Anthropic) as coding assistant. See the development transcript.

## My approach and decisions

I built a hybrid budget-allocation system where deterministic Python code handles all financial math and rule enforcement, while Gemini is used only to interpret creative briefs and write grounded explanations. Before comparing ad costs, the code filters out any evidence dated after the as_of cutoff, ignores unsettled or pending reports, enforces secondary quality limits (such as maximum return or uninstall rates), respects blank market caps by falling back to the ad's own limit, and treats block bookings as all-or-nothing. On the explanation side, any generated rationale that cites unsupported numbers above 10 is automatically replaced with a rule-based summary. While the agent matched 37/37 development samples, auditing the full 500-case output revealed 28 stub rationales and some raw null phrasing—so I added a retry check, text cleanup, and stricter evaluator rules to ensure every final rationale is complete and readable.
