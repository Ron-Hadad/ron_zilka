"""Yad2 for-sale listings, read from the Next.js state embedded in the public pages.

robots.txt disallows `/api/` and `page=0`/`page=-` URLs, so this module only loads the
public feed (`/realestate/forsale?city=..&page=N`, N >= 1) and item pages, at a human pace.
Yad2 is protected by Radware Bot Manager: a challenge must be solved in headed mode.
"""

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any

from ron_zilka.cities import City
from ron_zilka.config import Settings
from ron_zilka.log import get_logger
from ron_zilka.models import Listing, RawListing, Source
from ron_zilka.parsing.numbers import first_int, parse_area, parse_floor, parse_price, parse_rooms
from ron_zilka.parsing.phones import merge_phones, normalize_phone
from ron_zilka.parsing.property_type import classify_property_type, is_non_residential
from ron_zilka.parsing.text import clean_optional
from ron_zilka.sources.base import FetchOptions, Page, dig, find_first, polite_pause
from ron_zilka.sources.browser import (
    LoadedPage,
    PageLoader,
    SourceLayoutError,
    extract_meta,
    extract_next_data,
)

BASE_URL = "https://www.yad2.co.il"
FEED_QUERY = "realestate-forsale-feed"
LISTING_GROUPS = ("platinum", "kingOfTheHar", "trio", "booster", "leadingBroker", "yad2")
"""Feed groups holding individual listings ("yad1" holds new-construction projects)."""
PHONE_BUTTON_NAMES = ("הצגת מספר טלפון", "הצג מספר טלפון", "הצגת טלפון", "הצג טלפון")
_DESCRIPTION_KEYS = frozenset({"description", "searchText"})
_TOTAL_FLOORS_KEYS = frozenset({"buildingTopFloor", "totalFloors", "floorsInBuilding"})
_CONTACT_NAME_KEYS = frozenset({"name", "contactName"})

log = get_logger(__name__)


def feed_url(city: City, page: int) -> str:
    return f"{BASE_URL}/realestate/forsale?city={city.yad2_city_id}&page={page}"


def item_url(token: str) -> str:
    return f"{BASE_URL}/realestate/item/{token}"


def is_blocked(page: LoadedPage) -> bool:
    url = page.url.lower()
    title = page.title.lower()
    return "perfdrive.com" in url or "shieldsquare" in url or "captcha" in title


@dataclass(frozen=True)
class Feed:
    items: list[dict[str, Any]]
    total_pages: int | None


def _queries(next_data: dict[str, Any]) -> list[dict[str, Any]]:
    queries = dig(next_data, "props", "pageProps", "dehydratedState", "queries")
    return queries if isinstance(queries, list) else []


def _listing_items(data: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for group in LISTING_GROUPS:
        for item in data.get(group) or []:
            if isinstance(item, dict) and item.get("token") and item.get("address"):
                yield item


def parse_feed(next_data: dict[str, Any]) -> Feed | None:
    """Listings of a feed page, de-duplicated (promoted ads repeat across groups)."""
    for query in _queries(next_data):
        key = query.get("queryKey") or []
        if not key or key[0] != FEED_QUERY:
            continue
        data = dig(query, "state", "data")
        if not isinstance(data, dict):
            return None
        unique = {item["token"]: item for item in _listing_items(data)}
        return Feed(
            items=list(unique.values()),
            total_pages=first_int(dig(data, "pagination", "totalPages")),
        )
    return None


def _is_item(value: Any, token: str) -> bool:
    return isinstance(value, dict) and value.get("token") == token


def extract_item(next_data: dict[str, Any], token: str) -> dict[str, Any] | None:
    """The richest object with this token in an item page's dehydrated queries."""
    candidates = [
        data
        for query in _queries(next_data)
        if _is_item(data := dig(query, "state", "data"), token)
    ]
    return max(candidates, key=len, default=None)


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def item_details(item: dict[str, Any] | None, html: str) -> dict[str, Any]:
    """Fields that only an item page has: free text, total floors, contact name."""
    description = find_first(item, _DESCRIPTION_KEYS, _is_text)
    total_floors = find_first(item, _TOTAL_FLOORS_KEYS, lambda v: first_int(v) is not None)
    contact = dig(item, "customer") or dig(item, "contactInfo")
    contact_name = find_first(contact, _CONTACT_NAME_KEYS, _is_text)
    return {
        "description": description or extract_meta(html, "og:description"),
        "house_number": dig(item, "address", "house", "number"),
        "total_floors": first_int(total_floors),
        "contact_name": contact_name,
    }


class Yad2Source:
    source = Source.YAD2

    def __init__(self, loader: PageLoader, settings: Settings) -> None:
        self._loader = loader
        self._min_delay = settings.min_delay_seconds
        self._max_delay = settings.max_delay_seconds

    async def _pause(self) -> None:
        await polite_pause(self._min_delay, self._max_delay)

    async def fetch(self, city: City, options: FetchOptions) -> AsyncIterator[Page]:
        if city.yad2_city_id is None:
            raise ValueError(f"No Yad2 city id configured for {city.slug}")
        number = max(options.start_page, 1)
        fetched = 0
        seen: set[str] = set()
        while options.max_pages is None or fetched < options.max_pages:
            if fetched:
                await self._pause()
            loaded = await self._loader.load(feed_url(city, number), is_blocked=is_blocked)
            next_data = extract_next_data(loaded.html)
            feed = parse_feed(next_data) if next_data else None
            if feed is None:
                raise SourceLayoutError(f"Yad2 feed page {number} has no listings state")
            fetched += 1

            listings: list[RawListing] = []
            for item in feed.items:
                token = str(item["token"])
                if token in seen or dig(item, "address", "city", "id") not in (
                    None,
                    city.yad2_city_id,
                ):
                    continue
                seen.add(token)
                payload: dict[str, Any] = {"feed": item}
                if options.wants_details(token):
                    await self._pause()
                    payload |= await self._details(token, reveal_phones=options.reveal_phones)
                listings.append(
                    RawListing(
                        source=self.source,
                        source_listing_id=token,
                        url=item_url(token),
                        payload=payload,
                    )
                )

            is_last = not feed.items or (
                feed.total_pages is not None and number >= feed.total_pages
            )
            log.info("yad2.page", page=number, total_pages=feed.total_pages, listings=len(listings))
            yield Page(number=number, listings=listings, is_last=is_last)
            if is_last:
                return
            number += 1

    async def _details(self, token: str, *, reveal_phones: bool) -> dict[str, Any]:
        log.debug("yad2.details", token=token)
        loaded = await self._loader.load(item_url(token), is_blocked=is_blocked)
        next_data = extract_next_data(loaded.html)
        item = extract_item(next_data, token) if next_data else None
        details: dict[str, Any] = {"details": item_details(item, loaded.html)}
        if item is not None:
            details["item"] = item
        if reveal_phones:
            details["phones"] = await self._loader.reveal_tel_links(PHONE_BUTTON_NAMES)
        return details

    def parse(self, raw: RawListing) -> Listing | None:
        return parse_yad2_item(raw)


def parse_yad2_item(raw: RawListing) -> Listing | None:
    feed: dict[str, Any] = raw.payload["feed"]
    item: dict[str, Any] = raw.payload.get("item") or {}
    details: dict[str, Any] = raw.payload.get("details") or {}

    label = clean_optional(dig(feed, "additionalDetails", "property", "text"))
    if is_non_residential(label):
        return None

    address = feed.get("address") or {}
    street = clean_optional(dig(address, "street", "text"))
    house_number = clean_optional(
        str(number)
        if (number := dig(address, "house", "number") or details.get("house_number"))
        else None
    )
    neighborhood = clean_optional(dig(address, "neighborhood", "text"))
    city = clean_optional(dig(address, "city", "text"))
    raw_address = ", ".join(
        part
        for part in (" ".join(filter(None, (street, house_number))), neighborhood, city)
        if part
    )

    floor, total_floors = parse_floor(dig(address, "house", "floor"))
    total_floors = total_floors or details.get("total_floors")
    description = clean_optional(details.get("description"))
    extra = feed.get("additionalDetails") or {}
    ad_type = feed.get("adType")
    phones = merge_phones(
        [phone for value in raw.payload.get("phones", []) if (phone := normalize_phone(str(value)))]
    )

    return Listing(
        source=raw.source,
        source_listing_id=raw.source_listing_id,
        url=raw.url,
        title=", ".join(part for part in (label, raw_address) if part) or None,
        description=description,
        price_ils=parse_price(feed.get("price") or item.get("price")),
        city=city,
        street=street,
        house_number=house_number,
        neighborhood=neighborhood,
        raw_address=raw_address or None,
        lat=dig(address, "coords", "lat"),
        lon=dig(address, "coords", "lon"),
        phones=phones,
        contact_name=clean_optional(dig(feed, "customer", "agencyName"))
        or clean_optional(details.get("contact_name")),
        is_agent={"commercial": True, "private": False}.get(str(ad_type)),
        size_sqm=parse_area(extra.get("squareMeter") or dig(feed, "metaData", "squareMeterBuild")),
        rooms=parse_rooms(extra.get("roomsCount")),
        property_type=classify_property_type(label, description),
        property_type_label=label,
        floor=floor,
        total_floors=total_floors,
        raw_payload=raw.payload,
    )
