"""Parsing of prices, areas, rooms and floors from structured values and free text."""

import re

from ron_zilka.parsing.text import normalize_text

_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_MILLION = re.compile(r"(\d+(?:\.\d+)?)\s*(?:מיליון|מליון|million)", re.IGNORECASE)
_INT = re.compile(r"-?\d+")

_AREA_UNIT = r"(?:מ\"ר|מ'ר|מטר(?:ים)?(?:\s+רבוע(?:ים)?)?|מר(?![\u05d0-\u05ea])|sqm|m2)"
_AREA_IN_TEXT = re.compile(rf"(\d{{2,4}}(?:\.\d+)?)\s*{_AREA_UNIT}", re.IGNORECASE)
_NOT_BUILT_AREA_CONTEXT = re.compile(r"מרפס|גינ|חצר|מגרש|קרקע|גג|מחסן|חני")
_PLOT_IN_TEXT = re.compile(
    rf"(?:מגרש|קרקע)[^\d\n]{{0,25}}?(\d{{1,5}}(?:\.\d+)?)\s*({_AREA_UNIT}|דונם)",
    re.IGNORECASE,
)
_ROOMS_IN_TEXT = re.compile(r"(\d{1,2}(?:\.5)?)\s*(?:חדרים|חד'|חדר(?![\u05d0-\u05ea]))")
_FLOOR_OF_TOTAL = re.compile(r"(-?\d+)\s*(?:מתוך|/|out of)\s*(\d+)", re.IGNORECASE)
_FLOOR_IN_TEXT = re.compile(r"(?:ב?קומה)\s+(?:ה-?)?(-?\d{1,2})(?:\s+מתוך\s+(\d{1,2}))?")
_GROUND_FLOOR = re.compile(r"קומת\s+קרקע|ב?קומה\s+קרקע|^קרקע$|ground", re.IGNORECASE)
_BASEMENT = re.compile(r"מרתף|basement", re.IGNORECASE)
_TOTAL_FLOORS_IN_TEXT = re.compile(r"בן\s+(\d{1,2})\s+קומות|(\d{1,2})\s+קומות")

_MAX_AREA_SQM = 100_000
_MAX_ROOMS = 30


def _as_text(value: object) -> str | None:
    if isinstance(value, str):
        return normalize_text(value)
    return None


def parse_number(value: object) -> float | None:
    """Parse the first number in a value (accepts ints, floats and strings like "1,250.5")."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    text = _as_text(value)
    if text is None:
        return None
    match = _NUMBER.search(text)
    return float(match[0].replace(",", "")) if match else None


def first_int(value: object) -> int | None:
    """The first integer in a value, e.g. "חלק מחלקה 15" -> 15."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        return int(value)
    text = _as_text(value)
    if text is None:
        return None
    match = _INT.search(text)
    return int(match[0]) if match else None


def parse_price(value: object) -> int | None:
    """Parse a price in ILS. Supports "2,450,000 ₪" and "3.2 מיליון"."""
    if isinstance(value, str):
        text = normalize_text(value)
        if match := _MILLION.search(text):
            return round(float(match[1]) * 1_000_000)
    number = parse_number(value)
    if number is None or number <= 0:
        return None
    return round(number)


def parse_area(value: object) -> float | None:
    number = parse_number(value)
    if number is None or not 0 < number <= _MAX_AREA_SQM:
        return None
    return number


def parse_rooms(value: object) -> float | None:
    number = parse_number(value)
    if number is None or not 0 < number <= _MAX_ROOMS:
        return None
    return number


def parse_floor(value: object) -> tuple[int | None, int | None]:
    """Parse a floor value into (floor, total_floors). Ground floor is 0, basement is -1."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return int(value), None
    text = _as_text(value)
    if not text:
        return None, None
    if match := _FLOOR_OF_TOTAL.search(text):
        return int(match[1]), int(match[2])
    if _GROUND_FLOOR.search(text):
        return 0, None
    if _BASEMENT.search(text):
        return -1, None
    return first_int(text), None


def find_area_in_text(text: str) -> float | None:
    """The built area mentioned in free text, skipping balcony, garden and plot areas."""
    text = normalize_text(text)
    for match in _AREA_IN_TEXT.finditer(text):
        context = text[max(0, match.start() - 25) : match.start()]
        if _NOT_BUILT_AREA_CONTEXT.search(context):
            continue
        if (area := parse_area(match[1])) is not None:
            return area
    return None


def find_plot_area_in_text(text: str) -> float | None:
    match = _PLOT_IN_TEXT.search(normalize_text(text))
    if not match:
        return None
    area = float(match[1])
    if match[2] == "דונם":
        area *= 1000
    return parse_area(area)


def find_rooms_in_text(text: str) -> float | None:
    match = _ROOMS_IN_TEXT.search(normalize_text(text))
    return parse_rooms(match[1]) if match else None


def find_floor_in_text(text: str) -> tuple[int | None, int | None]:
    text = normalize_text(text)
    if match := _FLOOR_IN_TEXT.search(text):
        return int(match[1]), int(match[2]) if match[2] else None
    if _GROUND_FLOOR.search(text):
        return 0, None
    return None, None


def find_total_floors_in_text(text: str) -> int | None:
    match = _TOTAL_FLOORS_IN_TEXT.search(normalize_text(text))
    if not match:
        return None
    return int(match[1] or match[2])
