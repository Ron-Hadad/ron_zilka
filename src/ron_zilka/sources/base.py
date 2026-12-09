"""The interface every listing source implements."""

import asyncio
import random
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from ron_zilka.cities import City
from ron_zilka.models import Listing, RawListing, Source

DETAIL_PAYLOAD_KEYS = ("details", "item", "phones")
"""Raw payload parts that only a listing's own page provides (browser sources)."""


@dataclass(frozen=True)
class FetchOptions:
    max_pages: int | None = None
    start_page: int = 1
    reveal_phones: bool = False
    headed: bool = False
    details: bool = True
    skip_details: Callable[[str], bool] | None = None
    """Returns True for listing ids whose detail page was already collected."""

    def wants_details(self, source_listing_id: str) -> bool:
        if not self.details:
            return False
        return not (self.skip_details and self.skip_details(source_listing_id))


@dataclass(frozen=True)
class Page:
    """One unit of progress (a results page or a catalog). Runs resume after the last page."""

    number: int
    listings: list[RawListing] = field(default_factory=list)
    is_last: bool = False


class ListingSource(Protocol):
    source: Source

    def fetch(self, city: City, options: FetchOptions) -> AsyncIterator[Page]: ...

    def parse(self, raw: RawListing) -> Listing | None:
        """Normalize a raw listing; None means it is out of scope (e.g. an office)."""
        ...


async def polite_pause(min_seconds: float, max_seconds: float) -> None:
    await asyncio.sleep(random.uniform(min_seconds, max_seconds))


def dig(data: Any, *keys: str) -> Any:
    """Safe nested lookup: dig(item, "address", "city", "text")."""
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def find_first(data: Any, keys: frozenset[str], predicate: Callable[[Any], bool]) -> Any:
    """Depth-first search for the first value under any of `keys` that satisfies `predicate`."""
    if isinstance(data, dict):
        for key, value in data.items():
            if key in keys and predicate(value):
                return value
        for value in data.values():
            if (found := find_first(value, keys, predicate)) is not None:
                return found
    elif isinstance(data, list):
        for value in data:
            if (found := find_first(value, keys, predicate)) is not None:
                return found
    return None


def localized(value: Any, *languages: str) -> str | None:
    """Pick a translation from {"he": ..., "en": ...} dictionaries; plain strings pass through."""
    if isinstance(value, str):
        return value or None
    if not isinstance(value, dict):
        return None
    for language in languages or ("he", "en"):
        if text := value.get(language):
            return str(text)
    return next((str(text) for text in value.values() if text), None)
