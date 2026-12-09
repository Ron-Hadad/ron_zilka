import pytest

from ron_zilka.models import PropertyType
from ron_zilka.parsing.property_type import classify_property_type, is_non_residential


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("דירה", PropertyType.APARTMENT),
        ("דירת גן", PropertyType.GARDEN_APARTMENT),
        ("פנטהאוז", PropertyType.PENTHOUSE),
        ("פנטהאוס", PropertyType.PENTHOUSE),
        ("גג/פנטהאוז", PropertyType.PENTHOUSE),
        ("מיני פנטהאוז", PropertyType.MINI_PENTHOUSE),
        ("דופלקס", PropertyType.DUPLEX),
        ("בית פרטי/קוטג'", PropertyType.PRIVATE_HOUSE),
        ("בית פרטי/ קוטג׳", PropertyType.PRIVATE_HOUSE),
        ("קוטג'", PropertyType.COTTAGE),
        ("דו משפחתי", PropertyType.DUAL_FAMILY),
        ("בית דו-משפחתי", PropertyType.DUAL_FAMILY),
        ("חלק מבית מגורים צמוד קרקע דו־משפחתי", PropertyType.DUAL_FAMILY),
        ("בבית מגורים צמוד קרקע חד משפחתי, דו קומתי", PropertyType.PRIVATE_HOUSE),
        ("וילה", PropertyType.PRIVATE_HOUSE),
        ("מגרש", PropertyType.OTHER),
    ],
)
def test_classify_by_label(label: str, expected: PropertyType) -> None:
    assert classify_property_type(label) == expected


def test_label_wins_over_text() -> None:
    assert classify_property_type("דירה", "קרוב לפנטהאוז של השכן") == PropertyType.APARTMENT


def test_text_fallback_when_label_unknown() -> None:
    assert classify_property_type("זכויות בנכס", "דירת גן 4 חדרים") == (
        PropertyType.GARDEN_APARTMENT
    )
    assert classify_property_type(None, "פנטהאוז מרהיב") == PropertyType.PENTHOUSE
    assert classify_property_type(None, None) == PropertyType.OTHER


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("משרדים", True),
        ("נכס מסחרי", True),
        ("משרד במגדל וי טאוור", True),
        ("דירה", False),
        ("מגרש", False),
        (None, False),
    ],
)
def test_is_non_residential(label: str | None, expected: bool) -> None:
    assert is_non_residential(label) is expected
