"""Mapping of Hebrew (and English) property-type labels to `PropertyType`."""

import re

from ron_zilka.models import PropertyType
from ron_zilka.parsing.text import normalize_text

# Order matters: more specific patterns must come before the generic ones they contain.
_RULES: tuple[tuple[re.Pattern[str], PropertyType], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), property_type)
    for pattern, property_type in (
        (r"בית\s+פרטי\s*/\s*קוטג", PropertyType.PRIVATE_HOUSE),
        (r"מיני\s*-?\s*פנטה?או[זס]|mini\s*-?\s*penthouse", PropertyType.MINI_PENTHOUSE),
        (r"פנטה?או[זס]|דירת\s+גג|penthouse|roof\s+apartment", PropertyType.PENTHOUSE),
        (r"דירת\s+גן|garden\s+apartment", PropertyType.GARDEN_APARTMENT),
        (r"דו\s*-?\s*משפחתי|semi\s*-?\s*detached", PropertyType.DUAL_FAMILY),
        (r"קוטג|cottage", PropertyType.COTTAGE),
        (
            r"בית\s+פרטי|צמוד\s+קרקע|וילה|חד\s*-?\s*משפחתי|private\s+house|villa",
            PropertyType.PRIVATE_HOUSE,
        ),
        (r"דופלקס|duplex", PropertyType.DUPLEX),
        (r"דירה|דירת|סטודיו|יחידת\s+דיור|apartment|flat", PropertyType.APARTMENT),
    )
)

_NON_RESIDENTIAL = re.compile(
    r"משרד|מסחרי|חנות|חנויות|תעשי|מחסן|מבנה\s+ציבור|אולם|מלון|office|commercial|industrial",
    re.IGNORECASE,
)


def _match(text: str) -> PropertyType | None:
    normalized = normalize_text(text)
    for pattern, property_type in _RULES:
        if pattern.search(normalized):
            return property_type
    return None


def classify_property_type(label: str | None, text: str | None = None) -> PropertyType:
    """Classify by the source's label; fall back to the free text only when the label is unknown."""
    if label and (from_label := _match(label)):
        return from_label
    if text and (from_text := _match(text)):
        return from_text
    return PropertyType.OTHER


def is_non_residential(label: str | None) -> bool:
    """True for offices, shops and other non-residential property labels."""
    return bool(label) and bool(_NON_RESIDENTIAL.search(normalize_text(label or "")))
