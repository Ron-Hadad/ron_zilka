"""Bidspirit real-estate auctions, via the official read-only bot feed.

Feed documentation: https://ai.bidspirit.com/llms.txt
Houses -> house documents (catalog lists) -> catalog documents (every lot, with a
`realEstate` block). Documents carry ETags, so unchanged ones cost a 304 on later runs.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

from ron_zilka.cities import City
from ron_zilka.http_client import CachedResponse, get_with_retry
from ron_zilka.log import get_logger
from ron_zilka.models import GushHelkaSource, Listing, RawListing, Source
from ron_zilka.parsing.address import parse_street_address
from ron_zilka.parsing.gush_helka import is_valid_gush
from ron_zilka.parsing.numbers import (
    first_int,
    parse_area,
    parse_floor,
    parse_price,
    parse_rooms,
)
from ron_zilka.parsing.property_type import classify_property_type, is_non_residential
from ron_zilka.parsing.text import clean_optional
from ron_zilka.sources.base import FetchOptions, Page, localized

FEED_HOUSES_URL = "https://ai.bidspirit.com/services/bots/houses"
REAL_ESTATE_HOST = "houses.bidspirit.com"
OPEN_CATALOG_STATES = frozenset({"READY", "RUNNING"})
_PRICE_FIELDS = ("startPrice", "buyNowPrice", "directSalePrice", "estimateMin")

log = get_logger(__name__)


class ConditionalCache(Protocol):
    def get(self, url: str) -> CachedResponse | None: ...

    def put(self, url: str, *, etag: str | None, body: str) -> None: ...


def is_real_estate_house(house: dict[str, Any]) -> bool:
    return urlparse(str(house.get("url", ""))).hostname == REAL_ESTATE_HOST and (
        house.get("country") == "IL"
    )


def is_open_catalog(catalog: dict[str, Any]) -> bool:
    if catalog.get("contentType") not in (None, "REAL_ESTATE"):
        return False
    return catalog.get("state") in OPEN_CATALOG_STATES or bool(catalog.get("availableLots"))


def lot_in_city(lot: dict[str, Any], catalog: dict[str, Any], city: City) -> bool:
    real_estate = lot.get("realEstate") or {}
    if real_estate.get("city"):
        return city.matches(str(real_estate["city"]))
    return any(
        city.matches(text)
        for text in (
            real_estate.get("description"),
            real_estate.get("address"),
            localized(catalog.get("name")),
        )
        if isinstance(text, str)
    )


class BidspiritSource:
    source = Source.BIDSPIRIT

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        cache: ConditionalCache | None = None,
        concurrency: int = 8,
    ) -> None:
        self._client = client
        self._cache = cache
        self._semaphore = asyncio.Semaphore(concurrency)

    async def _get_json(self, url: str) -> dict[str, Any]:
        cached = self._cache.get(url) if self._cache else None
        headers = {"If-None-Match": cached.etag} if cached and cached.etag else None
        async with self._semaphore:
            response = await get_with_retry(self._client, url, headers=headers)
        if response.status_code == httpx.codes.NOT_MODIFIED and cached:
            body = cached.body
        else:
            response.raise_for_status()
            body = response.text
            if self._cache:
                self._cache.put(url, etag=response.headers.get("etag"), body=body)
        data: dict[str, Any] = json.loads(body)
        return data

    async def _house_document(self, house: dict[str, Any]) -> dict[str, Any]:
        """A house document; reused from cache while the index reports the same catalog count."""
        url = str(house["feedUrl"])
        cached = self._cache.get(url) if self._cache else None
        if cached is not None:
            document: dict[str, Any] = json.loads(cached.body)
            if document.get("catalogsCount") == house.get("catalogsCount"):
                return document
        return await self._get_json(url)

    async def _house_documents(self, houses: list[dict[str, Any]]) -> list[dict[str, Any]]:
        results = await asyncio.gather(
            *(self._house_document(house) for house in houses),
            return_exceptions=True,
        )
        documents: list[dict[str, Any]] = []
        for house, result in zip(houses, results, strict=True):
            if isinstance(result, BaseException):
                log.warning("bidspirit.house_failed", house=house.get("code"), error=str(result))
            else:
                documents.append(result)
        return documents

    async def fetch(self, city: City, options: FetchOptions) -> AsyncIterator[Page]:
        index = await self._get_json(FEED_HOUSES_URL)
        houses = [h for h in index.get("houses", []) if is_real_estate_house(h)]
        log.info("bidspirit.houses", real_estate_houses=len(houses))

        documents = await self._house_documents(houses)
        catalogs = sorted(
            (
                catalog
                for document in documents
                for catalog in document.get("catalogs", [])
                if is_open_catalog(catalog)
            ),
            key=lambda catalog: str(catalog.get("feedUrl")),
        )
        log.info("bidspirit.open_catalogs", count=len(catalogs))
        if not catalogs:
            yield Page(number=1, is_last=True)
            return

        fetched = 0
        for number, catalog in enumerate(catalogs, start=1):
            if number < options.start_page:
                continue
            if options.max_pages is not None and fetched >= options.max_pages:
                return
            fetched += 1
            is_last = number == len(catalogs)
            try:
                document = await self._get_json(str(catalog["feedUrl"]))
            except httpx.HTTPError as error:
                log.warning(
                    "bidspirit.catalog_failed", url=catalog.get("feedUrl"), error=str(error)
                )
                yield Page(number=number, is_last=is_last)
                continue
            yield Page(number=number, listings=self._raw_listings(document, city), is_last=is_last)

    def _raw_listings(self, document: dict[str, Any], city: City) -> list[RawListing]:
        catalog = document.get("catalog", {})
        house = document.get("house", {})
        listings: list[RawListing] = []
        for lot in document.get("lots", []):
            if not lot.get("realEstate") or lot.get("sold") or lot.get("available") is False:
                continue
            if not lot_in_city(lot, catalog, city):
                continue
            listings.append(
                RawListing(
                    source=self.source,
                    source_listing_id=f"{house.get('code')}:{lot['id']}",
                    url=str(lot.get("url") or catalog.get("url") or ""),
                    payload={"lot": lot, "catalog": catalog, "house": house},
                )
            )
        return listings

    def parse(self, raw: RawListing) -> Listing | None:
        return parse_bidspirit_lot(raw)


def _price(lot: dict[str, Any], real_estate: dict[str, Any], currency: str | None) -> int | None:
    if currency not in (None, "ILS"):
        return None
    for value in (real_estate.get("minBidPrice"), *(lot.get(key) for key in _PRICE_FIELDS)):
        if (price := parse_price(value)) is not None:
            return price
    return None


def parse_bidspirit_lot(raw: RawListing) -> Listing | None:
    lot: dict[str, Any] = raw.payload["lot"]
    catalog: dict[str, Any] = raw.payload.get("catalog", {})
    house: dict[str, Any] = raw.payload.get("house", {})
    real_estate: dict[str, Any] = lot.get("realEstate") or {}

    label = clean_optional(real_estate.get("propertyType"))
    if is_non_residential(label):
        return None

    title = clean_optional(localized(catalog.get("name"))) or clean_optional(
        real_estate.get("description")
    )
    description_parts = [
        clean_optional(real_estate.get("description")),
        clean_optional(localized(lot.get("title"))),
        clean_optional(localized(lot.get("description"))),
        clean_optional(real_estate.get("notes")),
    ]
    description = "\n".join(dict.fromkeys(part for part in description_parts if part)) or None

    raw_address = clean_optional(real_estate.get("address"))
    address = parse_street_address(raw_address)

    floor, total_floors = parse_floor(real_estate.get("floor"))
    total_floors = total_floors or first_int(real_estate.get("floorsInBuilding"))

    gush = first_int(real_estate.get("block"))
    helka = first_int(real_estate.get("plot"))
    sub_helka = first_int(real_estate.get("subPlot"))
    if not is_valid_gush(gush) or helka is None:
        gush = helka = sub_helka = None

    return Listing(
        source=raw.source,
        source_listing_id=raw.source_listing_id,
        url=raw.url,
        title=title,
        description=description,
        price_ils=_price(lot, real_estate, catalog.get("currency") or lot.get("currency")),
        city=clean_optional(real_estate.get("city")),
        street=address.street,
        house_number=address.house_number,
        neighborhood=clean_optional(real_estate.get("neighborhood")),
        raw_address=raw_address,
        contact_name=clean_optional(localized(house.get("name"))),
        gush=gush,
        helka=helka,
        sub_helka=sub_helka,
        gush_helka_source=GushHelkaSource.LISTING if gush is not None else None,
        size_sqm=parse_area(real_estate.get("size")),
        rooms=parse_rooms(real_estate.get("rooms")),
        property_type=classify_property_type(label, description),
        property_type_label=label,
        floor=floor,
        total_floors=total_floors,
        raw_payload=raw.payload,
    )
