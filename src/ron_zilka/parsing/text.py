"""Hebrew text normalization shared by all parsers."""

import re

_INVISIBLE = dict.fromkeys(
    map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"),
    None,
)
_PUNCTUATION = str.maketrans(
    {
        "\u05f4": '"',  # gershayim
        "\u201c": '"',
        "\u201d": '"',
        "\u05f3": "'",  # geresh
        "\u2018": "'",
        "\u2019": "'",
        "\u05be": "-",  # maqaf
        "\u2010": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u00a0": " ",
    }
)
_NIQQUD = re.compile(r"[\u0591-\u05bd\u05bf-\u05c7]")
_SPACES = re.compile(r"[ \t\r\f\v]+")
_BLANK_LINES = re.compile(r"\n\s*\n+")


def normalize_text(text: str) -> str:
    """Unify Hebrew punctuation variants, drop niqqud and bidi marks, collapse spaces."""
    text = text.translate(_INVISIBLE).translate(_PUNCTUATION)
    text = _NIQQUD.sub("", text)
    text = _SPACES.sub(" ", text)
    text = _BLANK_LINES.sub("\n", text)
    return "\n".join(line.strip() for line in text.split("\n")).strip()


def clean_optional(text: object) -> str | None:
    """Normalize a value that may be missing or not a string; empty results become None."""
    if text is None:
        return None
    normalized = normalize_text(str(text))
    return normalized or None
