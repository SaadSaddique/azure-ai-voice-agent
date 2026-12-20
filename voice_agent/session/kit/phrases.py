"""Phrase lists: words the recogniser should expect for the question the agent just asked.

Azure Speech has no text prompt; a phrase list biases recognition toward known words instead.
The list is built per turn from the agent's last reply: the stage it asked about (a date, a
number, an email…) and the catalogue names it offered (menu groups, menus, dishes from the
``ui`` block of the /chat response). Nothing here changes what the agent decides.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, datetime
from typing import Any

MAX_PHRASES = 400  # the service accepts more, but long lists dilute the bias

BASE = ["catering", "menu catering", "buffet", "bento", "high tea", "halal", "vegetarian",
        "self-collect", "self collect", "delivery", "confirm", "skip", "Singapore"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
NUMBER_WORDS = ["guests", "people", "pax", "persons", "hundred", "thousand"]
EMAIL_WORDS = ["at", "dot", "dot com", "gmail.com", "hotmail.com", "outlook.com", "yahoo.com", "icloud.com",
               "underscore", "dash"]
TIME_WORDS = ["a.m.", "p.m.", "noon", "o'clock", "half past", "quarter past", "quarter to", "breakfast", "lunch",
              "dinner", "tea time"]
YES_NO = ["yes", "no", "yes please", "no thanks", "skip"]

DATE_STAGES = {"event_date", "delivery_date"}
TIME_STAGES = {"eating_time", "delivery_time_from"}
STAGE_WORDS: dict[str, list[str]] = {
    "order_type": ["menu catering", "start an order", *YES_NO],
    "contact_type": ["myself", "personal", "individual", "company", "for my company", "for myself"],
    "customer_email": EMAIL_WORDS,
    "packs_count": NUMBER_WORDS,
    "delivery_type": ["delivery", "deliver", "self-collect", "self collect", "collect it myself", "pick up"],
    "billing_postal_code": ["postal code"],
    "billing_phone": ["plus six five", "phone number"],
    "delivery_address": ["same as billing address", "same as billing"],
    "delivery_postal_code": ["postal code"],
    "delivery_phone": ["plus six five", "phone number"],
    "lift_available": YES_NO,
    "complete": ["confirm", "confirm the order", "change", "change the date", "change guests"],
}


def date_words(today: date | None = None) -> list[str]:
    """Months, the next two years in digits and in words, and common date wording."""
    year = (today or datetime.now().astimezone().date()).year
    years = [str(year), str(year + 1)]
    spoken_years = [f"twenty {_tens(y % 100)}" for y in (year, year + 1)]
    month_years = [f"{month} {y}" for y in years for month in MONTHS]
    return [*MONTHS, *years, *spoken_years, *month_years, "next week", "next month", "this month", "the first",
            "the fifteenth", "the thirtieth", "end of", "middle of", "mid"]


def _tens(number: int) -> str:
    words = {20: "twenty", 21: "twenty-one", 22: "twenty-two", 23: "twenty-three", 24: "twenty-four",
             25: "twenty-five", 26: "twenty-six", 27: "twenty-seven", 28: "twenty-eight", 29: "twenty-nine",
             30: "thirty"}
    return words.get(number, str(number))


def catalogue_names(ui: Mapping[str, Any] | None) -> list[str]:
    """Names the agent just offered: cards (groups, menus) and dishes, as labels and display names."""
    if not ui:
        return []
    names: list[str] = []
    for card in ui.get("cards") or []:
        names += [str(card.get("value") or ""), str(card.get("title") or "")]
    for section in ui.get("sections") or []:
        names += [str(dish.get("label") or "") for dish in section.get("dishes") or []]
    return [name.replace("_", " ") for name in names if name]


def phrases_for(stage: str | None, ui: Mapping[str, Any] | None = None, today: date | None = None) -> list[str]:
    """The phrase list for the customer's next answer (unique, base words first, capped)."""
    words: list[str] = list(BASE)
    if stage in DATE_STAGES:
        words += date_words(today)
    if stage in TIME_STAGES:
        words += TIME_WORDS
    words += STAGE_WORDS.get(stage or "", [])
    words += catalogue_names(ui)
    return _unique(words)[:MAX_PHRASES]


def _unique(words: Iterable[str]) -> list[str]:
    seen: dict[str, str] = {}
    for word in words:
        key = " ".join(word.lower().split())
        if key and key not in seen:
            seen[key] = word.strip()
    return list(seen.values())
