import pytest

from ron_zilka.cities import TEL_AVIV
from ron_zilka.parsing.address import StreetAddress, house_number_digits, parse_street_address
from ron_zilka.parsing.text import clean_optional, normalize_text


def test_normalize_text_unifies_punctuation_and_strips_marks() -> None:
    assert normalize_text("\u200fתמ״א\u00a038 ־ קוטג׳  ") == "תמ\"א 38 - קוטג'"
    assert normalize_text("שָׁלוֹם") == "שלום"
    assert normalize_text("שורה 1\n\n\nשורה 2") == "שורה 1\nשורה 2"


def test_clean_optional() -> None:
    assert clean_optional("  ") is None
    assert clean_optional(None) is None
    assert clean_optional(12) == "12"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("רחוב לואי מרשל 43 (פינת ויצמן 109)", StreetAddress("לואי מרשל", "43")),
        ("עמל 33/15", StreetAddress("עמל", "33")),
        ("רחוב רפאל איתן 11, דירה מס׳ 11 בבניין מס׳ 19", StreetAddress("רפאל איתן", "11")),
        ("רח' בן יהודה 12א", StreetAddress("בן יהודה", "12א")),
        ("שדרות רוטשילד 50", StreetAddress("שדרות רוטשילד", "50")),
        ("הרכב", StreetAddress("הרכב", None)),
        (None, StreetAddress(None, None)),
    ],
)
def test_parse_street_address(text: str | None, expected: StreetAddress) -> None:
    assert parse_street_address(text) == expected


def test_house_number_digits() -> None:
    assert house_number_digits("12א") == 12
    assert house_number_digits(None) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("תל אביב-יפו", True),
        ("תל אביב יפו", True),
        ("דירה בתל-אביב", True),
        ("תל מונד", False),
        ("Tel Aviv", True),
        ("יפו", True),
        ("רמת גן", False),
        (None, False),
    ],
)
def test_city_matches(text: str | None, expected: bool) -> None:
    assert TEL_AVIV.matches(text) is expected
