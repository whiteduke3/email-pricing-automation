# Email pricing automation – prototype

Prototype for the LKW WALTER case study. It reads the sample emails, classifies them, extracts
the required fields, decides (get a price / ask the customer / hand over to a person), explains
each decision and writes everything as JSON.

Plain Python 3.10+, no dependencies.

## Run

```bash
python run.py                       # default: one 503 that is recovered by retry
python run.py --scenario normal     # price service always up
python run.py --scenario partial    # one of two requests in an email cannot be priced
python run.py --scenario outage     # price service down: requests parked, then retried
python run.py --failure-rate 0.3 --seed 7   # random 503s
python -m unittest discover tests   # 15 tests, one per sample email plus failure cases
```

Output: `output/results_<scenario>.json` (per email: classification, extracted fields, decision
and reason, state, price-API attempts, outgoing message; plus the final state and audit trail of
each case).

## How it is built

| Step | File | Model or rules |
|---|---|---|
| De-duplicate (Message-ID, content hash) | `email_pricing_automation/pipeline.py` | rules |
| Match thread replies to an open case (In-Reply-To) | `email_pricing_automation/pipeline.py` | rules |
| Classify, extract raw fields, split multiple requests | `email_pricing_automation/extractor.py` | **LLM** |
| Normalise and validate (dates, t→kg, places, limits) | `email_pricing_automation/rules.py` | rules |
| Decide next step and record the reason | `email_pricing_automation/pipeline.py` | rules |
| Price API call, retry on 503, sanity check | `email_pricing_automation/price_api.py` | rules |
| Customer reply (price inserted by code) | `email_pricing_automation/replies.py` | templates |

**LLM step.** `ClaudeExtractor` sends the email with the prompt in `prompts/extraction_prompt.md`
and forces a JSON answer through a tool schema (`python run.py --llm`, needs `ANTHROPIC_API_KEY`).
Without a key, `RuleBasedExtractor` is used: a deterministic stand-in with the same interface that
covers the sample emails. It is there so the demo runs anywhere; it is not meant for production.
The live API call was not run while building this; response parsing is unit-tested.

**Price API.** `MockPriceAPI` follows the contract in the brief (400 / 503) and returns 1840.00 EUR
for the brief's example. Failures can be scripted (`fail_calls`), random (`failure_rate`, `seed`)
or total (`outage`), so the demo is repeatable.

## Presentation

The slides for the interview are in [`docs/presentation/case_study_presentation.pdf`](docs/presentation/case_study_presentation.pdf),
with what I say on each slide in [`docs/presentation/speaker_notes.md`](docs/presentation/speaker_notes.md).

## Assumptions

- Emails arrive on Mon 12 Oct 2026; dates without a year mean the next such date.
- Message-ID, subject, timestamps and the In-Reply-To header are added to the sample texts, since
  a real mailbox supplies them.
- Weight limit 25 t and a 180-day horizon are placeholders for real business rules.
- Fictional distances and prices.
