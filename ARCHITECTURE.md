# Architecture

## Flow

Each email goes through the same steps. Only the reading step uses a language model. The rest is
normal code, so the model never decides or invents a price.

```mermaid
flowchart TD
    A[Email arrives] --> B{Seen before?}
    B -->|yes| X[Ignore]
    B -->|no| C[Read email<br/>LLM or offline rules]
    C --> D{What is it?}
    D -->|Invoice, complaint, unclear| H[Hand over to a person]
    D -->|Price request or reply<br/>to our question| E[Check the details]
    E -->|Something missing| Q[Ask the customer]
    E -->|Invalid values| H
    E -->|Complete| P[Call price API]
    P -->|OK| R[Send price]
    P -->|Service down| W[Park and retry later]
    P -->|Other error| H
```

## Files

| File | What it does |
|---|---|
| `run.py` | Runs the sample emails and writes `output/results_<scenario>.json` |
| `pipeline.py` | Runs the steps above and decides what happens next |
| `extractor.py` | Reads the email: category, route, date, weight |
| `rules.py` | Checks and converts the values (dates, tonnes to kg, known cities) |
| `price_api.py` | Simulated price API plus a client that retries on 503 |
| `replies.py` | Reply templates. The price is filled in by code |
| `models.py` | Shared data types and states |

## LLM vs. rules

The extractor has two versions with the same interface:

- `ClaudeExtractor` sends the email to Claude with the prompt in `prompts/extraction_prompt.md`.
  Used with `python run.py --llm` and an `ANTHROPIC_API_KEY`.
- `RuleBasedExtractor` uses fixed text patterns. It only covers the sample emails, but it lets the
  demo run without an API key.

Everything the extractor returns is checked in `rules.py` before it is used. If the model fails or
is unsure (confidence below 0.8), the email goes to a person.

## When a person takes over

- The email is not a price request (e.g. an invoice question)
- The model fails or is unsure
- Values are unusable: date in the past, unknown city, more than 25 t
- We already asked the customer twice
- A reply contradicts what the customer wrote before
- The price API returns 400 or an implausible price

## States

A case ends up in one of these states (the `state` field in the output):

| State | Meaning |
|---|---|
| `quoted` | Price sent |
| `waiting_for_customer` | We asked for missing details |
| `pricing_deferred` | Price API was down, will retry |
| `human_review` | Handed over to a person |
| `duplicate_ignored` | Same email received twice |

## Price API failures

On a 503 the client retries up to 3 times with a short wait. If it still fails, the case is parked
as `pricing_deferred` and retried later. No reply is sent until there is a real price. In production
a case that is still down after 2 hours would go to a person.

## Sample emails

| Email | Result |
|---|---|
| 1 | Complete, price sent |
| 1 (duplicate) | Ignored |
| 2 | Weight and exact date missing, customer asked |
| 3 | Reply to email 2, now complete, price sent |
| 4 | Two routes in one email, one reply with both prices |
| 5 | Invoice question, handed to accounting |
| 6 | "Same route as last time", customer asked to confirm |
