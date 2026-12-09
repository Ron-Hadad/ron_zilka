"""Detection of Block/Parcel (Gush/Helka) numbers in Hebrew free text."""

import re
from dataclasses import dataclass

from ron_zilka.parsing.text import normalize_text

_NUMBER_LABEL = r"(?:\s+(?:מס(?:פר|')?\.?))?\s*[:\-]?\s*\"?"
_NO_HEBREW_BEFORE = r"(?<![\u05d0-\u05ea])"

_PREFIX = r"[ובהלכ]{0,2}"
_GUSH = re.compile(rf"{_NO_HEBREW_BEFORE}{_PREFIX}גוש{_NUMBER_LABEL}(\d{{3,6}})")
_HELKA = re.compile(
    rf"(?<!תת )(?<!תת-){_NO_HEBREW_BEFORE}{_PREFIX}חלק(?:ה|ות){_NUMBER_LABEL}(\d{{1,5}})"
)
_SUB_HELKA = re.compile(rf"(?:תת[\s\-]?חלקה|ת\"ח){_NUMBER_LABEL}(\d{{1,4}})")
_COMPACT = re.compile(
    r"(?:גו\"ח|גוש\s*/\s*חלקה|גוש\s+וחלקה)\s*[:\-]?\s*(\d{3,6})\s*/\s*(\d{1,5})"
    r"(?:\s*/\s*(\d{1,4}))?"
)

_PAIR_WINDOW = 60

# Real Israeli block numbers have at least three digits; shorter values in listings are typos.
MIN_VALID_GUSH = 100


@dataclass(frozen=True)
class GushHelka:
    gush: int
    helka: int
    sub_helka: int | None = None


def _sub_helka_after(text: str, position: int) -> int | None:
    match = _SUB_HELKA.search(text, position, position + _PAIR_WINDOW)
    return int(match[1]) if match else None


def find_gush_helka(text: str) -> GushHelka | None:
    """Find the first Gush/Helka pair, e.g. "גוש 6212 חלקה 1107 תת חלקה 13"."""
    text = normalize_text(text)

    if compact := _COMPACT.search(text):
        sub = int(compact[3]) if compact[3] else None
        return GushHelka(int(compact[1]), int(compact[2]), sub)

    for gush in _GUSH.finditer(text):
        window_start = max(0, gush.start() - _PAIR_WINDOW)
        window_end = gush.end() + _PAIR_WINDOW
        after = _HELKA.search(text, gush.end(), window_end)
        if after:
            return GushHelka(int(gush[1]), int(after[1]), _sub_helka_after(text, after.end()))
        before = [m for m in _HELKA.finditer(text, window_start, gush.start())]
        if before:
            helka = before[-1]
            sub = _sub_helka_after(text, gush.end()) or _sub_helka_after(text, helka.end())
            return GushHelka(int(gush[1]), int(helka[1]), sub)
    return None


def is_valid_gush(value: int | None) -> bool:
    return value is not None and value >= MIN_VALID_GUSH
