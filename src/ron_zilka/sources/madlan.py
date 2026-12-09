"""Madlan for-sale listings, read from the state embedded in the public pages.

Search pages (`/for-sale/<city>?page=N`) embed `window.__SSR_HYDRATED_CONTEXT__` with about
34 listings each. Listing pages (`/listings/<id>`) add the description, total floors, contact
details and often Gush/Helka. robots.txt disallows `/api2/`, which this module never calls.
If the embedded state disappears, the module falls back to listing links and page metadata.
"""

import html as html_lib
import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from ron_zilka.cities import City
from ron_zilka.config import Settings
from ron_zilka.log import get_logger
from ron_zilka.models import GushHelkaSource, Listing, PropertyType, RawListing, Source
from ron_zilka.parsing.address import parse_street_address
from ron_zilka.parsing.gush_helka import is_valid_gush
from ron_zilka.parsing.numbers import first_int, parse_area, parse_floor, parse_price, parse_rooms
from ron_zilka.parsing.phones import merge_phones, normalize_phone
from ron_zilka.parsing.property_type import classify_property_type
from ron_zilka.parsing.text import clean_optional, normalize_text
from ron_zilka.sources.base import FetchOptions, Page, dig, polite_pause
from ron_zilka.sources.browser import LoadedPage, PageLoader, SourceLayoutError, extract_meta

BASE_URL = "https://www.madlan.co.il"

BUILDING_CLASSES: dict[str, PropertyType] = {
    "flat": PropertyType.APARTMENT,
    "apartment": PropertyType.APARTMENT,
    "studio": PropertyType.APARTMENT,
    "penthouse": PropertyType.PENTHOUSE,
    "roofflat": PropertyType.PENTHOUSE,
    "minipenthouse": PropertyType.MINI_PENTHOUSE,
    "gardenapartment": PropertyType.GARDEN_APARTMENT,
    "duplex": PropertyType.DUPLEX,
    "triplex": PropertyType.DUPLEX,
    "cottage": PropertyType.COTTAGE,
    "dualcottage": PropertyType.DUAL_FAMILY,
    "twofamilydwelling": PropertyType.DUAL_FAMILY,
    "privatehouse": PropertyType.PRIVATE_HOUSE,
    "villa": PropertyType.PRIVATE_HOUSE,
}
NON_RESIDENTIAL_CLASSES = frozenset({"office", "shop", "store", "storage", "parking", "warehouse"})

_STATE = re.compile(r"window\.__SSR_HYDRATED_CONTEXT__\s*=\s*(.*?);?\s*</script>", re.DOTALL)
_JS_UNDEFINED = re.compile(r"(?<=[:\[,])(\s*)undefined(?=\s*[,\]}])")
_LISTING_LINK = re.compile(r'href="(?:https://www\.madlan\.co\.il)?/listings/([A-Za-z0-9_-]+)"')
DEFAULT_PAGE_SIZE = 50
_TITLE = re.compile(r"<title>(.*?)</title>", re.DOTALL)
_TITLE_LISTING = re.compile(
    r"^(?P<kind>[^:|]+?)\s+למכירה:\s*(?P<address>.+?)\s+ב-\s*(?P<price>[\d,]+)"
)

log = get_logger(__name__)


def search_url(city: City, page: int) -> str:
    if city.madlan_slug is None:
        raise ValueError(f"No Madlan slug configured for {city.slug}")
    url = f"{BASE_URL}/for-sale/{quote(city.madlan_slug)}"
    return f"{url}?page={page}" if page > 1 else url


def listing_url(listing_id: str) -> str:
    return f"{BASE_URL}/listings/{listing_id}"


def is_blocked(page: LoadedPage) -> bool:
    title = page.title.lower()
    return (
        "px-captcha" in page.html
        or "access to this page has been denied" in title
        or "just a moment" in title
        or "captcha" in title
    )


def extract_state(html: str) -> dict[str, Any] | None:
    match = _STATE.search(html)
    if not match:
        return None
    try:
        state: dict[str, Any] = json.loads(_JS_UNDEFINED.sub(r"\1null", match[1].strip()))
    except json.JSONDecodeError:
        return None
    return state


@dataclass(frozen=True)
class SearchPage:
    bulletins: list[dict[str, Any]]
    total_pages: int | None
    from_state: bool


def _pages_from_state(search_list: Any) -> int | None:
    """Result pages per the state: results (listings and projects) over the page size."""
    total = first_int(dig(search_list, "data", "searchPoiV2", "total"))
    limit = first_int(dig(search_list, "meta", "variables", "limit")) or DEFAULT_PAGE_SIZE
    return -(-total // limit) if total is not None else None


def parse_search_page(html: str) -> SearchPage | None:
    state = extract_state(html)
    search_list = dig(state, "reduxInitialState", "domainData", "searchList")
    poi = dig(search_list, "data", "searchPoiV2", "poi")
    if isinstance(poi, list):
        bulletins = [p for p in poi if isinstance(p, dict) and p.get("type") == "bulletin"]
        return SearchPage(bulletins, _pages_from_state(search_list), from_state=True)
    ids = list(dict.fromkeys(_LISTING_LINK.findall(html)))
    if ids:
        # Pagination links show only nearby pages, so they can't tell where the results end.
        return SearchPage([{"id": listing_id} for listing_id in ids], None, from_state=False)
    return None


def parse_listing_page(html: str, listing_id: str) -> dict[str, Any] | None:
    """The full bulletin from a listing page, or a minimal one built from page metadata."""
    state = extract_state(html)
    found = dig(state, "reduxInitialState", "domainData", "bulletinsByIds", "data", "poiByIds")
    for bulletin in found if isinstance(found, list) else []:
        if isinstance(bulletin, dict) and bulletin.get("id") == listing_id:
            return bulletin
    return _bulletin_from_metadata(html, listing_id)


def _bulletin_from_metadata(html: str, listing_id: str) -> dict[str, Any] | None:
    title = _TITLE.search(html)
    match = _TITLE_LISTING.search(normalize_text(html_lib.unescape(title[1]))) if title else None
    if not match:
        return None
    return {
        "id": listing_id,
        "address": match["address"],
        "price": match["price"],
        "propertyTypeLabel": match["kind"],
        "description": extract_meta(html, "og:description"),
    }


def lot_in_city(bulletin: dict[str, Any], city: City) -> bool:
    city_name = dig(bulletin, "addressDetails", "city") or bulletin.get("address")
    return not isinstance(city_name, str) or city.matches(city_name)


class MadlanSource:
    source = Source.MADLAN

    def __init__(self, loader: PageLoader, settings: Settings) -> None:
        self._loader = loader
        self._min_delay = settings.min_delay_seconds
        self._max_delay = settings.max_delay_seconds

    async def _pause(self) -> None:
        await polite_pause(self._min_delay, self._max_delay)

    async def fetch(self, city: City, options: FetchOptions) -> AsyncIterator[Page]:
        number = max(options.start_page, 1)
        fetched = 0
        seen: set[str] = set()
        while options.max_pages is None or fetched < options.max_pages:
            if fetched:
                await self._pause()
            loaded = await self._loader.load(search_url(city, number), is_blocked=is_blocked)
            search = parse_search_page(loaded.html)
            if search is None:
                raise SourceLayoutError(f"Madlan search page {number} has no listings")
            if not search.from_state:
                log.warning("madlan.state_missing", page=number, fallback="listing links")
            fetched += 1

            listings: list[RawListing] = []
            for bulletin in search.bulletins:
                listing_id = str(bulletin["id"])
                if listing_id in seen or not lot_in_city(bulletin, city):
                    continue
                seen.add(listing_id)
                payload: dict[str, Any] = {"bulletin": bulletin}
                if not search.from_state or options.wants_details(listing_id):
                    await self._pause()
                    if details := await self._details(listing_id):
                        payload["details"] = details
                listings.append(
                    RawListing(
                        source=self.source,
                        source_listing_id=listing_id,
                        url=listing_url(listing_id),
                        payload=payload,
                    )
                )

            is_last = not search.bulletins or (
                search.total_pages is not None and number >= search.total_pages
            )
            log.info(
                "madlan.page", page=number, total_pages=search.total_pages, listings=len(listings)
            )
            yield Page(number=number, listings=listings, is_last=is_last)
            if is_last:
                return
            number += 1

    async def _details(self, listing_id: str) -> dict[str, Any] | None:
        log.debug("madlan.details", listing_id=listing_id)
        loaded = await self._loader.load(listing_url(listing_id), is_blocked=is_blocked)
        return parse_listing_page(loaded.html, listing_id)

    def parse(self, raw: RawListing) -> Listing | None:
        return parse_madlan_bulletin(raw)


def _contact(poc: dict[str, Any]) -> tuple[str | None, list[str]]:
    contacts = [poc.get("contactInfo"), poc.get("agentContact"), poc.get("officeContact")]
    numbers = [dig(contact, "phone") for contact in contacts] + [poc.get("displayNumber")]
    phones = merge_phones(
        [phone for value in numbers if value and (phone := normalize_phone(str(value)))]
    )
    name = clean_optional(poc.get("name")) or next(
        (clean_optional(dig(contact, "name")) for contact in contacts if dig(contact, "name")),
        None,
    )
    company = clean_optional(poc.get("company"))
    if company and name and company != name:
        name = f"{name} ({company})"
    return name or company, phones


def parse_madlan_bulletin(raw: RawListing) -> Listing | None:
    bulletin: dict[str, Any] = {**raw.payload["bulletin"], **(raw.payload.get("details") or {})}
    building_class = clean_optional(bulletin.get("buildingClass"))
    if building_class and building_class.lower() in NON_RESIDENTIAL_CLASSES:
        return None

    address = bulletin.get("addressDetails") or {}
    structured = bulletin.get("structuredAddress") or {}
    raw_address = clean_optional(bulletin.get("address"))
    from_text = parse_street_address(raw_address)
    street = clean_optional(address.get("streetName") or structured.get("streetName"))
    street = street or from_text.street
    house_number = clean_optional(address.get("streetNumber")) or from_text.house_number
    neighborhood = clean_optional(address.get("neighbourhood") or structured.get("neighbourhood"))
    description = clean_optional(bulletin.get("description"))

    gush = first_int(structured.get("block"))
    helka = first_int(structured.get("parcel"))
    if not is_valid_gush(gush) or helka is None:
        gush = helka = None

    floor, total_floors = parse_floor(bulletin.get("floor"))
    total_floors = total_floors or first_int(bulletin.get("floors"))
    poc = bulletin.get("poc") or {}
    contact_name, phones = _contact(poc)

    label = building_class or clean_optional(bulletin.get("propertyTypeLabel"))
    property_type = (BUILDING_CLASSES.get(building_class.lower()) if building_class else None) or (
        classify_property_type(label, description)
    )
    location = bulletin.get("locationPoint") or {}

    return Listing(
        source=raw.source,
        source_listing_id=raw.source_listing_id,
        url=raw.url,
        title=", ".join(part for part in (raw_address, neighborhood) if part) or None,
        description=description,
        price_ils=parse_price(bulletin.get("price")),
        city=clean_optional(address.get("city") or structured.get("city")),
        street=street,
        house_number=house_number,
        neighborhood=neighborhood,
        raw_address=raw_address,
        lat=location.get("lat"),
        lon=location.get("lng"),
        phones=phones,
        contact_name=contact_name,
        is_agent={"agent": True, "private": False}.get(str(poc.get("type"))),
        gush=gush,
        helka=helka,
        gush_helka_source=GushHelkaSource.LISTING if gush is not None else None,
        size_sqm=parse_area(bulletin.get("area")),
        rooms=parse_rooms(bulletin.get("beds")),
        property_type=property_type,
        property_type_label=label,
        floor=floor,
        total_floors=total_floors,
        raw_payload=raw.payload,
    )
