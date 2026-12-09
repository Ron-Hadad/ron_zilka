import pytest

from ron_zilka.parsing.numbers import (
    find_area_in_text,
    find_floor_in_text,
    find_plot_area_in_text,
    find_rooms_in_text,
    find_total_floors_in_text,
    first_int,
    parse_area,
    parse_floor,
    parse_price,
    parse_rooms,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (2450000, 2450000),
        ("2,450,000 ₪", 2450000),
        ('₪ 3,100,000 ש"ח', 3100000),
        ("3.2 מיליון", 3200000),
        ("מחיר: 4 מליון ש״ח", 4000000),
        ("", None),
        ("לא צוין", None),
        (0, None),
        (None, None),
        (True, None),
    ],
)
def test_parse_price(value: object, expected: int | None) -> None:
    assert parse_price(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(73, 73.0), ("268.7", 268.7), ('120 מ"ר', 120.0), (0, None), ("abc", None)],
)
def test_parse_area(value: object, expected: float | None) -> None:
    assert parse_area(value) == expected


@pytest.mark.parametrize(("value", "expected"), [(4, 4.0), ("3.5", 3.5), (45, None), ("x", None)])
def test_parse_rooms(value: object, expected: float | None) -> None:
    assert parse_rooms(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (5, (5, None)),
        ("3 מתוך 5", (3, 5)),
        ("קומה 4", (4, None)),
        ("קרקע", (0, None)),
        ("קומת קרקע", (0, None)),
        ("מרתף", (-1, None)),
        ("2/8", (2, 8)),
        (None, (None, None)),
    ],
)
def test_parse_floor(value: object, expected: tuple[int | None, int | None]) -> None:
    assert parse_floor(value) == expected


def test_first_int() -> None:
    assert first_int("חלק מחלקה 15") == 15
    assert first_int("1107") == 1107
    assert first_int(42) == 42
    assert first_int("ללא") is None


def test_find_area_skips_balcony() -> None:
    text = 'דירה בשטח של כ-89 מ"ר בתוספת מרפסת שמש בשטח של כ-12 מ"ר'
    assert find_area_in_text(text) == 89.0
    assert find_area_in_text('מרפסת 12 מ"ר בלבד') is None


def test_find_plot_area() -> None:
    assert find_plot_area_in_text('בית על מגרש בשטח 500 מ"ר') == 500.0
    assert find_plot_area_in_text("קרקע בשטח 1.5 דונם") == 1500.0
    assert find_plot_area_in_text('דירה 90 מ"ר') is None


def test_find_rooms_floor_and_total_floors() -> None:
    text = "דירת תמורה בת 4 חדרים, בקומה 4 בבניין מגורים חדש בן 8 קומות"
    assert find_rooms_in_text(text) == 4.0
    assert find_floor_in_text(text) == (4, None)
    assert find_total_floors_in_text(text) == 8
    assert find_floor_in_text("בקומה 3 מתוך 6") == (3, 6)
    assert find_floor_in_text("דירה בקומת קרקע") == (0, None)
