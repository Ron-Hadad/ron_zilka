"""Supported cities and the identifiers each source uses for them."""

import re
from dataclasses import dataclass

from ron_zilka.parsing.text import normalize_text


@dataclass(frozen=True)
class City:
    slug: str
    name_he: str
    aliases: tuple[str, ...]
    yad2_city_id: int
    madlan_slug: str

    def matches(self, text: str | None) -> bool:
        if not text:
            return False
        normalized = _canonical(text)
        return any(
            re.search(rf"(?<![\w])[בוהלמ]?{re.escape(alias)}(?![\w])", normalized)
            for alias in (_canonical(a) for a in self.aliases)
        )


def _canonical(text: str) -> str:
    return re.sub(r"[\s\-]+", " ", normalize_text(text)).strip().casefold()


TEL_AVIV = City(
    slug="tel-aviv",
    name_he="תל אביב יפו",
    aliases=(
        "תל אביב",
        "תל-אביב",
        "תל אביב-יפו",
        "תל אביב יפו",
        'ת"א',
        "יפו",
        "tel aviv",
        "jaffa",
    ),
    yad2_city_id=5000,
    madlan_slug="תל-אביב-יפו-ישראל",
)

CITIES: dict[str, City] = {TEL_AVIV.slug: TEL_AVIV}


def get_city(slug: str) -> City:
    try:
        return CITIES[slug]
    except KeyError:
        supported = ", ".join(sorted(CITIES))
        raise ValueError(f"Unsupported city {slug!r}. Supported: {supported}") from None
