# How the prototype works

Five diagrams, from the big picture down to single function calls:

1. [Components](#1-components): which file does what, and who calls whom
2. [Classes](#2-classes): the data structures and the classes that work on them
3. [One email through `Pipeline.process()`](#3-one-email-through-pipelineprocess): every branch and the function behind it
4. [Getting a price, with retries](#4-getting-a-price-with-retries): the call sequence when the API fails
5. [Case states](#5-case-states): the states a case can go through

> **Viewing in VS Code:** open this file and press `Ctrl+Shift+V` (Mac: `Cmd+Shift+V`).
> The diagrams need the extension **Markdown Preview Mermaid Support** (`bierner.markdown-mermaid`).
> VS Code suggests it automatically because it is listed in `.vscode/extensions.json`.
> GitHub and GitLab show the diagrams without any extension.

---

## 1. Components

The language model sits in one box, highlighted in orange (`extractor.py`). Everything else is plain code.

```mermaid
flowchart LR
    subgraph input["Input"]
        emails[("data/emails.json<br/>sample emails")]
        prompt[/"prompts/extraction_prompt.md<br/>LLM instructions"/]
    end

    subgraph entry["run.py"]
        main["main()<br/>parse arguments, choose scenario,<br/>process emails in arrival order"]
    end

    subgraph core["email_pricing_automation/pipeline.py"]
        pipeline["Pipeline<br/>dedupe, thread matching,<br/>decision, case states"]
    end

    subgraph read["email_pricing_automation/extractor.py"]
        rbe["RuleBasedExtractor<br/>offline stand-in"]
        cle["ClaudeExtractor<br/>real LLM call (--llm)"]
        parse["parse_llm_response()"]
    end

    subgraph check["email_pricing_automation/rules.py"]
        normalise["normalise()<br/>parse_date(), parse_weight_kg(),<br/>CITY_ALIASES, limits"]
        hinted["hinted_week()"]
    end

    subgraph price["email_pricing_automation/price_api.py"]
        client["PriceClient.get_price()<br/>retry on 503"]
        mock["MockPriceAPI.post_price()<br/>simulated POST /price"]
        checkq["check_quote()"]
    end

    subgraph write["email_pricing_automation/replies.py"]
        quote["quote_email()"]
        clar["clarification_email()"]
    end

    subgraph data["email_pricing_automation/models.py"]
        models["RawRequest, Extraction,<br/>TransportRequest, Case,<br/>Category, Action, State"]
    end

    out[("output/results_&lt;scenario&gt;.json")]

    emails --> main
    main -->|"process(email)<br/>retry_deferred()"| pipeline
    pipeline -->|"extract()"| rbe
    pipeline -.->|"extract() with --llm"| cle
    prompt -.-> cle
    cle --> parse
    pipeline -->|"normalise()"| normalise
    pipeline -->|"hinted_week()"| hinted
    pipeline -->|"get_price()"| client
    client --> mock
    client --> checkq
    pipeline -->|"price found"| quote
    pipeline -->|"details missing"| clar
    pipeline -. uses .-> models
    main -->|"writes report"| out

    classDef llm fill:#F6E3D3,stroke:#B8501A,stroke-width:2px,color:#14213D
    class cle,parse,prompt llm
```

| File | Responsibility | LLM or rules |
|---|---|---|
| `run.py` | Command line, scenarios, writes the JSON report | – |
| `email_pricing_automation/pipeline.py` | Orchestrates every step and decides | rules |
| `email_pricing_automation/extractor.py` | Classifies the email and copies out raw values | **LLM** (or offline stand-in) |
| `email_pricing_automation/rules.py` | Turns raw values into checked values | rules |
| `email_pricing_automation/price_api.py` | Mock price API and the client that retries | rules |
| `email_pricing_automation/replies.py` | Reply texts; prices are inserted by code | templates |
| `email_pricing_automation/models.py` | Shared data structures and enums | – |

---

## 2. Classes

`Pipeline` depends on the `Extractor` *interface*, not on a concrete class, so the offline stand-in
and the real LLM can be swapped without touching anything else.

```mermaid
classDiagram
    direction LR

    class Pipeline {
        extractor: Extractor
        price_client: PriceClient
        today: date
        seen_message_ids: dict
        seen_fingerprints: dict
        cases: dict~str, Case~
        case_by_message: dict
        +process(email) dict
        +retry_deferred() list
        -_decide(out, case)
        -_ask_customer(out, case, incomplete)
        -_ask_about_previous(out, case, email)
        -_merge_reply(out, case, email, ex)
        -_price(out, case)
        -_handover(out, case, reason, queue)
        -_new_case(email, language, requests) Case
        -_last_request_of(sender, exclude)
    }

    class Extractor {
        <<interface>>
        +extract(subject, body, is_thread_reply) Extraction
    }
    class RuleBasedExtractor {
        +extract(subject, body, is_thread_reply) Extraction
    }
    class ClaudeExtractor {
        model: str
        api_key: str
        system_prompt: str
        +extract(subject, body, is_thread_reply) Extraction
    }

    class PriceClient {
        api: MockPriceAPI
        max_attempts: int = 3
        base_delay_s: float = 1.0
        +get_price(body, today) PriceResult
    }
    class MockPriceAPI {
        today: date
        failure_rate: float
        fail_calls: set
        outage: bool
        calls: int
        +post_price(body) dict
    }
    class PriceResult {
        ok: bool
        quote: dict
        error_status: int
        error: str
        attempts: list
    }
    class PriceAPIError {
        status: int
        message: str
    }

    class Extraction {
        category: Category
        language: str
        requests: list~RawRequest~
        refers_to_previous: bool
        confidence: float
        notes: list
    }
    class RawRequest {
        origin: str
        destination: str
        pickup_date: str
        pickup_hint: str
        weight: str
    }
    class TransportRequest {
        origin: str
        destination: str
        pickup_date: str
        pickup_hint: str
        weight_kg: int
        issues: list
        +missing() list
        +is_complete() bool
        +to_dict() dict
    }
    class Case {
        case_id: str
        customer: str
        language: str
        message_ids: list
        requests: list~TransportRequest~
        state: State
        quotes: list
        history: list
        +log(event, details)
    }

    class Category {
        <<enumeration>>
        PRICE_REQUEST
        CLARIFICATION_REPLY
        OTHER
    }
    class State {
        <<enumeration>>
        RECEIVED
        DUPLICATE_IGNORED
        WAITING_FOR_CUSTOMER
        READY_FOR_PRICING
        PRICING_DEFERRED
        QUOTED
        HUMAN_REVIEW
    }

    Extractor <|.. RuleBasedExtractor
    Extractor <|.. ClaudeExtractor
    Pipeline --> Extractor : uses
    Pipeline --> PriceClient : uses
    Pipeline "1" *-- "many" Case : keeps
    PriceClient --> MockPriceAPI : calls
    PriceClient ..> PriceResult : returns
    MockPriceAPI ..> PriceAPIError : raises
    Extractor ..> Extraction : returns
    Extraction *-- RawRequest
    RawRequest ..> TransportRequest : normalise()
    Case *-- TransportRequest
    Case --> State
    Extraction --> Category
```

**Why two request classes?** `RawRequest` holds what the email says, as text (`"24 t"`, `"14.10."`).
`TransportRequest` holds checked values (`24000`, `"2026-10-14"`) plus a list of `issues`.
Only `rules.normalise()` turns one into the other, so the language model can never put an unchecked
value into a price request.

---

## 3. One email through `Pipeline.process()`

Each box names the function that does the work. Grey boxes end in a person taking over,
green in a price, blue in a question to the customer.

```mermaid
flowchart TD
    start(["process(email)"]) --> dup{"Message-ID or content<br/>hash seen before?"}
    dup -->|yes| ignore["IGNORE_DUPLICATE<br/>no price call, no reply"]
    dup -->|no| thread{"In-Reply-To matches<br/>an open case?"}
    thread --> extract["extractor.extract()<br/>category, language, raw requests,<br/>refers_to_previous, confidence"]
    extract -->|"exception<br/>(model down, bad JSON)"| h1["_handover()"]
    extract --> conf{"confidence<br/>below 0.8?"}
    conf -->|yes| h2["_handover()"]
    conf -->|no| cat{"category?"}

    cat -->|OTHER| h3["_handover()<br/>queue: accounting or customer_service"]

    cat -->|CLARIFICATION_REPLY| open{"open case waiting<br/>for the customer?"}
    open -->|no| h4["_handover()"]
    open -->|yes| merge["_merge_reply()<br/>normalise() the reply,<br/>fill only the missing fields,<br/>hinted_week() cross-check"]
    merge -->|"ambiguous or<br/>contradicts earlier details"| h5["_handover()"]
    merge --> decide

    cat -->|PRICE_REQUEST| norm["normalise() each raw request<br/>_new_case()"]
    norm --> prev{"refers_to_previous?<br/>'same route as last time'"}
    prev -->|yes| askprev["_ask_about_previous()<br/>_last_request_of() offered<br/>as a question, never used"]
    askprev --> ask
    prev -->|no| none{"any request found?"}
    none -->|no| h6["_handover()"]
    none -->|yes| decide

    decide{"_decide()"} -->|"unusable values<br/>(past date, unknown city,<br/>over 25 t)"| h7["_handover()"]
    decide -->|"fields missing"| ask["_ask_customer()<br/>clarification_email()"]
    decide -->|"all four fields valid"| price["_price()<br/>PriceClient.get_price()<br/>for every request"]

    ask -->|"already asked twice"| h8["_handover()"]
    ask --> waiting["WAITING_FOR_CUSTOMER<br/>reply sent in the same thread"]

    price -->|"all prices OK"| quoted["QUOTED<br/>quote_email(): one reply<br/>with every price"]
    price -->|"only 503 errors"| deferred["PRICING_DEFERRED<br/>no reply yet"]
    price -->|"400 or implausible answer"| h9["_handover()"]
    deferred -.->|"retry_deferred()<br/>after the API recovers"| price

    classDef human fill:#E5E7EB,stroke:#6B7280,color:#111827
    classDef good fill:#DCFCE7,stroke:#16A34A,color:#14532D
    classDef askc fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A
    classDef llm fill:#F6E3D3,stroke:#B8501A,stroke-width:2px,color:#14213D
    class h1,h2,h3,h4,h5,h6,h7,h8,h9 human
    class quoted good
    class waiting,ask,askprev askc
    class extract llm
```

**Which sample email takes which path**

| Email | Path |
|---|---|
| 1 | PRICE_REQUEST → `normalise()` → `_decide()` → `_price()` → QUOTED |
| 1 (again) | duplicate → IGNORE_DUPLICATE |
| 2 | PRICE_REQUEST → `_decide()`: weight and exact date missing → `_ask_customer()` |
| 3 | CLARIFICATION_REPLY → `_merge_reply()` into the case of email 2 → `_decide()` → `_price()` → QUOTED |
| 4 | PRICE_REQUEST with two raw requests → `_price()` calls the API twice → one QUOTED reply |
| 5 | OTHER → `_handover()` to accounting |
| 6 | PRICE_REQUEST with `refers_to_previous` → `_ask_about_previous()` → `_ask_customer()` |

---

## 4. Getting a price, with retries

`PriceClient.get_price()` for one request in the `outage` scenario: the API is down for every attempt,
so the case is parked and priced later by `retry_deferred()`.

```mermaid
sequenceDiagram
    autonumber
    participant P as Pipeline._price()
    participant C as PriceClient.get_price()
    participant A as MockPriceAPI.post_price()
    participant Q as check_quote()
    participant R as replies.quote_email()

    P->>C: body {from, to, pickupDate, weightKg}
    C->>A: attempt 1
    A-->>C: PriceAPIError 503
    Note over C: wait 1 s
    C->>A: attempt 2
    A-->>C: PriceAPIError 503
    Note over C: wait 2 s
    C->>A: attempt 3
    A-->>C: PriceAPIError 503
    C-->>P: PriceResult(ok=False, error_status=503)
    Note over P: only 503s → PRICING_DEFERRED,<br/>no reply, no invented price

    Note over P,A: later: run.py ends the outage and calls Pipeline.retry_deferred()

    P->>C: same body again
    C->>A: attempt 1
    A-->>C: {price, currency, validUntil}
    C->>Q: sanity check
    Q-->>C: OK (positive price, EUR, not expired)
    C-->>P: PriceResult(ok=True, quote)
    P->>R: requests + quotes + language
    R-->>P: reply text with the price inserted by code
    Note over P: QUOTED
```

A **400** response is returned straight away without retrying (the same request would fail again),
and `_price()` hands the case to a person.

---

## 5. Case states

The same state names appear in the JSON output (`state` field).

```mermaid
stateDiagram-v2
    [*] --> received : new email
    received --> duplicate_ignored : same Message-ID or content
    received --> waiting_for_customer : fields missing
    received --> ready_for_pricing : all four fields valid
    received --> human_review : other topic, low confidence,<br/>unusable values

    waiting_for_customer --> ready_for_pricing : customer's reply completes it
    waiting_for_customer --> waiting_for_customer : still incomplete, ask again
    waiting_for_customer --> human_review : asked twice already,<br/>or reply contradicts

    ready_for_pricing --> quoted : price API OK
    ready_for_pricing --> pricing_deferred : 503 after 3 attempts
    ready_for_pricing --> human_review : 400 or implausible answer

    pricing_deferred --> ready_for_pricing : retry_deferred()
    pricing_deferred --> human_review : still down after 2 h<br/>(production rule)

    duplicate_ignored --> [*]
    quoted --> [*]
    human_review --> [*]
```

> In the prototype, `received` and `ready_for_pricing` are passed through within one call of
> `process()`, so the output only ever shows the states where a case can stop:
> `duplicate_ignored`, `waiting_for_customer`, `pricing_deferred`, `quoted` and `human_review`.
> The 2-hour escalation for `pricing_deferred` is the production rule; the prototype only reports it
> in the decision reason.
