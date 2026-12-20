"""Spoken forms → written forms before the text goes to the Menu Agent (voice channel only).

On the phone people say "alex at the rate gmail dot com" or "zero one seven nine two nine"; the agent
expects "alex@gmail.com" and "017929".
The written form is restored here, only for the question where it applies (the agent's understanding
is unchanged; this is the voice channel's counterpart of ``spoken.py``). Measured the
recogniser wrote "Monib add the rate gmail dot com" and the agent could not find an email.
"""

from __future__ import annotations

import re

EMAIL_STAGES = {"customer_email"}
_AT = re.compile(r"\s*(?:@\s*rate(?:\s+of)?|(?:at|add|and)\s+the\s+rate(?:\s+of)?|at\s+rate|at\s+sign|@)\s*",
                 re.IGNORECASE)
_PLAIN_AT = re.compile(r"\s+at\s+(?=(?:g\s?mail|hotmail|yahoo|outlook|icloud|live|[a-z0-9-]+\s+dot\s+[a-z]))",
                       re.IGNORECASE)
_DOT = re.compile(r"\s*(?:\bdot\b|\.)\s*(?=[a-z0-9])", re.IGNORECASE)
_WORDS = [(re.compile(r"\bunderscore\b", re.IGNORECASE), "_"), (re.compile(r"\b(?:dash|hyphen)\b", re.IGNORECASE), "-"),
          (re.compile(r"\bg\s+mail\b", re.IGNORECASE), "gmail")]
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def spoken_email(text: str) -> str:
    """'Alex at the rate gmail dot com' → 'Alex@gmail.com' (other words unchanged)."""
    for pattern, written in _WORDS:
        text = pattern.sub(written, text)
    text = _AT.sub("@", text)
    text = _PLAIN_AT.sub("@", text)
    if "@" not in text:
        return text
    head, _, tail = text.partition("@")
    domain = _DOT.sub(".", tail)                               # "gmail dot com" → "gmail.com"
    head = re.sub(r"\s+dot\s+", ".", head, flags=re.IGNORECASE)  # "alex dot tan" → "alex.tan"
    head = re.sub(r"\s*([_-])\s*", r"\1", head)                  # "alex _ r" → "alex_r"
    words = head.split()
    user, prefix = (words[-1], " ".join(words[:-1])) if words else ("", "")
    email = f"{user}@{domain}"
    match = _EMAIL.search(email)
    if match:
        found = match.group(0).rstrip(".").lower()
        rest = email[match.end():]
        email = found + rest
    return f"{prefix} {email}".strip()


DIGIT_STAGES = {"billing_postal_code", "billing_phone", "delivery_postal_code", "delivery_phone"}
# Free text with numbers in it: only a run of two or more number words becomes digits ("one zero one" → 101),
# so a single word that is part of a name ("One North") is left alone.
NUMBER_STAGES = {"billing_address", "delivery_address"}
_DIGITS = {"zero": "0", "oh": "0", "o": "0", "nought": "0", "one": "1", "two": "2", "three": "3", "four": "4",
           "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10"}
_REPEAT = {"double": 2, "triple": 3}


_TENS = {"twenty": 2, "thirty": 3, "forty": 4, "fifty": 5, "sixty": 6, "seventy": 7, "eighty": 8, "ninety": 9}
_UNITS = {w: d for w, d in _DIGITS.items() if len(d) == 1 and d != "0" and w not in {"oh", "o", "nought"}}
_PAIR = re.compile(rf"\b({'|'.join(_TENS)})(?:[\s-]+({'|'.join(_UNITS)}))?\b", re.IGNORECASE)


def _pairs(text: str) -> str:
    """'seventy nine' → '79', 'twenty' → '20' (people read postal codes in pairs)."""
    return _PAIR.sub(lambda m: f"{_TENS[m.group(1).lower()]}{_UNITS[m.group(2).lower()] if m.group(2) else '0'}",
                     text)


def spoken_digits(text: str, min_words: int = 1) -> str:
    """'Zero one seven nine, double two.' → '017922' (digit words, digits, double/triple; nothing else).

    Only for questions whose answer is a string of digits (postal code, phone number). Runs of digits are
    joined; other words are kept, so "my code is one two three" → "my code is 123".
    """
    tokens = re.findall(r"[A-Za-z]+|\d+|[^\sA-Za-z\d]", _pairs(text).replace("-", " "))
    out: list[str] = []
    run, words = "", []
    repeat = 1

    def close_run() -> None:
        nonlocal run, words
        numbers = [w for w in words if w not in {",", "."}]
        if run and len(numbers) < min_words:
            out.extend(words)
        elif run:
            out.append(run)
            if min_words > 1 and words[-1] in {",", "."}:
                out.append(words[-1])  # free text keeps its punctuation
        run, words = "", []

    for index, token in enumerate(tokens):
        word = token.lower()
        if min_words > 1 and index and token[:1].isupper() and word in _DIGITS:
            word = ""  # free text: a capitalised number word mid-sentence is part of a name ("One North")
        if word in _REPEAT:
            repeat = _REPEAT[word]
            words.append(token)
            continue
        digits = _DIGITS.get(word) or (token if token.isdigit() else None)
        if digits is not None:
            run += digits * repeat
            words.append(token)
        elif token in {",", "."} and run:
            words.append(token)  # "one two, three" stays one number
        else:
            close_run()
            if repeat > 1:
                out.append({2: "double", 3: "triple"}[repeat])
            out.append(token)
        repeat = 1
    close_run()
    return re.sub(r"\s+([,.!?])", r"\1", " ".join(out)).strip()


def for_agent(text: str, stage: str | None) -> str:
    """The text the agent receives for an answer to the question ``stage``."""
    if stage in EMAIL_STAGES:
        return spoken_email(text)
    if stage in DIGIT_STAGES:
        return spoken_digits(text)
    if stage in NUMBER_STAGES:
        return spoken_digits(text, min_words=2)
    return text
