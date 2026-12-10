"""Headline rights (model, floors, units, area) derived from a parsed rights sheet.

Rule based only: values the sheet states as numbers are used as is, anything that says
"ראה הערה" without a recognizable rule is left empty. Area for volumetric plans is filled
in later by `rights.volumetric` from the parcel geometry.
"""

import re
from collections.abc import Iterable

from ron_zilka.rights.models import (
    ParsedSheet,
    PlanScope,
    PlanStatus,
    RightItem,
    RightsModel,
    RightsSummary,
)

TOTAL_AREA = 'סה"כ שטחי בנייה'
MAIN_AREA_PREFIXES = ("שטח עיקרי", "שטחים עיקריים")
SERVICE_AREA = "שטחי שירות"
FLOORS = "מספר קומות"
UNITS_PREFIX = "מספר יחידות דיור"
SIDE_LINE_PREFIX = "קו בניין צדדי"
REAR_LINE = "קו בניין אחורי"

ABOVE_ENTRANCE = "מעל מפלס הכניסה"
ABOVE_AND_BELOW = "מעל ומתחת למפלס הכניסה"
BASEMENT = "מרתף"
RESTRICTIONS_SECTION = "נוסח פרסום תנאים מגבילים"

FLAG_FREEZE = "freeze_77_78"
FLAG_FLOOD = "flood_plain"
FLAG_METRO = "metro_zone"
FLAG_PRESERVATION = "preservation"

_VOLUMETRIC_HINT = re.compile(r"נפחי|התכסית התחומה בין קווי הבניין|מכפלת התכסית")
_DENSITY = re.compile(r"מקדם (?:ה)?צפיפות\s*:(.{0,200})", re.DOTALL)
_TWO_DIGITS = re.compile(r"(?<![\d.])(\d{2,3})(?!\d|\.\d)")
MIN_DENSITY_SQM, MAX_DENSITY_SQM = 40, 200


def _named(items: Iterable[RightItem], *prefixes: str) -> list[RightItem]:
    return [item for item in items if item.right.startswith(prefixes)]


def _is_basement(item: RightItem) -> bool:
    return item.floor == BASEMENT or BASEMENT in (item.structure or "")


def _is_percent_of_lot(item: RightItem) -> bool:
    unit = item.unit or ""
    return "אחוז" in unit and "מגרש" in unit


def _is_sqm(item: RightItem) -> bool:
    return (item.unit or "").replace('"', "").replace("״", "") == "מר"


def _above_ground(items: list[RightItem]) -> list[RightItem]:
    """Rows for above-ground area, best match first: above entrance, unspecified, both."""
    order = {ABOVE_ENTRANCE: 0, None: 1, ABOVE_AND_BELOW: 2}
    candidates = [item for item in items if item.location in order and not _is_basement(item)]
    return sorted(candidates, key=lambda item: order[item.location])


def _total_area(items: list[RightItem], area: float | None) -> tuple[float | None, float | None]:
    """(percent of lot, m²) of the above-ground total, when the sheet gives it as a number."""
    for item in _above_ground(_named(items, TOTAL_AREA)):
        if item.value is None:
            continue
        if _is_percent_of_lot(item):
            return item.value, item.value / 100 * area if area else None
        if _is_sqm(item):
            return (item.value / area * 100 if area else None), item.value
    main = next(
        (i for i in _above_ground(_named(items, *MAIN_AREA_PREFIXES)) if i.value is not None),
        None,
    )
    if main is None or not _is_percent_of_lot(main) or main.value is None:
        return None, None
    percent = main.value
    service = next(
        (
            i
            for i in _above_ground(_named(items, SERVICE_AREA))
            if i.value is not None and _is_percent_of_lot(i)
        ),
        None,
    )
    if service is not None and service.value is not None:
        percent += service.value
    return percent, percent / 100 * area if area else None


def _is_volumetric(items: list[RightItem]) -> bool:
    return any(
        item.value is None and item.note and _VOLUMETRIC_HINT.search(item.note)
        for item in _named(items, TOTAL_AREA)
    )


def _max_floors(items: list[RightItem]) -> int | None:
    values = [
        item.value
        for item in _above_ground(_named(items, FLOORS))
        if item.value is not None and item.value > 0
    ]
    return int(max(values)) if values else None


def _max_units(items: list[RightItem]) -> int | None:
    values = [item.value for item in _named(items, UNITS_PREFIX) if item.value is not None]
    return int(max(values)) if values else None


def density_factor(items: Iterable[RightItem]) -> float | None:
    """The plan's m²-per-unit divisor ("מקדם צפיפות") when a note states it."""
    for item in items:
        for match in _DENSITY.finditer(item.note or ""):
            for number in _TWO_DIGITS.findall(match.group(1)):
                if MIN_DENSITY_SQM <= int(number) <= MAX_DENSITY_SQM:
                    return float(number)
    return None


def _line(items: list[RightItem], *prefixes: str) -> float | None:
    values = [item.value for item in _named(items, *prefixes) if item.value is not None]
    return max(values) if values else None


def _governing_plans(items: Iterable[RightItem]) -> list[str]:
    return list(dict.fromkeys(item.plan for item in items if item.plan))


def sheet_flags(sheet: ParsedSheet) -> list[str]:
    flags: list[str] = []
    pending_local = [
        plan
        for plan in sheet.plans
        if plan.status is PlanStatus.IN_PLANNING and plan.scope is not PlanScope.NATIONAL
    ]
    if RESTRICTIONS_SECTION in sheet.sections or any(
        plan.section_77_on or plan.section_78_on for plan in pending_local
    ):
        flags.append(FLAG_FREEZE)
    alert_names = " ".join(alert.name for alert in sheet.alerts)
    if "הצפה" in alert_names:
        flags.append(FLAG_FLOOD)
    if "מטרו" in alert_names:
        flags.append(FLAG_METRO)
    if "שימור" in alert_names or any("שימור" in use for use in sheet.land_uses):
        flags.append(FLAG_PRESERVATION)
    return flags


def summarize(sheet: ParsedSheet) -> RightsSummary:
    items = sheet.items
    area = sheet.rights_area_sqm or sheet.lot_area_sqm
    percent, sqm = _total_area(items, area)
    volumetric = _is_volumetric(items)
    if percent is not None or sqm is not None:
        model = RightsModel.MIXED if volumetric else RightsModel.PERCENT
    else:
        model = RightsModel.VOLUMETRIC if volumetric else RightsModel.UNKNOWN
    total_rows = _named(items, TOTAL_AREA)
    rights_plan = next((item.plan for item in total_rows if item.plan), None)
    return RightsSummary(
        rights_model=model,
        rights_plan=rights_plan,
        max_floors=_max_floors(items),
        max_units=_max_units(items),
        total_area_pct=round(percent, 2) if percent is not None else None,
        total_area_sqm=round(sqm, 1) if sqm is not None else None,
        density_factor_sqm=density_factor(items),
        side_line_m=_line(items, SIDE_LINE_PREFIX),
        rear_line_m=_line(items, REAR_LINE),
        flags=sheet_flags(sheet),
        governing_plans=_governing_plans(items),
    )
