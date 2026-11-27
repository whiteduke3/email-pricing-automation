"""Step 'understand the email': classify it and pull out the raw request fields.

In production this is the language-model step. Two interchangeable implementations:

* RuleBasedExtractor  - offline stand-in so the prototype runs without an API key.
                        It covers the sample emails and simple variations, nothing more.
* ClaudeExtractor     - calls an LLM with the prompt in prompts/extraction_prompt.md and
                        forces a JSON answer via a tool schema.

Both return the same Extraction object. Everything after this step (validation, decision,
pricing, reply) is plain code, so the LLM can never decide on or invent a price.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Protocol

from .models import Category, Extraction, RawRequest

PROMPT_FILE = Path(__file__).resolve().parent.parent / "prompts" / "extraction_prompt.md"


class Extractor(Protocol):
    def extract(self, subject: str, body: str, is_thread_reply: bool) -> Extraction: ...


# --------------------------------------------------------------------------- rules
CITY = r"[A-ZÄÖÜ][a-zäöüßéèà]+(?:[ -][A-ZÄÖÜ][a-zäöüßéèà]+)?"
ROUTE = re.compile(rf"({CITY})\s*(?:→|->|–|—|-|\bnach\b|\bto\b)\s*({CITY})")
DATE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{2,4})?|\b(\d{4}-\d{2}-\d{2})\b")
WEIGHT = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kg|t|to|tons?|tonnen)\b", re.IGNORECASE)
VAGUE_DATE = re.compile(r"next week|nächste[rn]? woche|kommende[rn]? woche|asap|demnächst|soon", re.I)
PREVIOUS = re.compile(r"wie (?:letztes mal|beim letzten mal|immer)|gleiche strecke|same (?:route|as last time)"
                      r"|as last time|as usual", re.I)
PRICE_WORDS = re.compile(r"angebot|preis|price|quote|cost|kosten|transport|fracht|anfrage", re.I)
OTHER_WORDS = re.compile(r"rechnung|invoice|gutschrift|mahnung|reklamation|complaint|adresse", re.I)
GERMAN_WORDS = re.compile(r"\b(bitte|und|für|brauchen|wie|gleiche|abholung|angebot|preis|rechnung|der|die|das)\b", re.I)


class RuleBasedExtractor:
    """Deterministic stand-in for the LLM step. Good enough for the demo, not for production."""

    def extract(self, subject: str, body: str, is_thread_reply: bool) -> Extraction:
        text = body.strip()
        language = "de" if GERMAN_WORDS.search(text) else "en"
        notes: list[str] = []

        routes = list(ROUTE.finditer(text))
        requests: list[RawRequest] = []
        if routes:
            # Split the text into one segment per route, so "A → B (10 t, 15.10.) und A → C (8 t, 16.10.)"
            # becomes two requests, each with its own weight and date.
            for i, m in enumerate(routes):
                end = routes[i + 1].start() if i + 1 < len(routes) else len(text)
                segment = text[m.start():end]
                requests.append(RawRequest(origin=m.group(1), destination=m.group(2),
                                           pickup_date=_first_date(segment),
                                           pickup_hint=_vague(segment),
                                           weight=_first_weight(segment)))
        elif DATE.search(text) or WEIGHT.search(text) or VAGUE_DATE.search(text):
            requests.append(RawRequest(pickup_date=_first_date(text), pickup_hint=_vague(text),
                                       weight=_first_weight(text)))

        refers_to_previous = bool(PREVIOUS.search(text))
        has_price_signal = bool(PRICE_WORDS.search(text) or PRICE_WORDS.search(subject) or routes)
        has_other_signal = bool(OTHER_WORDS.search(text))

        if is_thread_reply and requests and not has_other_signal:
            category = Category.CLARIFICATION_REPLY
        elif has_price_signal and not has_other_signal:
            category = Category.PRICE_REQUEST
        else:
            category = Category.OTHER

        confidence = 0.95
        if has_price_signal and has_other_signal:
            confidence = 0.5
            notes.append("mixed signals: price words and accounting words in the same email")
        if len(requests) > 1:
            notes.append(f"{len(requests)} separate requests in one email")
        if refers_to_previous:
            notes.append("customer refers to an earlier request instead of giving details")

        return Extraction(category=category, language=language, requests=requests,
                          refers_to_previous=refers_to_previous, confidence=confidence, notes=notes)


def _first_date(text: str):
    m = DATE.search(text)
    return m.group(0) if m else None


def _first_weight(text: str):
    m = WEIGHT.search(text)
    return m.group(0) if m else None


def _vague(text: str):
    m = VAGUE_DATE.search(text)
    return m.group(0) if m else None


# --------------------------------------------------------------------------- LLM
EXTRACTION_TOOL = {
    "name": "record_email_analysis",
    "description": "Record the classification and the raw transport request fields of one customer email.",
    "input_schema": {
        "type": "object",
        "properties": {
            "category": {"type": "string", "enum": [c.value for c in Category]},
            "language": {"type": "string", "description": "ISO 639-1 code of the email language"},
            "requests": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "origin": {"type": ["string", "null"]},
                        "destination": {"type": ["string", "null"]},
                        "pickup_date": {"type": ["string", "null"], "description": "exact date as written, else null"},
                        "pickup_hint": {"type": ["string", "null"], "description": "vague timing, e.g. 'next week'"},
                        "weight": {"type": ["string", "null"], "description": "weight with unit as written"},
                    },
                    "required": ["origin", "destination", "pickup_date", "pickup_hint", "weight"],
                },
            },
            "refers_to_previous": {"type": "boolean"},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "notes": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["category", "language", "requests", "refers_to_previous", "confidence", "notes"],
    },
}


class ClaudeExtractor:
    """LLM extraction via the Anthropic Messages API (stdlib only).

    Enabled with `python run.py --llm` and the ANTHROPIC_API_KEY environment variable.
    The output is parsed into the same Extraction object, then validated by the same rules.
    """

    def __init__(self, model: str = "claude-haiku-5-5", api_key: str | None = None, timeout: float = 30):
        self.model = model
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        self.timeout = timeout
        if not self.api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        self.system_prompt = PROMPT_FILE.read_text(encoding="utf-8")

    def extract(self, subject: str, body: str, is_thread_reply: bool) -> Extraction:
        user = (f"<email_meta>thread_reply={str(is_thread_reply).lower()}</email_meta>\n"
                f"<email_subject>{subject}</email_subject>\n<email_body>\n{body}\n</email_body>")
        payload = {
            "model": self.model,
            "max_tokens": 1024,
            "temperature": 0,
            "system": self.system_prompt,
            "tools": [EXTRACTION_TOOL],
            "tool_choice": {"type": "tool", "name": EXTRACTION_TOOL["name"]},
            "messages": [{"role": "user", "content": user}],
        }
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps(payload).encode(),
            headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return parse_llm_response(json.loads(resp.read()))


def parse_llm_response(response: dict) -> Extraction:
    """Turn the API response into an Extraction. Anything malformed raises, and the pipeline
    sends the email to a human instead of guessing."""
    block = next(b for b in response["content"] if b.get("type") == "tool_use")
    data = block["input"]
    return Extraction(
        category=Category(data["category"]),
        language=data["language"],
        requests=[RawRequest(**{k: r.get(k) for k in ("origin", "destination", "pickup_date", "pickup_hint", "weight")})
                  for r in data["requests"]],
        refers_to_previous=bool(data["refers_to_previous"]),
        confidence=float(data["confidence"]),
        notes=list(data.get("notes", [])),
    )
