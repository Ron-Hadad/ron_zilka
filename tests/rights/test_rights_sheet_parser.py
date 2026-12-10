"""Parser tests against recorded municipal rights sheets.

Golden files hold the full parse of each fixture. After an intentional parser change, rerun
with `RON_ZILKA_UPDATE_GOLDEN=1` and review the diff.
"""

import json
import os
from datetime import date

import pytest

from ron_zilka.rights.models import ParsedSheet, PlanScope, PlanStatus
from ron_zilka.rights.sheet_parser import PARSER_VERSION, parse_sheet

from support import FIXTURES

RIGHTS_FIXTURES = FIXTURES / "tlv_rights"
SHEETS = ("6212_543_opt1", "6212_543_opt2", "6628_279_opt1", "6213_460_opt1", "6213_819_opt1")


@pytest.fixture(scope="module")
def sheets() -> dict[str, ParsedSheet]:
    return {name: parse_sheet((RIGHTS_FIXTURES / f"{name}.pdf").read_bytes()) for name in SHEETS}


@pytest.mark.parametrize("name", SHEETS)
def test_matches_golden_file(sheets: dict[str, ParsedSheet], name: str) -> None:
    golden = RIGHTS_FIXTURES / f"{name}.golden.json"
    actual = sheets[name].model_dump(mode="json")
    if os.environ.get("RON_ZILKA_UPDATE_GOLDEN"):
        golden.write_text(json.dumps(actual, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    assert actual == json.loads(golden.read_text(encoding="utf-8"))


def test_header_and_lot(sheets: dict[str, ParsedSheet]) -> None:
    sheet = sheets["6212_543_opt1"]
    assert sheet.parser_version == PARSER_VERSION
    assert sheet.option_label == "בנין חדש"
    assert sheet.produced_on == date(2026, 12, 9)
    assert sheet.gush_status == "מוסדר"
    assert (sheet.street, sheet.street_code, sheet.house_number) == ("יהודה המכבי", 502, "12")
    assert (sheet.road_width_m, sheet.front_line_m) == (15.0, 4.0)
    assert (sheet.lot_area_sqm, sheet.rights_area_sqm) == (593.0, 593.0)
    assert sheet.land_uses == ["מגורים ב"]

    other = sheets["6213_460_opt1"]
    assert (other.street, other.street_code, other.road_width_m) == ("פנקס דוד צבי", 478, 28.0)
    assert sheets["6628_279_opt1"].lot_notes == ["קו בניין לכיוון דרום 4 מטרים בהתאם לתכנית 285."]


def test_plot_table_under_the_lot_row_is_not_the_lot(sheets: dict[str, ParsedSheet]) -> None:
    sheet = sheets["6213_819_opt1"]
    assert (sheet.lot_area_sqm, sheet.rights_area_sqm) == (900.0, 900.0)


def test_alert_note_attaches_to_its_alert(sheets: dict[str, ParsedSheet]) -> None:
    alerts = sheets["6212_543_opt1"].alerts
    assert [(alert.name, alert.plan) for alert in alerts] == [
        ("שטחים מחוץ לתוכנית זו בפשט ההצפה", 'תמ"מ2/5'),
        ("פשט הצפה", 'תמ"א/1'),
    ]
    assert alerts[0].note is None
    assert alerts[1].note is not None and alerts[1].note.startswith("לפי פרק נחלים:")


def test_plan_tables(sheets: dict[str, ParsedSheet]) -> None:
    plans = {plan.number: plan for plan in sheets["6212_543_opt1"].plans}
    rova4 = plans["3729א"]
    assert (rova4.scope, rova4.status) == (PlanScope.LOCAL, PlanStatus.IN_FORCE)
    assert (rova4.deposited_on, rova4.approved_on) == (date(2012, 11, 14), date(2018, 5, 30))
    assert rova4.publication == "12917"
    # The citywide table continues on the next page without repeating its header.
    assert plans["3/05/39"].scope is PlanScope.CITYWIDE
    assert plans["6אר"].approved_on is None
    pending = plans["5269"]
    assert pending.status is PlanStatus.IN_PLANNING
    assert pending.mavat_number == "507-1417617"
    assert pending.section_77_on == pending.section_78_on == date(2026, 4, 23)
    assert plans['תמ"א/40/ג'].scope is PlanScope.NATIONAL
    assert plans["5500"].scope is PlanScope.CITYWIDE


def test_policies(sheets: dict[str, ParsedSheet]) -> None:
    first = sheets["6212_543_opt1"].policies[0]
    assert (first.number, first.decision, first.approved_on) == (
        "9158",
        "26-0006ב-5",
        date(2026, 3, 25),
    )


def test_rights_rows_and_notes(sheets: dict[str, ParsedSheet]) -> None:
    items = sheets["6212_543_opt1"].items
    assert len(items) == 23
    floors = next(i for i in items if i.right == "מספר קומות" and i.location == "מעל מפלס הכניסה")
    assert (floors.value, floors.qualifier, floors.plan) == (6.0, "מקסימום", "3729א")
    service = next(i for i in items if i.right == "שטחי שירות" and i.value is not None)
    assert (service.value, service.unit, service.qualifier) == (
        20.0,
        'אחוז מסה"כ שטחי בניה',
        "מינימום",
    )
    basement = next(i for i in items if i.right == "שטח קומה")
    assert (basement.structure, basement.floor, basement.value) == ("בית משותף", "מרתף", 80.0)
    technical = next(i for i in items if i.right == "מתקנים טכניים")
    # The note continues at the top of the next page outside any table cell.
    assert technical.note is not None
    assert "בנייה על גג בניין משותף תחוייב" in technical.note
    notes = "\n".join(item.note or "" for item in items)
    assert "הערה לזכות" not in notes
    assert "\x8a" not in notes


def test_percent_based_rights(sheets: dict[str, ParsedSheet]) -> None:
    total = next(i for i in sheets["6628_279_opt1"].items if i.right == 'סה"כ שטחי בנייה')
    assert (total.value, total.unit, total.plan) == (22.5, "אחוז משטח מגרש", "413")
    assert total.note is not None and "%22.5" not in total.note and "22.5%" in total.note


def test_free_text_sections(sheets: dict[str, ParsedSheet]) -> None:
    sections = sheets["6212_543_opt1"].sections
    assert list(sections) == [
        "תכליות מותרות",
        "תכליות אסורות",
        "תנאי למתן היתר בניה",
        "נוסח פרסום תנאים מגבילים",
        "הערה",
    ]
    assert sections["נוסח פרסום תנאים מגבילים"].startswith("תוכנית 5269")
    assert "2026120920091223_2" not in sections["הערה"]
    assert "Check Point" not in json.dumps(sections, ensure_ascii=False)
