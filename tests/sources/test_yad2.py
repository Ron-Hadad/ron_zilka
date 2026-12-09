import pytest

from ron_zilka.cities import TEL_AVIV
from ron_zilka.config import Settings
from ron_zilka.models import PropertyType, RawListing, Source
from ron_zilka.sources.base import FetchOptions
from ron_zilka.sources.browser import (
    BlockedError,
    LoadedPage,
    SourceLayoutError,
    extract_next_data,
)
from ron_zilka.sources.yad2 import (
    Yad2Source,
    feed_url,
    is_blocked,
    item_url,
    parse_feed,
)

from support import FakeLoader, load_text

FEED = load_text("yad2/feed_page.html")
ITEM = load_text("yad2/item_page.html")
SETTINGS = Settings(min_delay_seconds=0, max_delay_seconds=0)


def source_with(loader: FakeLoader) -> Yad2Source:
    return Yad2Source(loader, SETTINGS)


def test_parse_feed_dedupes_and_skips_agency_cards() -> None:
    data = extract_next_data(FEED)
    assert data is not None
    feed = parse_feed(data)
    assert feed is not None
    assert feed.total_pages == 257
    tokens = [item["token"] for item in feed.items]
    assert len(tokens) == len(set(tokens)) == 4
    assert "khgrdgwx" in tokens


def test_feed_urls_avoid_disallowed_paths() -> None:
    assert feed_url(TEL_AVIV, 1) == "https://www.yad2.co.il/realestate/forsale?city=5000&page=1"
    assert "/api/" not in feed_url(TEL_AVIV, 3)
    assert item_url("abc") == "https://www.yad2.co.il/realestate/item/abc"


def test_radware_challenge_is_detected() -> None:
    assert is_blocked(LoadedPage("https://validate.perfdrive.com/x", "", ""))
    assert is_blocked(LoadedPage("https://www.yad2.co.il/", "Radware Bot Manager Captcha", ""))
    assert not is_blocked(LoadedPage("https://www.yad2.co.il/", "יד2", FEED))


@pytest.mark.anyio
async def test_fetch_without_details_reads_only_the_feed() -> None:
    loader = FakeLoader({feed_url(TEL_AVIV, 1): FEED})
    source = source_with(loader)
    pages = [
        page async for page in source.fetch(TEL_AVIV, FetchOptions(max_pages=1, details=False))
    ]
    assert loader.loaded == [feed_url(TEL_AVIV, 1)]
    [page] = pages
    assert not page.is_last
    assert len(page.listings) == 4

    by_id = {raw.source_listing_id: source.parse(raw) for raw in page.listings}
    penthouse = by_id["a1s8n7zl"]
    assert penthouse is not None
    assert penthouse.property_type is PropertyType.PENTHOUSE
    assert penthouse.is_agent
    assert penthouse.contact_name == "פאר תיווך נכסים"
    assert (penthouse.price_ils, penthouse.size_sqm, penthouse.floor) == (36_000_000, 339, 5)

    private = by_id["khgrdgwx"]
    assert private is not None
    assert private.is_agent is False
    assert (private.street, private.house_number, private.rooms) == ("נחום סוקולוב", "107", 3)
    assert private.lat is not None
    assert private.url == item_url("khgrdgwx")


@pytest.mark.anyio
async def test_fetch_with_details_adds_description_and_phones() -> None:
    loader = FakeLoader(
        {feed_url(TEL_AVIV, 1): FEED, item_url("khgrdgwx"): ITEM}, tel_links=["050-7654321"]
    )
    options = FetchOptions(
        max_pages=1, reveal_phones=True, skip_details=lambda token: token != "khgrdgwx"
    )
    [page] = [page async for page in source_with(loader).fetch(TEL_AVIV, options)]
    assert loader.loaded == [feed_url(TEL_AVIV, 1), item_url("khgrdgwx")]
    assert loader.reveals == 1

    raw = next(raw for raw in page.listings if raw.source_listing_id == "khgrdgwx")
    listing = source_with(loader).parse(raw)
    assert listing is not None
    assert listing.description is not None and "זכויות בנייה" in listing.description
    assert listing.total_floors == 6
    assert listing.phones == ["+972507654321"]
    assert listing.contact_name == "דני"


@pytest.mark.anyio
async def test_fetch_stops_at_the_last_page() -> None:
    loader = FakeLoader({feed_url(TEL_AVIV, 257): FEED})
    options = FetchOptions(start_page=257, details=False)
    pages = [page async for page in source_with(loader).fetch(TEL_AVIV, options)]
    assert [page.is_last for page in pages] == [True]


@pytest.mark.anyio
async def test_challenge_and_layout_errors_are_raised() -> None:
    url = feed_url(TEL_AVIV, 1)
    blocked = FakeLoader({url: "<html></html>"}, titles={url: "Radware Bot Manager Captcha"})
    with pytest.raises(BlockedError):
        _ = [page async for page in source_with(blocked).fetch(TEL_AVIV, FetchOptions())]

    changed = FakeLoader({url: "<html><body>new layout</body></html>"})
    with pytest.raises(SourceLayoutError):
        _ = [page async for page in source_with(changed).fetch(TEL_AVIV, FetchOptions())]


def test_parse_skips_non_residential() -> None:
    raw = RawListing(
        source=Source.YAD2,
        source_listing_id="x",
        url=item_url("x"),
        payload={"feed": {"token": "x", "additionalDetails": {"property": {"text": "משרד"}}}},
    )
    assert source_with(FakeLoader({})).parse(raw) is None
