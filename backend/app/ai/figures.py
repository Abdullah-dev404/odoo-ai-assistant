"""Check that the figures in an answer really came from Odoo."""

import re
from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal

# A number, with thousands separators and decimals, that is not part of a word, date or reference.
_NUMBER = re.compile(r"(?<![\w/.,-])[-\u2212]?(\d+(?:,\d{2,3})*(?:\.\d+)?)(?![\w/]|[-.,]\d)")
_IN_SOURCE = re.compile(r"\d+(?:,\d{2,3})*(?:\.\d+)?")


def _value(token: str) -> Decimal:
    return Decimal(token.replace(",", ""))


def unsupported_figures(answer: str, sources: Iterable[str]) -> list[str]:
    """Figures in `answer` that appear in none of `sources` (tool results, user messages).

    Small whole numbers and plain years are skipped: they are mostly counts and dates.
    An amount may be shown without its decimals, but only correctly rounded.
    """
    known: set[Decimal] = set()
    for source in sources:
        for token in _IN_SOURCE.findall(source):
            value = _value(token)
            known |= {value, value.quantize(Decimal(1), ROUND_HALF_UP)}
    missing = []
    for token in _NUMBER.findall(answer):
        value = _value(token)
        plain = token.isdigit()
        skip = plain and (value < 100 or 1900 <= value <= 2100)
        if not skip and value not in known and token not in missing:
            missing.append(token)
    return missing
