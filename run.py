"""Run the prototype on the sample emails.

  python run.py                    # 'flaky' scenario: one 503, recovered by retry
  python run.py --scenario normal  # price service always up
  python run.py --scenario partial # one of two requests in an email cannot be priced
  python run.py --scenario outage  # price service down; requests are parked, then retried
  python run.py --failure-rate 0.3 --seed 7   # random 503s
  python run.py --llm              # use the LLM extractor (needs ANTHROPIC_API_KEY)

Writes output/results_<scenario>.json and prints a summary.
"""
from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

from email_pricing_automation.extractor import ClaudeExtractor, RuleBasedExtractor
from email_pricing_automation.pipeline import Pipeline
from email_pricing_automation.price_api import MockPriceAPI, PriceClient

ROOT = Path(__file__).resolve().parent
TODAY = date(2026, 10, 12)  # the sample emails arrive on Monday 12 Oct 2026 (assumption)

SCENARIOS = {
    "normal": dict(),
    "flaky": dict(fail_calls={2}),           # first attempt for email 4 fails, retry succeeds
    "partial": dict(fail_calls={3, 4, 5}),   # Graz -> Paris fails 3x, Graz -> Lyon succeeds
    "outage": dict(outage=True),             # everything fails; retry worker runs after recovery
}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--scenario", choices=SCENARIOS, default="flaky")
    p.add_argument("--failure-rate", type=float, default=None, help="random 503 rate, overrides the scenario")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--llm", action="store_true", help="use the LLM extractor instead of the offline rules")
    p.add_argument("--emails", default=str(ROOT / "data" / "emails.json"))
    args = p.parse_args()

    api_kwargs = dict(SCENARIOS[args.scenario])
    name = args.scenario
    if args.failure_rate is not None:
        api_kwargs = dict(failure_rate=args.failure_rate, seed=args.seed)
        name = f"random{args.failure_rate}_seed{args.seed}"
    api = MockPriceAPI(today=TODAY, **api_kwargs)
    try:
        extractor = ClaudeExtractor() if args.llm else RuleBasedExtractor()
    except RuntimeError as e:
        raise SystemExit(f"--llm needs an API key: {e}. Run without --llm to use the offline extractor.")
    pipeline = Pipeline(extractor, PriceClient(api, max_attempts=3), today=TODAY)

    emails = json.loads(Path(args.emails).read_text(encoding="utf-8"))["emails"]
    emails.sort(key=lambda e: e["received_at"])  # process in arrival order
    results = [pipeline.process(e) for e in emails]

    if any(c.state.value == "pricing_deferred" for c in pipeline.cases.values()):
        # Simulate the price service coming back, then let the retry worker pick up parked cases.
        api.outage, api.fail_calls, api.failure_rate = False, set(), 0.0
        results += pipeline.retry_deferred()

    report = {
        "run": {"scenario": name, "today": TODAY.isoformat(),
                "extractor": type(extractor).__name__, "price_api_calls": api.calls},
        "results": results,
        "cases": [{"case_id": c.case_id, "customer": c.customer, "state": c.state.value,
                   "requests": [r.to_dict() for r in c.requests], "quotes": c.quotes, "history": c.history}
                  for c in pipeline.cases.values()],
    }
    out_dir = ROOT / "output"
    out_dir.mkdir(exist_ok=True)
    out_file = out_dir / f"results_{name}.json"
    out_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"Scenario: {name}   extractor: {type(extractor).__name__}   price API calls: {api.calls}\n")
    print(f"{'email':<11}{'category':<21}{'action':<19}{'state':<22}reason")
    print("-" * 140)
    for r in results:
        cat = (r.get("classification") or {}).get("category", "-")
        print(f"{r['email_id']:<11}{cat:<21}{r['decision']['action']:<19}{r['state']:<22}{r['decision']['reason']}")
    print(f"\nFull JSON: {out_file.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
