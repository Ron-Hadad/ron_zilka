from ron_zilka.parsing.phones import extract_phones, merge_phones, normalize_phone


def test_normalize_phone() -> None:
    assert normalize_phone("050-7654321") == "+972507654321"
    assert normalize_phone("03-5123456") == "+97235123456"
    assert normalize_phone("+972 54 765 4321") == "+972547654321"
    assert normalize_phone("12345") is None
    assert normalize_phone("not a phone") is None


def test_extract_phones_from_hebrew_text() -> None:
    text = "לפרטים: 050-7654321 או במשרד 03-5123456. שוב: 0507654321. מחיר 2,500,000 גוש 6212"
    assert extract_phones(text) == ["+972507654321", "+97235123456"]


def test_extract_phones_ignores_prices_and_parcels() -> None:
    assert extract_phones('מחיר 2,500,000 ₪, גוש 6212 חלקה 1107, 120 מ"ר') == []


def test_merge_phones_keeps_order_and_dedupes() -> None:
    assert merge_phones(["+1"], ["+2", "+1"], []) == ["+1", "+2"]
