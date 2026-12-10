import pytest

from ron_zilka.rights.pdf_layout import visual_to_logical


@pytest.mark.parametrize(
    ("visual", "logical"),
    [
        ("יבכמה הדוהי בוחר", "רחוב יהודה המכבי"),
        ("6212 שוג", "גוש 6212"),
        ("09/12/2026 :הקפה ךיראת", "תאריך הפקה: 09/12/2026"),
        ("22.5% -ל 20% -מ", "מ- 20% ל- 22.5%"),
        ("(502) הדוהי", "יהודה (502)"),
        ("א3729 תינכת", "תכנית 3729א"),
        ("507-1417617", "507-1417617"),
        ("Check Point", "Check Point"),
    ],
)
def test_visual_to_logical(visual: str, logical: str) -> None:
    assert visual_to_logical(visual) == logical
