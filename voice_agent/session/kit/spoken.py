"""Turns the agent's chat reply into something pleasant to hear.

Presentation only, like the web ``ui`` blocks: the facts come from the agent's reply unchanged.
Lists are read as one sentence and long lists are shortened ("…and 9 more"), catalogue codes are
made speakable, chat-only hints (such as "say show more") are dropped, and a phrase already read
in the same reply is not read again.
"""

from __future__ import annotations

import re

MAX_SPOKEN_ITEMS = 5
_LIST_ITEM = re.compile(r"^\s*(?:[•\-*]|\d+\.)\s+(.*)$")
_CHAT_ONLY = re.compile(r"\s*\(say \"[^\"]*\"\)|…and \d+ more \(say \"show more\"\)\.?", re.IGNORECASE)
_PER_PAX = re.compile(r"\$(\d+(?:\.\d+)?)\s*/\s*pax", re.IGNORECASE)
_AMOUNT = re.compile(r"\$(\d+(?:\.\d+)?)")
_CODE_PRICE = re.compile(r"_\$(\d+(?:\.\d+)?)\b")  # a price inside a catalogue code: AUTUMN_MAPLE_$34.80
_DOUBLE_POSSESSIVE = re.compile(r"\b(your|our)\s+(?:my|your|our|his|her|their)\b", re.IGNORECASE)


def _drop_repeated_price(text: str) -> str:
    """A code's price is dropped when the same amount is read in the same line anyway."""
    amounts = [float(a) for a in _AMOUNT.findall(text)]
    return _CODE_PRICE.sub(lambda m: "" if amounts.count(float(m.group(1))) > 1 else m.group(0), text)


def speakable(text: str) -> str:
    """Catalogue labels and facts in words a voice reads well."""
    text = _PER_PAX.sub(r"$\1 per guest", _drop_repeated_price(text))
    text = re.sub(r"(\d)\+(\d)", r"\1 plus \2", text)  # "10+1" menus
    text = text.replace("_", " ").replace("·", ",").replace("—", ",").replace('"', "")
    text = _DOUBLE_POSSESSIVE.sub(r"\1", text)  # "for your my friend wedding": the customer's words quoted
    text = re.sub(r"\s+,", ",", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def _join(items: list[str], limit: int) -> str:
    shown, rest = items[:limit], len(items) - limit
    if rest > 0:
        return ", ".join(shown) + f", and {rest} more."
    if len(shown) == 1:
        return shown[0] + "."
    return ", ".join(shown[:-1]) + f" and {shown[-1]}."


def _said(phrase: str, spoken: str) -> bool:
    """A phrase of two or more words already read in this reply (single words like "No" are kept)."""
    phrase = phrase.strip(" .").lower()
    return len(phrase.split()) > 1 and re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", spoken) is not None


def _without_repeats(line: str, spoken: str) -> str:
    """'Label: a, b, c' without the parts already read; '' when nothing new is left."""
    label, sep, value = line.rpartition(": ") if ": " in line else ("", "", line)
    parts = value.split(", ")
    new = [part for part in parts if not _said(part, spoken)]
    if len(new) == len(parts):
        return line
    return f"{label}{sep}{', '.join(new)}" if new else ""


def to_spoken(reply: str, limit: int = MAX_SPOKEN_ITEMS) -> str:
    """One flowing text: list runs become a sentence, everything else is kept in order."""
    sentences: list[str] = []
    items: list[str] = []
    for raw in _CHAT_ONLY.sub("", reply).splitlines():
        match = _LIST_ITEM.match(raw)
        if match:
            items.append(speakable(match.group(1)).rstrip("."))
            continue
        if items:
            sentences.append(_join(items, limit))
            items = []
        line = _without_repeats(speakable(raw), " ".join(sentences).lower())
        if line:
            sentences.append(line if line.endswith((".", "?", "!", ":")) else line + ".")
    if items:
        sentences.append(_join(items, limit))
    return " ".join(sentences)
