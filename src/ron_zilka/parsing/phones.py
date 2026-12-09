"""Israeli phone number extraction and normalization (E.164)."""

import phonenumbers

_REGION = "IL"


def normalize_phone(value: str) -> str | None:
    try:
        number = phonenumbers.parse(value, _REGION)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_valid_number(number):
        return None
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def extract_phones(text: str) -> list[str]:
    """All valid phone numbers in free text, deduplicated, in order of appearance."""
    found: list[str] = []
    for match in phonenumbers.PhoneNumberMatcher(text, _REGION):
        e164 = phonenumbers.format_number(match.number, phonenumbers.PhoneNumberFormat.E164)
        if e164 not in found:
            found.append(e164)
    return found


def merge_phones(*groups: list[str]) -> list[str]:
    merged: list[str] = []
    for group in groups:
        for phone in group:
            if phone not in merged:
                merged.append(phone)
    return merged
