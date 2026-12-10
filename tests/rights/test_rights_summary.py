import pytest

from ron_zilka.rights.models import ParsedSheet, RightItem, RightsModel
from ron_zilka.rights.summary import (
    FLAG_FLOOD,
    FLAG_FREEZE,
    FLAG_METRO,
    density_factor,
    summarize,
)

from support import golden_sheet


def item(right: str, value: float | None, unit: str | None = None, **fields: str) -> RightItem:
    return RightItem(
        position=0,
        right=right,
        value=value,
        value_text=None if value is None else str(value),
        unit=unit,
        **fields,
    )


def test_percent_plan() -> None:
    summary = summarize(golden_sheet("6628_279_opt1"))
    assert summary.rights_model is RightsModel.PERCENT
    assert summary.rights_plan == "413"
    assert (summary.total_area_pct, summary.total_area_sqm) == (22.5, 112.5)
    assert (summary.max_floors, summary.max_units) == (1, 1)
    assert summary.rear_line_m == 7.0
    assert summary.side_line_m is None
    assert summary.flags == [FLAG_METRO]
    assert not summary.area_is_estimate


def test_volumetric_plan() -> None:
    summary = summarize(golden_sheet("6212_543_opt1"))
    assert summary.rights_model is RightsModel.VOLUMETRIC
    assert summary.rights_plan == "3729א"
    assert summary.max_floors == 6
    assert summary.max_units is None
    assert summary.total_area_sqm is None
    assert summary.density_factor_sqm == 65.0
    assert (summary.side_line_m, summary.rear_line_m) == (3.0, 5.0)
    assert summary.flags == [FLAG_FREEZE, FLAG_FLOOD]
    assert summary.governing_plans == ["3729א", "ע1"]


def test_existing_building_option_stays_unknown() -> None:
    summary = summarize(golden_sheet("6212_543_opt2"))
    assert summary.rights_model is RightsModel.UNKNOWN
    assert summary.max_floors is None


def test_density_factor_default_text() -> None:
    summary = summarize(golden_sheet("6213_460_opt1"))
    assert (summary.max_floors, summary.density_factor_sqm) == (8, 90.0)


def test_total_in_square_metres() -> None:
    sheet = ParsedSheet(
        parser_version=1,
        lot_area_sqm=400,
        items=[item('סה"כ שטחי בנייה', 600, 'מ"ר', location="מעל מפלס הכניסה")],
    )
    summary = summarize(sheet)
    assert (summary.total_area_sqm, summary.total_area_pct) == (600, 150)


def test_main_plus_service_when_total_is_missing() -> None:
    sheet = ParsedSheet(
        parser_version=1,
        lot_area_sqm=500,
        items=[
            item("שטח עיקרי", 75, "אחוז משטח מגרש"),
            item("שטחי שירות", 25, "אחוז משטח מגרש", location="מעל מפלס הכניסה"),
            item("שטחי שירות", 40, "אחוז משטח מגרש", location="מתחת למפלס הכניסה"),
        ],
    )
    summary = summarize(sheet)
    assert summary.rights_model is RightsModel.PERCENT
    assert (summary.total_area_pct, summary.total_area_sqm) == (100, 500)


def test_basement_floors_are_ignored() -> None:
    sheet = ParsedSheet(
        parser_version=1,
        items=[item("מספר קומות", 2, floor="מרתף"), item("מספר קומות", 4)],
    )
    assert summarize(sheet).max_floors == 4


@pytest.mark.parametrize(
    ("note", "expected"),
    [
        ("5) מקדם צפיפות:\nבמגרשים ברחוב יהודה המכבי - 65.", 65.0),
        ('מקדם הצפיפות: 90 מ"ר ליח"ד', 90.0),
        ("במקדם צפיפות כמפורט בטבלה בפרק 5.", None),
        ("מקדם צפיפות: 4.1.2 ראה טבלה", None),
    ],
)
def test_density_factor(note: str, expected: float | None) -> None:
    assert density_factor([item("מספר יחידות דיור למגרש", None, note=note)]) == expected
