"""Hints that a file holds personal data. Patterns only: nothing is blocked, nothing is kept but
a count per type, and both false alarms and misses are expected.

Every pattern has bounded repeats and no two ways to read the same characters, so a long hostile
text costs time in proportion to its length.
"""

import re
from collections.abc import Iterable

EMAIL = re.compile(
    r"(?<![\w.%+-])[A-Za-z0-9._%+-]{1,64}@(?:[A-Za-z0-9-]{1,63}\.){1,8}[A-Za-z]{2,24}(?![\w-])"
)
# An international number needs its "+". Without one, only the 3-3-4 shape with separators.
PHONE = re.compile(
    r"(?<![\w+])\+\d{1,3}[ .-]?(?:\(\d{1,4}\)[ .-]?)?\d(?:[ .-]?\d){6,11}(?!\w)"
    r"|(?<![\w+.-])(?:\(\d{3}\) ?|\d{3}[ .-])\d{3}[ .-]\d{4}(?![\w-]|\.\d)"
)
# Card networks in common use start with 2 to 6.
CARD = re.compile(r"(?<![\w+.-])[2-6](?:[ -]?\d){12,18}(?![\w-]|\.\d)")
IBAN = re.compile(
    r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}"
    r"(?:(?: [A-Z0-9]{4}){2,7}(?: [A-Z0-9]{1,3})?|[A-Z0-9]{11,30})(?![A-Za-z0-9])"
)


def _luhn(digits: str) -> bool:
    total = 0
    for i, c in enumerate(reversed(digits)):
        n = int(c) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def _iban_prefix(found: str) -> str | None:
    """The IBAN at the start of a match. A grouped match can have swallowed the next short word,
    so trailing groups are dropped until the checksum holds."""
    parts = found.split(" ")
    while parts:
        value = "".join(parts)
        if 15 <= len(value) <= 34:
            moved = value[4:] + value[:4]
            if int("".join(str(int(c, 36)) for c in moved)) % 97 == 1:
                return value
        parts.pop()
    return None


def count(texts: Iterable[str]) -> dict[str, int]:
    """How many different values of each type these texts hold. Types with none are left out."""
    found: dict[str, set[str]] = {"email": set(), "phone": set(), "card": set(), "iban": set()}
    for text in texts:
        found["email"].update(m.group().lower() for m in EMAIL.finditer(text))
        spans = []
        for m in IBAN.finditer(text):
            if (value := _iban_prefix(m.group())) is not None:
                found["iban"].add(value)
                spans.append(m.span())
        for start, end in reversed(spans):  # their digits are not also a card or a phone number
            text = text[:start] + "|" + text[end:]
        cards = []
        for m in CARD.finditer(text):
            digits = re.sub(r"[ -]", "", m.group())
            if _luhn(digits):
                found["card"].add(digits)
                cards.append(m.span())
        for start, end in reversed(cards):
            text = text[:start] + "|" + text[end:]
        found["phone"].update(re.sub(r"\D", "", m.group()) for m in PHONE.finditer(text))
    return {kind: len(values) for kind, values in found.items() if values}
