from datetime import date
from typing import Any

import pytest

from ron_zilka.enrich.tlv_permits import (
    building_file_number,
    building_file_url,
    is_new_building,
    latest_building_file,
    latest_new_building,
    parse_new_building,
)
from ron_zilka.rights.models import NewBuildingStatus

TAMA38_REQUEST = (
    'הריסה: מספר קומות להריסה: 4, שטח הריסה (מ"ר): 1239.92\n'
    "פירוט המבוקש בקומות: קומה מפולשת, כמות קומות מגורים: 10, "
    'כמות יח"ד מבוקשות: 29\n'
)
JUNE_2023 = 1_687_348_620_000
MARCH_2022 = 1_646_092_800_000


def permit(**attributes: Any) -> dict[str, Any]:
    return {
        "sug_bakasha": 'בניה חדשה בנייה חדשה תמ"א 38',
        "tochen_bakasha": TAMA38_REQUEST,
        "permission_date": None,
        "permission_num": 0,
        "request_num": 20230927,
        "open_request": JUNE_2023,
        "finished": "",
        "occupation": "",
        "yechidot_diyur": 29,
        "ms_tik_binyan": 4780040,
    } | attributes


def test_request_for_a_new_building() -> None:
    building = parse_new_building(permit())
    assert building is not None
    assert building.status is NewBuildingStatus.REQUESTED
    assert building.on == date(2023, 6, 21)
    assert building.number == "20230927"
    assert (building.units, building.residential_floors) == (29, 10)
    assert (building.demolished_floors, building.demolished_sqm) == (4, 1239.92)


@pytest.mark.parametrize(
    ("attributes", "status"),
    [
        ({"permission_date": MARCH_2022, "permission_num": 123}, NewBuildingStatus.PERMITTED),
        ({"permission_date": MARCH_2022, "finished": "27/12/2023"}, NewBuildingStatus.COMPLETED),
        (
            {"permission_date": MARCH_2022, "occupation": "03/07/2025, 06/06/2022"},
            NewBuildingStatus.COMPLETED,
        ),
    ],
)
def test_status_follows_permit_and_completion_dates(
    attributes: dict[str, Any], status: NewBuildingStatus
) -> None:
    building = parse_new_building(permit(**attributes))
    assert building is not None and building.status is status
    assert building.on == date(2022, 3, 1)


def test_text_variants() -> None:
    building = parse_new_building(
        permit(
            tochen_bakasha='מספר קומות להריסה: 2, שטח הריסה (מ"ר): 1,429.92, \n'
            'בקומות: כמות קומות מגורים: 7, כמות יח"ד מבוקשות: 22, ',
            yechidot_diyur=0,
        )
    )
    assert building is not None
    assert building.demolished_sqm == 1429.92
    assert building.units == 22

    glossed = parse_new_building(
        permit(
            tochen_bakasha='מספר קומות להריסה (סה"כ הקומות במבנה או מספר מבנים על המגרש): 4, '
            'שטח הריסה (מ"ר): 494.18, '
        )
    )
    assert glossed is not None
    assert (glossed.demolished_floors, glossed.demolished_sqm) == (4, 494.18)


def test_text_without_figures() -> None:
    building = parse_new_building(permit(tochen_bakasha="בניה חדשה", yechidot_diyur=None))
    assert building is not None
    assert (building.units, building.residential_floors) == (None, None)
    assert (building.demolished_floors, building.demolished_sqm) == (None, None)


@pytest.mark.parametrize(
    ("request_type", "expected"),
    [
        ("בניה חדשה בניין מגורים גבוה (מעל 13 מ') , בניה חדשה חפירה ו/או דיפון", True),
        ("ציבורי בניה חדשה עירונית (בתי ספר/גני ילדים/מועדון)", True),
        ("בניה חדשה חפירה ו/או דיפון", False),
        ("בניה חדשה מרתפים", False),
        ("שינויים שינויים במהלך ביצוע (סמכות מהנדס העיר)", False),
        (None, False),
    ],
)
def test_is_new_building(request_type: str | None, expected: bool) -> None:
    assert is_new_building(request_type) is expected


def test_latest_new_building_and_file() -> None:
    older = permit(permission_date=MARCH_2022, permission_num=7, open_request=MARCH_2022)
    change = permit(sug_bakasha="שינויים חידוש היתר", ms_tik_binyan=5020120)
    latest = latest_new_building([older, permit(), change])
    assert latest is not None and latest.number == "20230927"
    assert latest_new_building([change]) is None
    assert latest_building_file([older, change]) == "05020120"
    assert latest_building_file([permit(ms_tik_binyan=0)]) is None


def test_building_file_links() -> None:
    assert building_file_number(5020120) == "05020120"
    assert building_file_number(None) is None
    assert building_file_url(6212, 543).endswith("SearchResultsAnonPageNew.aspx?block=6212_543")
