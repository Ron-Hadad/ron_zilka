"""Building permits and requests from the Tel Aviv-Yafo GIS (layer 772), and the building file.

The layer holds permits granted since late 2020 and requests opened since 2012. A request for
a new building states what it replaces ("מספר קומות להריסה", "שטח הריסה (מ"ר)") and what it
builds ("כמות קומות מגורים", units), which is the best open record of a building's size. The
scanned building file (תיק בניין) is behind a captcha, so only its address is kept.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from ron_zilka.parsing.numbers import parse_number
from ron_zilka.rights.models import NewBuildingStatus

ARCHIVE_SEARCH_URL = "https://handasa.tel-aviv.gov.il/Pages/SearchResultsAnonPageNew.aspx"

_NEW_BUILDING = re.compile(r"בני[י]?ה חדשה")
# Request types that start with "בניה חדשה" but do not put up a building.
_NOT_A_BUILDING = re.compile(r"חפירה|דיפון|מרתפים")
_QUOTE = "[\"'״׳]"
_RESIDENTIAL_FLOORS = re.compile(r"כמות קומות מגורים\s*:\s*(\d+)")
_REQUESTED_UNITS = re.compile(rf"כמות יח{_QUOTE}ד מבוקשות\s*:\s*(\d+)")
# Newer requests add a gloss: "מספר קומות להריסה (סה"כ הקומות במבנה או מספר מבנים על המגרש): 4".
_DEMOLISHED_FLOORS = re.compile(r"מספר קומות להריסה\s*(?:\([^)]*\))?\s*:\s*(\d+)")
_DEMOLISHED_AREA = re.compile(rf"שטח הריסה\s*\(מ{_QUOTE}ר\)\s*:\s*(\d[\d,]*(?:\.\d+)?)")
_DAY = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")


@dataclass(frozen=True)
class NewBuilding:
    """The latest request or permit on a parcel to put up a new building."""

    status: NewBuildingStatus
    on: date | None
    number: str | None
    units: int | None
    residential_floors: int | None
    demolished_floors: int | None
    demolished_sqm: float | None


def building_file_url(gush: int, helka: int) -> str:
    """The building file archive's search page for a parcel (a person must pass its captcha)."""
    return f"{ARCHIVE_SEARCH_URL}?block={int(gush)}_{int(helka)}"


def building_file_number(value: Any) -> str | None:
    """The 8-digit building file number: street code, house number and entrance."""
    return f"{value:08d}" if isinstance(value, int) and value > 0 else None


def epoch_date(value: Any) -> date | None:
    """An ArcGIS date (milliseconds since the epoch, UTC) as a date."""
    if not isinstance(value, int | float) or value <= 0:
        return None
    return datetime.fromtimestamp(value / 1000, tz=UTC).date()


def _has_date(value: Any) -> bool:
    return isinstance(value, str) and _DAY.search(value) is not None


def _whole(pattern: re.Pattern[str], text: str) -> int | None:
    match = pattern.search(text)
    return int(match.group(1)) if match and int(match.group(1)) > 0 else None


def is_new_building(request_type: str | None) -> bool:
    """Whether any part of a request type ("סוג בקשה") is a new building."""
    return any(
        _NEW_BUILDING.search(part) and not _NOT_A_BUILDING.search(part)
        for part in (request_type or "").split(",")
    )


def parse_new_building(attributes: dict[str, Any]) -> NewBuilding | None:
    """A layer 772 record as a new building; None for other kinds of requests."""
    if not is_new_building(attributes.get("sug_bakasha")):
        return None
    text = str(attributes.get("tochen_bakasha") or "")
    permitted_on = epoch_date(attributes.get("permission_date"))
    if _has_date(attributes.get("occupation")) or _has_date(attributes.get("finished")):
        status = NewBuildingStatus.COMPLETED
    elif permitted_on is not None:
        status = NewBuildingStatus.PERMITTED
    else:
        status = NewBuildingStatus.REQUESTED
    units = attributes.get("yechidot_diyur")
    area = _DEMOLISHED_AREA.search(text)
    demolished_sqm = parse_number(area.group(1)) if area else None
    number = attributes.get("permission_num") or attributes.get("request_num")
    return NewBuilding(
        status=status,
        on=permitted_on or epoch_date(attributes.get("open_request")),
        number=str(number) if number else None,
        units=units if isinstance(units, int) and units > 0 else _whole(_REQUESTED_UNITS, text),
        residential_floors=_whole(_RESIDENTIAL_FLOORS, text),
        demolished_floors=_whole(_DEMOLISHED_FLOORS, text),
        demolished_sqm=demolished_sqm if demolished_sqm else None,
    )


def latest_new_building(records: Iterable[dict[str, Any]]) -> NewBuilding | None:
    """The most recent new-building request or permit among a parcel's records."""
    found = [building for record in records if (building := parse_new_building(record))]
    return max(found, key=lambda building: building.on or date.min, default=None)


def latest_building_file(records: Iterable[dict[str, Any]]) -> str | None:
    """The building file number of the parcel's most recently opened request."""
    ordered = sorted(records, key=lambda record: record.get("open_request") or 0, reverse=True)
    return next(
        (
            number
            for record in ordered
            if (number := building_file_number(record.get("ms_tik_binyan")))
        ),
        None,
    )
