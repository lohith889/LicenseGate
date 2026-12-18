"""Pure detector for personal data in an outbound vendor request.

Used when a vendor's approved policy has ``pii_allowed: false``. It reads the query and body
text only: no model call, no network, no disk. It reports TYPES, never the matched values, so
findings and logs cannot carry the data. It is pattern based and will miss names and free text
(a name alone is not detected); it is a guard against obvious identifiers, not a guarantee.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import unquote

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
# International (+ prefix) or clearly formatted national numbers; bare digit runs and
# decimals such as coordinates do not match.
_PHONE = re.compile(
    r"(?<![\w.])(?:\+\d[\d\s().-]{8,16}\d|\(\d{3}\)\s?\d{3}-\d{4}|\d{3}-\d{3}-\d{4})(?![\w.])")
_CARD = re.compile(r"(?<![\d.])(?:\d[ -]?){12,18}\d(?![\d.])")


def _luhn(digits: str) -> bool:
    total, flip = 0, False
    for ch in reversed(digits):
        n = int(ch)
        if flip:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
        flip = not flip
    return total % 10 == 0


def find_pii(parts: Iterable[str | bytes]) -> list[str]:
    """Return the sorted PII types (``email``, ``phone``, ``card``) found in ``parts``."""
    found: set[str] = set()
    for part in parts:
        text = part.decode("utf-8", "ignore") if isinstance(part, bytes) else part
        text = unquote(text)
        if _EMAIL.search(text):
            found.add("email")
        if _PHONE.search(text):
            found.add("phone")
        for m in _CARD.finditer(text):
            digits = re.sub(r"\D", "", m.group())
            if 13 <= len(digits) <= 19 and _luhn(digits):
                found.add("card")
    return sorted(found)
