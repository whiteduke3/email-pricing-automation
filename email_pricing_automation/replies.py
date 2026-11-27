"""Customer-facing texts. Template-based: prices and dates are inserted by code, never written by the LLM.

(An LLM could polish the wording of follow-up questions; the facts in them still come from here.)
"""
from __future__ import annotations

from datetime import date

from .models import TransportRequest

FIELD_NAMES = {
    "de": {"origin": "Abholort", "destination": "Zielort", "pickup_date": "genaues Abholdatum",
           "weight_kg": "Gewicht"},
    "en": {"origin": "pick-up location", "destination": "destination", "pickup_date": "exact pick-up date",
           "weight_kg": "weight"},
}


def _lang(language: str) -> str:
    return language if language in FIELD_NAMES else "en"


def _fmt_date(iso: str, lang: str) -> str:
    d = date.fromisoformat(iso)
    return d.strftime("%d.%m.%Y") if lang == "de" else d.strftime("%d %b %Y")


def _fmt_price(value: float, lang: str) -> str:
    s = f"{value:,.2f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".") + " EUR" if lang == "de" else f"EUR {s}"


# Locations are stored under one canonical name; customers see the name in their language.
DISPLAY_NAMES = {"en": {"Mailand": "Milan", "Antwerpen": "Antwerp", "Wien": "Vienna"}}


def _place(name: str | None, lang: str) -> str:
    return DISPLAY_NAMES.get(lang, {}).get(name, name) if name else "?"


def _route(r: TransportRequest, lang: str) -> str:
    parts = [f"{_place(r.origin, lang)} → {_place(r.destination, lang)}"]
    if r.pickup_date:
        parts.append(("Abholung " if lang == "de" else "pick-up ") + _fmt_date(r.pickup_date, lang))
    if r.weight_kg:
        parts.append(f"{r.weight_kg / 1000:g} t")
    return ", ".join(parts)


def quote_email(requests: list[TransportRequest], quotes: list[dict], language: str) -> str:
    lang = _lang(language)
    lines = []
    for r, q in zip(requests, quotes):
        price, valid = _fmt_price(q["price"], lang), _fmt_date(q["validUntil"], lang)
        if lang == "de":
            lines.append(f"- {_route(r, lang)}: {price} (gültig bis {valid})")
        else:
            lines.append(f"- {_route(r, lang)}: {price} (valid until {valid})")
    if lang == "de":
        return ("Guten Tag,\n\nvielen Dank für Ihre Anfrage. Gerne bieten wir Ihnen an:\n\n"
                + "\n".join(lines) + "\n\nZur Buchung antworten Sie bitte einfach auf diese E-Mail.\n\n"
                "Freundliche Grüße\nLKW WALTER")
    return ("Hello,\n\nthank you for your request. Here is our offer:\n\n" + "\n".join(lines)
            + "\n\nTo book, simply reply to this email.\n\nKind regards\nLKW WALTER")


def clarification_email(requests: list[TransportRequest], language: str,
                        suggestion: TransportRequest | None = None) -> str:
    lang = _lang(language)
    names = FIELD_NAMES[lang]
    blocks = []
    for r in requests:
        wanted = [names[f] for f in r.missing()]
        if r.pickup_hint and "pickup_date" in r.missing():
            hint = f" (Sie schrieben „{r.pickup_hint}“)" if lang == "de" else f' (you wrote "{r.pickup_hint}")'
            wanted = [w + hint if w == names["pickup_date"] else w for w in wanted]
        label = _route(r, lang) if (r.origin or r.destination) else ""
        blocks.append((f"{label}: " if label else "") + ", ".join(wanted))

    if lang == "de":
        text = "Guten Tag,\n\nvielen Dank für Ihre Anfrage. Für ein Angebot benötigen wir noch:\n\n"
        text += "\n".join(f"- {b}" for b in blocks)
        if suggestion:
            text += (f"\n\nMeinen Sie die Strecke {suggestion.origin} → {suggestion.destination} "
                     "wie bei Ihrer letzten Anfrage? Bitte bestätigen Sie die Strecke kurz.")
        return text + "\n\nFreundliche Grüße\nLKW WALTER"
    text = "Hello,\n\nthank you for your request. To send you a price we still need:\n\n"
    text += "\n".join(f"- {b}" for b in blocks)
    if suggestion:
        text += (f"\n\nDo you mean {_place(suggestion.origin, lang)} → {_place(suggestion.destination, lang)}, as in your last request? "
                 "Please confirm the route.")
    return text + "\n\nKind regards\nLKW WALTER"
