"""Orchestration: from an incoming email to a decision, a new case state and an outgoing message.

Order of steps (each one is explained in the per-email output under "steps"):
  1. de-duplicate        rules
  2. thread matching     rules (In-Reply-To header -> open case)
  3. classify + extract  LLM (or the offline stand-in)
  4. normalise + check   rules
  5. decide              rules
  6. price               price API client with retry
  7. reply               templates
"""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from typing import Optional

from .extractor import Extractor
from .models import Action, Case, Category, State, TransportRequest
from .price_api import PriceClient
from .replies import clarification_email, quote_email
from .rules import hinted_week, normalise

MIN_CONFIDENCE = 0.8          # below this the model's reading is not trusted -> human
MAX_CLARIFICATION_ROUNDS = 2  # after this many follow-ups without success -> human


class Pipeline:
    def __init__(self, extractor: Extractor, price_client: PriceClient, today: date):
        self.extractor = extractor
        self.price_client = price_client
        self.today = today
        self.seen_message_ids: dict[str, str] = {}      # message id -> email id that first used it
        self.seen_fingerprints: dict[str, str] = {}
        self.cases: dict[str, Case] = {}
        self.case_by_message: dict[str, str] = {}       # any message id in a thread -> case id
        self._counter = 0

    # ------------------------------------------------------------------ entry point
    def process(self, email: dict) -> dict:
        out = {"email_id": email["id"], "from": email["from"], "subject": email["subject"],
               "body": email["body"], "steps": []}

        # 1. de-duplicate ------------------------------------------------------------
        fingerprint = hashlib.sha256(f"{email['from']}|{email['subject']}|{email['body']}".encode()).hexdigest()
        duplicate_of = self.seen_message_ids.get(email["message_id"]) or self.seen_fingerprints.get(fingerprint)
        if duplicate_of:
            out.update(classification=None, extracted=None, case_id=self.case_by_message.get(email["message_id"]),
                       decision={"action": Action.IGNORE_DUPLICATE.value,
                                 "reason": f"Same Message-ID/content as email {duplicate_of}; already processed, "
                                           "so no second price call and no second reply."},
                       state=State.DUPLICATE_IGNORED.value, outbound=None)
            out["steps"].append("dedupe: duplicate detected")
            return out
        self.seen_message_ids[email["message_id"]] = email["id"]
        self.seen_fingerprints[fingerprint] = email["id"]
        out["steps"].append("dedupe: new message")

        # 2. thread matching -----------------------------------------------------------
        open_case = None
        if email.get("in_reply_to"):
            open_case = self.cases.get(self.case_by_message.get(email["in_reply_to"], ""))
            out["steps"].append(f"thread: reply to {email['in_reply_to']} -> "
                                + (f"case {open_case.case_id} ({open_case.state.value})" if open_case else "no open case"))

        # 3. classify + extract (LLM step) ------------------------------------------
        try:
            ex = self.extractor.extract(email["subject"], email["body"], is_thread_reply=open_case is not None)
        except Exception as e:  # model down, malformed JSON, ... -> never guess
            case = self._new_case(email, "en", [])
            return self._handover(out, case, f"Extraction failed ({e}); a person reads the email.")
        out["classification"] = {"category": ex.category.value, "language": ex.language,
                                 "confidence": ex.confidence, "notes": ex.notes}
        out["extracted"] = [vars(r) for r in ex.requests]
        out["steps"].append(f"extract: {ex.category.value}, {len(ex.requests)} request(s), language {ex.language}")

        if ex.confidence < MIN_CONFIDENCE:
            case = open_case or self._new_case(email, ex.language, [])
            return self._handover(out, case, f"Model confidence {ex.confidence:.2f} below {MIN_CONFIDENCE}.")

        # 3a. not a price topic -> human (with routing hint)
        if ex.category == Category.OTHER:
            case = self._new_case(email, ex.language, [])
            invoice = re.search(r"rechnung|invoice|gutschrift", email["body"] + email["subject"], re.I)
            queue = "accounting" if invoice else "customer_service"
            return self._handover(out, case, "Not a price request, so there is nothing to price or ask. "
                                             f"Forwarded to a person in the {queue} queue.", queue=queue)

        # 3b. answer to our follow-up -> merge into the open case
        if ex.category == Category.CLARIFICATION_REPLY:
            if not open_case or open_case.state != State.WAITING_FOR_CUSTOMER:
                case = open_case or self._new_case(email, ex.language, [])
                return self._handover(out, case, "Looks like a reply, but there is no open question in this "
                                                 "thread to attach it to.")
            return self._merge_reply(out, open_case, email, ex)

        # 3c. new price request
        requests = [normalise(r, self.today) for r in ex.requests]
        case = self._new_case(email, ex.language, requests)
        out["steps"].append("normalise: " + "; ".join(self._describe(r) for r in requests) if requests
                            else "normalise: no route, date or weight found")

        if ex.refers_to_previous:
            return self._ask_about_previous(out, case, email)
        if not requests:
            return self._handover(out, case, "Price-related, but no transport details found at all.")
        return self._decide(out, case)

    # ------------------------------------------------------------------ decisions
    def _decide(self, out: dict, case: Case) -> dict:
        blocking = [(i, r.issues) for i, r in enumerate(case.requests) if r.issues]
        if blocking:
            details = "; ".join(f"request {i + 1}: {', '.join(issues)}" for i, issues in blocking)
            return self._handover(out, case, f"Values present but not usable ({details}). A person checks "
                                             "rather than the system asking the customer something odd.")
        incomplete = [r for r in case.requests if r.missing()]
        if incomplete:
            return self._ask_customer(out, case, incomplete)
        return self._price(out, case)

    def _ask_customer(self, out: dict, case: Case, incomplete: list[TransportRequest],
                      suggestion: Optional[TransportRequest] = None, reason: Optional[str] = None) -> dict:
        rounds = sum(1 for h in case.history if h["event"] == "asked_customer")
        if rounds >= MAX_CLARIFICATION_ROUNDS:
            return self._handover(out, case, f"Still incomplete after {rounds} follow-up questions.")
        missing = sorted({f for r in incomplete for f in r.missing()})
        reason = reason or (f"Required fields missing: {', '.join(missing)}."
                            + (" 'next week' is not an exact pick-up date." if any(r.pickup_hint for r in incomplete) else ""))
        case.state = State.WAITING_FOR_CUSTOMER
        case.log("asked_customer", missing=missing)
        outbound_id = f"<q-{case.case_id}-{rounds + 1}@lkw-walter.example>"
        self.case_by_message[outbound_id] = case.case_id
        out.update(case_id=case.case_id, decision={"action": Action.ASK_CUSTOMER.value, "reason": reason},
                   requests=[r.to_dict() for r in case.requests], state=case.state.value,
                   outbound={"to": case.customer, "message_id": outbound_id, "language": case.language,
                             "body": clarification_email(incomplete, case.language, suggestion)})
        return out

    def _ask_about_previous(self, out: dict, case: Case, email: dict) -> dict:
        previous = self._last_request_of(email["from"], exclude=case.case_id)
        if not case.requests:
            case.requests = [TransportRequest()]
        reason = ("Customer writes 'same route as last time' and gives no route, date or weight. The system does "
                  "not guess which earlier transport is meant.")
        if previous:
            reason += (f" History shows {previous.origin} → {previous.destination} from this sender; it is offered "
                       "as a question to confirm, not used as a fact.")
        return self._ask_customer(out, case, case.requests, suggestion=previous, reason=reason)

    def _merge_reply(self, out: dict, case: Case, email: dict, ex) -> dict:
        self.case_by_message[email["message_id"]] = case.case_id
        case.message_ids.append(email["message_id"])
        received = datetime.fromisoformat(email["received_at"]).date()
        if len(ex.requests) != 1 or len(case.requests) != 1:
            return self._handover(out, case, "Reply cannot be matched unambiguously to one open request.")
        new, target = normalise(ex.requests[0], self.today), case.requests[0]
        conflicts = [f for f in ("origin", "destination", "pickup_date", "weight_kg")
                     if getattr(new, f) and getattr(target, f) and getattr(new, f) != getattr(target, f)]
        if conflicts:
            return self._handover(out, case, f"Reply contradicts earlier details ({', '.join(conflicts)}).")
        for f in ("origin", "destination", "pickup_date", "weight_kg"):
            if getattr(new, f) and not getattr(target, f):
                setattr(target, f, getattr(new, f))
        target.issues = new.issues
        note = ""
        week = hinted_week(target.pickup_hint, self._first_received(case, received))
        if target.pickup_date and week:
            inside = week[0] <= date.fromisoformat(target.pickup_date) <= week[1]
            note = (f" Date {target.pickup_date} fits the earlier hint '{target.pickup_hint}'."
                    if inside else f" Note: {target.pickup_date} is outside '{target.pickup_hint}'; the exact date wins.")
        case.log("merged_reply", email=email["id"])
        out["steps"].append(f"merge: reply added to case {case.case_id} -> {self._describe(target)}.{note}")
        return self._decide(out, case)

    def _price(self, out: dict, case: Case) -> dict:
        case.state = State.READY_FOR_PRICING
        calls = []
        for r in case.requests:
            body = {"from": r.origin, "to": r.destination, "pickupDate": r.pickup_date, "weightKg": r.weight_kg}
            res = self.price_client.get_price(body, self.today)
            calls.append({"request": body, "attempts": res.attempts, "ok": res.ok,
                          "response": res.quote, "error": res.error})
        out["price_calls"] = calls
        out["requests"] = [r.to_dict() for r in case.requests]
        out["case_id"] = case.case_id

        failed = [c for c in calls if not c["ok"]]
        if not failed:
            case.quotes = [c["response"] for c in calls]
            case.state = State.QUOTED
            case.log("quoted", prices=[q["price"] for q in case.quotes])
            retried = sum(len(c["attempts"]) - 1 for c in calls)
            reason = (f"All {len(case.requests)} request(s) complete and valid; price API returned "
                      f"{len(calls)} valid quote(s)." + (f" Recovered from {retried} temporary 503 error(s) by retrying." if retried else ""))
            out.update(decision={"action": Action.GET_PRICE.value, "reason": reason}, state=case.state.value,
                       outbound={"to": case.customer, "language": case.language,
                                 "body": quote_email(case.requests, case.quotes, case.language)})
            return out

        if all(c["attempts"][-1]["status"] == 503 for c in failed):
            # Temporary outage: do not answer half an email, do not invent a price. Queue and retry later.
            case.state = State.PRICING_DEFERRED
            case.log("pricing_deferred", failed=len(failed))
            ok_count = len(calls) - len(failed)
            out.update(decision={"action": Action.GET_PRICE.value,
                                 "reason": f"Price service unavailable (503) after {self.price_client.max_attempts} "
                                           f"attempts for {len(failed)} of {len(calls)} request(s)"
                                           + (f" ({ok_count} priced OK, held back so the customer gets one complete answer)"
                                              if ok_count else "")
                                           + ". Queued for automatic retry in 15 min; a person takes over if it is "
                                             "still failing after 2 h or the pick-up is close."},
                       state=case.state.value, outbound=None,
                       retry={"next_attempt_in_min": 15, "escalate_to_human_after_h": 2})
            return out

        return self._handover(out, case, "Price API rejected the request: "
                                         + "; ".join(c["error"] for c in failed) + ". A person checks it.")

    def retry_deferred(self) -> list[dict]:
        """Retry worker: re-price every case that was parked because the price service was down."""
        results = []
        for case in self.cases.values():
            if case.state == State.PRICING_DEFERRED:
                out = {"email_id": f"retry:{case.case_id}", "from": case.customer, "subject": "(retry worker)",
                       "steps": [f"retry: case {case.case_id} was waiting for the price service"]}
                results.append(self._price(out, case))
        return results

    def _handover(self, out: dict, case: Case, reason: str, queue: str = "sales") -> dict:
        case.state = State.HUMAN_REVIEW
        case.log("handover", reason=reason, queue=queue)
        out.update(case_id=case.case_id, decision={"action": Action.HANDOVER_TO_HUMAN.value, "reason": reason},
                   state=case.state.value, outbound=None, handover_queue=queue)
        out.setdefault("classification", None)
        out.setdefault("extracted", None)
        return out

    # ------------------------------------------------------------------ helpers
    def _new_case(self, email: dict, language: str, requests: list[TransportRequest]) -> Case:
        self._counter += 1
        case = Case(case_id=f"C{self._counter:03d}", customer=email["from"], language=language,
                    message_ids=[email["message_id"]], requests=requests)
        case.received_at = email["received_at"]
        self.cases[case.case_id] = case
        self.case_by_message[email["message_id"]] = case.case_id
        return case

    def _first_received(self, case: Case, fallback: date) -> date:
        ts = getattr(case, "received_at", None)
        return datetime.fromisoformat(ts).date() if ts else fallback

    def _last_request_of(self, sender: str, exclude: str) -> Optional[TransportRequest]:
        for case in reversed(list(self.cases.values())):
            if case.case_id != exclude and case.customer == sender:
                for r in case.requests:
                    if r.origin and r.destination:
                        return r
        return None

    @staticmethod
    def _describe(r: TransportRequest) -> str:
        bits = [f"{r.origin or '?'} → {r.destination or '?'}", r.pickup_date or "date ?",
                f"{r.weight_kg} kg" if r.weight_kg else "weight ?"]
        if r.issues:
            bits.append("issues: " + ", ".join(r.issues))
        return ", ".join(bits)
