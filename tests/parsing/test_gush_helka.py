import pytest

from ron_zilka.parsing.gush_helka import GushHelka, find_gush_helka, is_valid_gush


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("גוש 6212 חלקה 1107", GushHelka(6212, 1107)),
        ("גוש 6212 חלקה 1107 תת חלקה 13", GushHelka(6212, 1107, 13)),
        ("הידוע כגוש: 6904, חלקה: 12, תת-חלקה: 5", GushHelka(6904, 12, 5)),
        ("בגוש מס' 7103 ובחלקה 43", GushHelka(7103, 43)),
        ("חלקה 12 בגוש 6904", GushHelka(6904, 12)),
        ('גו"ח 6212/1107/13', GushHelka(6212, 1107, 13)),
        ("גוש/חלקה 7456/21", GushHelka(7456, 21)),
        ("גוש ״6212״ חלקה ״1107״", GushHelka(6212, 1107)),
        ("פנו למחלקה 5 בגוש 6212", None),
        ("דירה יפה בלי פרטי רישום", None),
    ],
)
def test_find_gush_helka(text: str, expected: GushHelka | None) -> None:
    assert find_gush_helka(text) == expected


def test_sub_helka_is_not_mistaken_for_helka() -> None:
    assert find_gush_helka("גוש 6212 תת חלקה 13 חלקה 1107") == GushHelka(6212, 1107)


def test_is_valid_gush() -> None:
    assert is_valid_gush(6212)
    assert not is_valid_gush(67)
    assert not is_valid_gush(None)
