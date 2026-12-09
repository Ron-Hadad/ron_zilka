import json

import httpx
import pytest
import respx

from ron_zilka.cities import TEL_AVIV
from ron_zilka.http_client import CachedResponse
from ron_zilka.models import GushHelkaSource, PropertyType, RawListing, Source
from ron_zilka.sources.base import FetchOptions, Page
from ron_zilka.sources.bidspirit import (
    FEED_HOUSES_URL,
    BidspiritSource,
    is_open_catalog,
    is_real_estate_house,
    parse_bidspirit_lot,
)

from support import load_json

BOTS = "https://ai.bidspirit.com/services/bots"
HOUSES = ("ccr-law-nadlan", "iclaw-nadlan", "shefler-law")
CATALOGS = {"ccr-law-nadlan": 83968, "iclaw-nadlan": 83170, "shefler-law": 83327}


class MemoryCache:
    def __init__(self) -> None:
        self.entries: dict[str, CachedResponse] = {}

    def get(self, url: str) -> CachedResponse | None:
        return self.entries.get(url)

    def put(self, url: str, *, etag: str | None, body: str) -> None:
        self.entries[url] = CachedResponse(etag, body)


def mock_feed(router: respx.MockRouter) -> dict[str, respx.Route]:
    routes = {"index": router.get(FEED_HOUSES_URL).respond(json=load_json("bidspirit/houses.json"))}
    for house in HOUSES:
        routes[house] = router.get(f"{BOTS}/houses/{house}").respond(
            json=load_json(f"bidspirit/house_{house}.json"), headers={"ETag": f'"{house}"'}
        )
    for house, key in CATALOGS.items():
        routes[str(key)] = router.get(f"{BOTS}/catalogs/{house}/{key}").respond(
            json=load_json(f"bidspirit/catalog_{key}.json"), headers={"ETag": f'"{key}"'}
        )
    return routes


async def collect_pages(source: BidspiritSource, options: FetchOptions) -> list[Page]:
    return [page async for page in source.fetch(TEL_AVIV, options)]


@pytest.mark.anyio
async def test_fetch_yields_tel_aviv_lots_per_open_catalog() -> None:
    with respx.mock(assert_all_called=True) as router:
        mock_feed(router)
        async with httpx.AsyncClient() as client:
            pages = await collect_pages(BidspiritSource(client), FetchOptions())

    assert [page.number for page in pages] == [1, 2, 3]
    assert [len(page.listings) for page in pages] == [0, 1, 1]
    assert [page.is_last for page in pages] == [False, False, True]
    ids = [raw.source_listing_id for page in pages for raw in page.listings]
    assert ids == ["iclaw-nadlan:17210", "shefler-law:17231"]


@pytest.mark.anyio
async def test_fetch_respects_start_page_and_max_pages() -> None:
    with respx.mock(assert_all_called=False) as router:
        mock_feed(router)
        async with httpx.AsyncClient() as client:
            pages = await collect_pages(
                BidspiritSource(client), FetchOptions(start_page=2, max_pages=1)
            )
    assert [(page.number, page.is_last) for page in pages] == [(2, False)]


@pytest.mark.anyio
async def test_second_run_uses_cache() -> None:
    cache = MemoryCache()
    with respx.mock(assert_all_called=False) as router:
        routes = mock_feed(router)
        async with httpx.AsyncClient() as client:
            await collect_pages(BidspiritSource(client, cache=cache), FetchOptions())
        assert cache.entries[f"{BOTS}/houses/iclaw-nadlan"].etag == '"iclaw-nadlan"'

        routes["iclaw-nadlan"].reset()
        routes["83170"].respond(304)
        async with httpx.AsyncClient() as client:
            pages = await collect_pages(BidspiritSource(client, cache=cache), FetchOptions())

    assert not routes["iclaw-nadlan"].called, "houses with unchanged catalog counts are reused"
    assert routes["83170"].calls.last.request.headers["If-None-Match"] == '"83170"'
    assert sum(len(page.listings) for page in pages) == 2


@pytest.mark.anyio
async def test_house_with_new_catalogs_is_refetched() -> None:
    cache = MemoryCache()
    url = f"{BOTS}/houses/iclaw-nadlan"
    stale = load_json("bidspirit/house_iclaw-nadlan.json")
    stale["catalogsCount"] -= 1
    cache.put(url, etag='"old"', body=json.dumps(stale))
    with respx.mock(assert_all_called=False) as router:
        routes = mock_feed(router)
        async with httpx.AsyncClient() as client:
            await collect_pages(BidspiritSource(client, cache=cache), FetchOptions())
    assert routes["iclaw-nadlan"].calls.last.request.headers["If-None-Match"] == '"old"'


def test_house_and_catalog_filters() -> None:
    houses = load_json("bidspirit/houses.json")["houses"]
    assert sorted(h["code"] for h in houses if is_real_estate_house(h)) == sorted(HOUSES)
    catalogs = load_json("bidspirit/house_iclaw-nadlan.json")["catalogs"]
    assert [c["key"] for c in catalogs if is_open_catalog(c)] == [83170]


def _raw(catalog_key: int, house: str) -> RawListing:
    document = load_json(f"bidspirit/catalog_{catalog_key}.json")
    lot = document["lots"][0]
    return RawListing(
        source=Source.BIDSPIRIT,
        source_listing_id=f"{house}:{lot['id']}",
        url=lot["url"],
        payload={"lot": lot, "catalog": document["catalog"], "house": document["house"]},
    )


def test_parse_apartment_lot() -> None:
    listing = parse_bidspirit_lot(_raw(83170, "iclaw-nadlan"))
    assert listing is not None
    assert listing.property_type is PropertyType.APARTMENT
    assert listing.street == "לואי מרשל"
    assert listing.house_number == "43"
    assert listing.city == "תל אביב יפו"
    assert (listing.gush, listing.helka, listing.sub_helka) == (6212, 1107, 13)
    assert listing.gush_helka_source is GushHelkaSource.LISTING
    assert listing.description is not None
    assert 'תמ"א 38' in listing.description
    assert listing.url.startswith("https://houses.bidspirit.com/")


def test_parse_drops_invalid_block_number() -> None:
    listing = parse_bidspirit_lot(_raw(83327, "shefler-law"))
    assert listing is not None
    assert listing.property_type is PropertyType.OTHER
    assert listing.property_type_label == "מגרש"
    assert listing.gush is None
    assert listing.gush_helka_source is None


def test_parse_skips_offices() -> None:
    raw = _raw(83968, "ccr-law-nadlan")
    lot = {**raw.payload["lot"]}
    lot["realEstate"] = {**lot["realEstate"], "propertyType": "משרדים"}
    office = raw.model_copy(update={"payload": {**raw.payload, "lot": lot}})
    assert parse_bidspirit_lot(office) is None


def test_parse_reads_structured_fields_and_min_bid_price() -> None:
    raw = _raw(83968, "ccr-law-nadlan")
    lot = {**raw.payload["lot"]}
    lot["realEstate"] = {**lot["realEstate"], "minBidPrice": 1850000}
    listing = parse_bidspirit_lot(raw.model_copy(update={"payload": {**raw.payload, "lot": lot}}))
    assert listing is not None
    assert listing.price_ils == 1850000
    assert (listing.size_sqm, listing.rooms, listing.floor, listing.total_floors) == (73, 4, 5, 7)
    assert (listing.street, listing.house_number) == ("עמל", "33")
    assert (listing.gush, listing.helka, listing.sub_helka) == (6204, 636, 17)
