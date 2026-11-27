"""Data structures shared by all pipeline steps."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Optional


class Category(str, Enum):
    PRICE_REQUEST = "price_request"
    CLARIFICATION_REPLY = "clarification_reply"   # answer to one of our follow-up questions
    OTHER = "other"


class Action(str, Enum):
    GET_PRICE = "get_price"
    ASK_CUSTOMER = "ask_customer"
    HANDOVER_TO_HUMAN = "handover_to_human"
    IGNORE_DUPLICATE = "ignore_duplicate"


class State(str, Enum):
    RECEIVED = "received"
    DUPLICATE_IGNORED = "duplicate_ignored"
    WAITING_FOR_CUSTOMER = "waiting_for_customer"
    READY_FOR_PRICING = "ready_for_pricing"
    PRICING_DEFERRED = "pricing_deferred"         # price service down, retry queued
    QUOTED = "quoted"                             # price sent to customer
    HUMAN_REVIEW = "human_review"


REQUIRED_FIELDS = ("origin", "destination", "pickup_date", "weight_kg")


@dataclass
class RawRequest:
    """One transport request as the extractor (LLM or rules) read it. Values are raw strings."""
    origin: Optional[str] = None
    destination: Optional[str] = None
    pickup_date: Optional[str] = None       # as written, e.g. "14.10." or "2026-10-14"
    pickup_hint: Optional[str] = None       # vague timing, e.g. "next week"
    weight: Optional[str] = None            # as written, e.g. "24 t"


@dataclass
class Extraction:
    category: Category
    language: str                            # "de" | "en" | ...
    requests: list[RawRequest]
    refers_to_previous: bool = False         # "same route as last time"
    confidence: float = 1.0
    notes: list[str] = field(default_factory=list)


@dataclass
class TransportRequest:
    """A normalised request. Field values are validated by rules, never by the LLM."""
    origin: Optional[str] = None
    destination: Optional[str] = None
    pickup_date: Optional[str] = None       # ISO yyyy-mm-dd
    pickup_hint: Optional[str] = None
    weight_kg: Optional[int] = None
    issues: list[str] = field(default_factory=list)

    def missing(self) -> list[str]:
        return [f for f in REQUIRED_FIELDS if getattr(self, f) in (None, "")]

    def is_complete(self) -> bool:
        return not self.missing() and not self.issues

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Case:
    """A customer conversation that can span several emails (thread)."""
    case_id: str
    customer: str
    language: str
    message_ids: list[str]
    requests: list[TransportRequest]
    state: State = State.RECEIVED
    quotes: list[dict] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)   # audit trail: what happened and why

    def log(self, event: str, **details) -> None:
        self.history.append({"event": event, **details})
