"""Detection of listings that advertise building rights or expansion potential."""

import re
from dataclasses import dataclass, field

from ron_zilka.parsing.text import normalize_text

_BUILD = r"(?:ה)?בני(?:י)?ה"

_TERMS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (term, re.compile(pattern, re.IGNORECASE))
    for term, pattern in (
        ("זכויות בנייה", rf"זכויות\s+{_BUILD}"),
        ("זכויות על הגג", rf"זכויות(?:\s+{_BUILD})?\s+(?:על\s+|ב)(?:ה)?גג"),
        (
            "זכויות לא מנוצלות",
            rf"זכויות\s+(?:{_BUILD}\s+)?(?:נוספות|לא\s+מנוצלות|בלתי\s+מנוצלות|עודפות)",
        ),
        ("תוספת בנייה", rf"תוספת\s+{_BUILD}|תוספת\s+(?:קומה|חדר|יח\"ד)"),
        ("אפשרות הרחבה", r"(?:אפשרות|פוטנציאל)\s+(?:ל)?הרחב(?:ה|ות)|ניתן\s+להרחיב"),
        ("ניתן לבנות", r"(?:ניתן|אפשר|אפשרות)\s+לבנות"),
        ("היתר בנייה", rf"היתר(?:י)?\s+{_BUILD}"),
        ('תמ"א 38', r"תמ\"?א\s*-?\s*38"),
        ("פינוי בינוי", r"פינוי\s*-?\s*בינוי"),
        ("התחדשות עירונית", r"התחדשות\s+(?:ה)?עירונית"),
        ("פוטנציאל השבחה", r"(?:פוטנציאל|אפשרות)\s+(?:ל)?השבחה"),
        ("building rights", r"building\s+rights|development\s+rights"),
    )
)

_NEGATION = re.compile(r"(?:אין|ללא|בלי|no)\s+$", re.IGNORECASE)
_NEGATION_LOOKBACK = 8
_SNIPPET_RADIUS = 60


@dataclass(frozen=True)
class BuildingRightsMatch:
    terms: list[str] = field(default_factory=list)
    snippet: str | None = None

    @property
    def found(self) -> bool:
        return bool(self.terms)


def detect_building_rights(text: str) -> BuildingRightsMatch:
    """Find building-rights phrases; returns the matched canonical terms and a context snippet."""
    normalized = normalize_text(text).replace("\n", " ")
    terms: list[str] = []
    first_start: int | None = None
    first_end = 0
    for term, pattern in _TERMS:
        for match in pattern.finditer(normalized):
            preceding = normalized[max(0, match.start() - _NEGATION_LOOKBACK) : match.start()]
            if _NEGATION.search(preceding):
                continue
            if term not in terms:
                terms.append(term)
            if first_start is None or match.start() < first_start:
                first_start, first_end = match.start(), match.end()
            break

    if first_start is None:
        return BuildingRightsMatch()
    start = max(0, first_start - _SNIPPET_RADIUS)
    end = min(len(normalized), first_end + _SNIPPET_RADIUS)
    snippet = normalized[start:end].strip()
    if start > 0:
        snippet = "..." + snippet
    if end < len(normalized):
        snippet += "..."
    return BuildingRightsMatch(terms=terms, snippet=snippet)
