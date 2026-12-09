import pytest

from ron_zilka.parsing.building_rights import detect_building_rights


@pytest.mark.parametrize(
    ("text", "term"),
    [
        ("דירה עם זכויות בנייה על הגג", "זכויות בנייה"),
        ("קיימות זכויות בניה נוספות", "זכויות בנייה"),
        ("פנטהאוז + זכויות על הגג", "זכויות על הגג"),
        ("יש זכויות לא מנוצלות", "זכויות לא מנוצלות"),
        ("אושרה תוספת בנייה של 25 מ״ר", "תוספת בנייה"),
        ("פוטנציאל להרחבה משמעותית", "אפשרות הרחבה"),
        ("ניתן להרחיב את הדירה", "אפשרות הרחבה"),
        ("ניתן לבנות יחידה נוספת", "ניתן לבנות"),
        ("קיים היתר בנייה", "היתר בנייה"),
        ("בניין בתהליך תמ״א 38", 'תמ"א 38'),
        ("פרויקט פינוי-בינוי", "פינוי בינוי"),
        ("אזור התחדשות עירונית", "התחדשות עירונית"),
        ("Plot with building rights", "building rights"),
    ],
)
def test_detects_terms(text: str, term: str) -> None:
    result = detect_building_rights(text)
    assert result.found
    assert term in result.terms
    assert result.snippet


def test_no_match_for_plain_listing() -> None:
    result = detect_building_rights("דירת 4 חדרים משופצת, מעלית וחניה. זכויות בנכס")
    assert not result.found
    assert result.terms == []
    assert result.snippet is None


def test_negated_mention_is_ignored() -> None:
    assert not detect_building_rights("אין זכויות בנייה בנכס").found
    assert not detect_building_rights("ללא היתר בנייה").found


def test_multiple_terms_and_snippet_context() -> None:
    text = "דירה מרווחת. " * 10 + 'כולל זכויות בנייה על הגג ותמ"א 38 בתהליך'
    result = detect_building_rights(text)
    assert result.terms == ["זכויות בנייה", "זכויות על הגג", 'תמ"א 38']
    assert result.snippet is not None
    assert result.snippet.startswith("...")
    assert "זכויות בנייה" in result.snippet
