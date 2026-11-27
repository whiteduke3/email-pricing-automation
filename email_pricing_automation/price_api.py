"""Simulated price interface (POST /price) and the client that calls it.

The mock mirrors the contract in the brief:
  request  {"from", "to", "pickupDate", "weightKg"}
  response {"price", "currency", "validUntil"}
  errors   400 = missing/invalid fields, 503 = service unavailable (happens occasionally)

Prices are fictional. The formula is tuned so the brief's example (Linz -> Antwerpen, 24 t)
returns the example price of 1840.00 EUR.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable, Optional

# Fictional road distances in km.
DISTANCES = {
    frozenset({"Linz", "Antwerpen"}): 1000,
    frozenset({"Hamburg", "Mailand"}): 1150,
    frozenset({"Graz", "Lyon"}): 1050,
    frozenset({"Graz", "Paris"}): 1250,
}


class PriceAPIError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status} {message}")
        self.status = status
        self.message = message


@dataclass
class MockPriceAPI:
    today: date
    failure_rate: float = 0.0             # random 503s
    seed: Optional[int] = None
    fail_calls: set[int] = field(default_factory=set)   # scripted 503s by call number (1-based)
    outage: bool = False                  # every call returns 503
    calls: int = 0

    def __post_init__(self):
        self._rng = random.Random(self.seed)

    def post_price(self, body: dict) -> dict:
        self.calls += 1
        if self.outage or self.calls in self.fail_calls or self._rng.random() < self.failure_rate:
            raise PriceAPIError(503, "Service Unavailable")
        missing = [k for k in ("from", "to", "pickupDate", "weightKg") if not body.get(k)]
        if missing:
            raise PriceAPIError(400, f"missing fields: {', '.join(missing)}")
        km = DISTANCES.get(frozenset({body["from"], body["to"]}))
        if km is None:
            raise PriceAPIError(400, f"no tariff for {body['from']} -> {body['to']}")
        price = round(km * 1.6 + body["weightKg"] / 1000 * 10, 2)
        return {"price": price, "currency": "EUR",
                "validUntil": (self.today + timedelta(days=2)).isoformat()}


@dataclass
class PriceResult:
    ok: bool
    quote: Optional[dict] = None
    error_status: Optional[int] = None
    error: Optional[str] = None
    attempts: list[dict] = field(default_factory=list)


class PriceClient:
    """Calls the price API with retries on 503 (exponential backoff).

    * 503 -> retry up to max_attempts, waiting 1 s, 2 s, 4 s ... (scaled down in the demo)
    * 400 -> no retry: the same request would fail again; a human checks it
    * response is sanity-checked before it can be used in a reply
    """

    def __init__(self, api: MockPriceAPI, max_attempts: int = 3, base_delay_s: float = 1.0,
                 sleep: Callable[[float], None] = lambda s: None):
        self.api = api
        self.max_attempts = max_attempts
        self.base_delay_s = base_delay_s
        self.sleep = sleep   # injected so the demo and tests do not actually wait

    def get_price(self, body: dict, today: date) -> PriceResult:
        result = PriceResult(ok=False)
        for attempt in range(1, self.max_attempts + 1):
            try:
                response = self.api.post_price(body)
            except PriceAPIError as e:
                result.attempts.append({"attempt": attempt, "status": e.status, "error": e.message})
                result.error_status, result.error = e.status, e.message
                if e.status != 503:
                    return result
                if attempt < self.max_attempts:
                    delay = self.base_delay_s * 2 ** (attempt - 1)
                    result.attempts[-1]["retry_in_s"] = delay
                    self.sleep(delay)
                continue
            result.attempts.append({"attempt": attempt, "status": 200})
            problem = check_quote(response, today)
            if problem:
                result.error_status, result.error = 200, f"implausible response: {problem}"
                return result
            result.ok, result.quote = True, response
            result.error_status = result.error = None
            return result
        return result


def check_quote(resp: dict, today: date) -> Optional[str]:
    try:
        if not isinstance(resp.get("price"), (int, float)) or resp["price"] <= 0:
            return "price missing or not positive"
        if resp.get("currency") != "EUR":
            return f"unexpected currency {resp.get('currency')}"
        if date.fromisoformat(resp["validUntil"]) < today:
            return "quote already expired"
    except (KeyError, ValueError, TypeError) as e:
        return f"malformed response ({e})"
    return None
