"""Fixed business rules: normalisation and validation of extracted values.

These are deterministic on purpose. They are cheap, testable and explainable, and they are the
gate between the language model's reading of an email and anything that reaches a customer.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Optional

from .models import RawRequest, TransportRequest

MAX_WEIGHT_KG = 25_000      # assumption: standard full truck load; heavier loads go to a human
MAX_DAYS_AHEAD = 180        # assumption: requests further out are unusual and checked by a human

# Production: a geocoding / master-data service. Here: a small alias table.
CITY_ALIASES = {
    "linz": "Linz", "antwerpen": "Antwerpen", "antwerp": "Antwerpen", "anvers": "Antwerpen",
    "hamburg": "Hamburg", "milan": "Mailand", "milano": "Mailand", "mailand": "Mailand",
    "graz": "Graz", "lyon": "Lyon", "paris": "Paris", "wien": "Wien", "vienna": "Wien",
}


def normalise(raw: RawRequest, today: date) -> TransportRequest:
    req = TransportRequest(pickup_hint=raw.pickup_hint)

    for field_name in ("origin", "destination"):
        value = getattr(raw, field_name)
        if value:
            canonical = CITY_ALIASES.get(value.strip().lower())
            if canonical:
                setattr(req, field_name, canonical)
            else:
                req.issues.append(f"unknown location '{value}' ({field_name})")

    if raw.pickup_date:
        parsed = parse_date(raw.pickup_date, today)
        if parsed is None:
            req.issues.append(f"cannot read pickup date '{raw.pickup_date}'")
        elif parsed < today:
            req.issues.append(f"pickup date {parsed.isoformat()} is in the past")
        elif parsed > today + timedelta(days=MAX_DAYS_AHEAD):
            req.issues.append(f"pickup date {parsed.isoformat()} is more than {MAX_DAYS_AHEAD} days ahead")
        else:
            req.pickup_date = parsed.isoformat()

    if raw.weight:
        kg = parse_weight_kg(raw.weight)
        if kg is None or kg <= 0:
            req.issues.append(f"cannot read weight '{raw.weight}'")
        elif kg > MAX_WEIGHT_KG:
            req.issues.append(f"weight {kg} kg exceeds {MAX_WEIGHT_KG} kg (special transport)")
        else:
            req.weight_kg = kg

    if req.origin and req.origin == req.destination:
        req.issues.append("origin and destination are the same")
    return req


def parse_date(text: str, today: date) -> Optional[date]:
    """'14.10.' -> next 14 October on or after today; '14.10.26', '14.10.2026', '2026-10-14' as written."""
    text = text.strip()
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        return _safe_date(int(m[1]), int(m[2]), int(m[3]))
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{2,4})?", text)
    if not m:
        return None
    day, month, year = int(m[1]), int(m[2]), m[3]
    if year:
        y = int(year)
        return _safe_date(y + 2000 if y < 100 else y, month, day)
    candidate = _safe_date(today.year, month, day)
    if candidate and candidate < today - timedelta(days=30):
        # "05.01." written in December means next January, not eleven months ago.
        candidate = _safe_date(today.year + 1, month, day)
    return candidate


def parse_weight_kg(text: str) -> Optional[int]:
    m = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*(kg|t|to|tons?|tonnen)\s*", text, re.I)
    if not m:
        return None
    value = float(m[1].replace(",", "."))
    return int(round(value if m[2].lower() == "kg" else value * 1000))


def hinted_week(hint: Optional[str], received: date) -> Optional[tuple[date, date]]:
    """'next week' -> Monday..Sunday of the following week. Used only to cross-check a later exact date."""
    if hint and re.search(r"next week|nächste[rn]? woche|kommende[rn]? woche", hint, re.I):
        monday = received + timedelta(days=7 - received.weekday())
        return monday, monday + timedelta(days=6)
    return None


def _safe_date(y: int, m: int, d: int) -> Optional[date]:
    try:
        return date(y, m, d)
    except ValueError:
        return None
