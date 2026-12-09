"""Splitting free-form Hebrew street addresses into street name and house number."""

import re
from dataclasses import dataclass

from ron_zilka.parsing.text import normalize_text

_STREET_WORD_PREFIX = re.compile(r"^(?:רחוב|רח'|רח\.)\s*")
_PARENTHESES = re.compile(r"\([^)]*\)")
_STREET_AND_NUMBER = re.compile(
    r"^(?P<street>\D+?)\s*(?P<number>\d+(?:\s?[\u05d0-\u05ea](?![\u05d0-\u05ea]))?)(?!\d)"
)


@dataclass(frozen=True)
class StreetAddress:
    street: str | None
    house_number: str | None


def parse_street_address(text: str | None) -> StreetAddress:
    """Parse e.g. "רחוב לואי מרשל 43 (פינת ויצמן 109)" -> ("לואי מרשל", "43")."""
    if not text:
        return StreetAddress(None, None)
    cleaned = _PARENTHESES.sub(" ", normalize_text(text)).replace("\n", " ")
    first_part = cleaned.split(",")[0].strip()
    first_part = _STREET_WORD_PREFIX.sub("", first_part).strip()
    if match := _STREET_AND_NUMBER.match(first_part):
        street = match["street"].strip(" -")
        number = match["number"].replace(" ", "")
        return StreetAddress(street or None, number)
    return StreetAddress(first_part or None, None)


def house_number_digits(house_number: str | None) -> int | None:
    if not house_number:
        return None
    match = re.match(r"\d+", house_number)
    return int(match[0]) if match else None
