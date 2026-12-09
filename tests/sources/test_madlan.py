import pytest

from ron_zilka.cities import TEL_AVIV
from ron_zilka.config import Settings
from ron_zilka.models import GushHelkaSource, PropertyType, RawListing, Source
from ron_zilka.sources.base import FetchOptions
from ron_zilka.sources.browser import BlockedError, LoadedPage, SourceLayoutError
from ron_zilka.sources.madlan import (
    MadlanSource,
    extract_state,
    is_blocked,
    listing_url,
    parse_listing_page,
    parse_search_page,
    search_url,
)

from support import FakeLoader, load_text

SEARCH = load_text("madlan/search_page.html")
PRIVATE = load_text("madlan/listing_private.html")
AGENT = load_text("madlan/listing_agent.html")
SETTINGS = Settings(min_delay_seconds=0, max_delay_seconds=0)
PRIVATE_ID = "DEhHZ4Z80CL"
AGENT_ID = "0JpdKf0tw9n"


def source_with(loader: FakeLoader) -> MadlanSource:
    return MadlanSource(loader, SETTINGS)


def test_search_urls() -> None:
    assert search_url(TEL_AVIV, 1) == (
        "https://www.madlan.co.il/for-sale/%D7%AA%D7%9C-%D7%90%D7%91%D7%99%D7%91-"
        "%D7%99%D7%A4%D7%95-%D7%99%D7%A9%D7%A8%D7%90%D7%9C"
    )
    assert search_url(TEL_AVIV, 2).endswith("?page=2")
    assert listing_url("abc") == "https://www.madlan.co.il/listings/abc"


def test_state_with_js_undefined_values_is_parsed() -> None:
    state = extract_state(SEARCH)
    assert state is not None
    search = parse_search_page(SEARCH)
    assert search is not None
    assert search.from_state
    assert search.total_pages == 184, "9,194 results at 50 per page"
    without_links = parse_search_page(SEARCH.replace("?page=184", "?page=45"))
    assert without_links is not None
    assert without_links.total_pages == 184, "pagination links don't decide the last page"
    assert [b["id"] for b in search.bulletins] == [
        PRIVATE_ID,
        AGENT_ID,
        "z9qaCmCchsn",
        "7mgJCualp0s",
    ], "projects are excluded"


def test_search_falls_back_to_listing_links() -> None:
    html = "".join(
        f'<a href="/listings/{listing_id}">x</a>' for listing_id in ("AAA111", "AAA111", "BBB222")
    )
    search = parse_search_page(html)
    assert search is not None
    assert not search.from_state
    assert search.total_pages is None
    assert [b["id"] for b in search.bulletins] == ["AAA111", "BBB222"]
    assert parse_search_page("<html></html>") is None


def test_listing_page_falls_back_to_title_metadata() -> None:
    html = PRIVATE.split("<script>")[0]
    bulletin = parse_listing_page(html, PRIVATE_ID)
    assert bulletin is not None
    assert bulletin["address"] == "רוחמה 24, נגה, תל אביב יפו"
    raw = RawListing(
        source=Source.MADLAN,
        source_listing_id=PRIVATE_ID,
        url=listing_url(PRIVATE_ID),
        payload={"bulletin": {"id": PRIVATE_ID}, "details": bulletin},
    )
    listing = source_with(FakeLoader({})).parse(raw)
    assert listing is not None
    assert (listing.price_ils, listing.street, listing.house_number) == (4_800_000, "רוחמה", "24")
    assert listing.property_type is PropertyType.APARTMENT


def test_challenge_detection() -> None:
    assert is_blocked(LoadedPage("u", "Access to this page has been denied", ""))
    assert is_blocked(LoadedPage("u", "", '<div id="px-captcha"></div>'))
    assert not is_blocked(LoadedPage("u", "מדלן", SEARCH))


@pytest.mark.anyio
async def test_fetch_search_page_only() -> None:
    loader = FakeLoader({search_url(TEL_AVIV, 1): SEARCH})
    source = source_with(loader)
    options = FetchOptions(max_pages=1, details=False)
    [page] = [page async for page in source.fetch(TEL_AVIV, options)]
    assert loader.loaded == [search_url(TEL_AVIV, 1)]
    assert not page.is_last

    by_id = {raw.source_listing_id: source.parse(raw) for raw in page.listings}
    mini = by_id["z9qaCmCchsn"]
    assert mini is not None
    assert mini.property_type is PropertyType.MINI_PENTHOUSE
    assert by_id["7mgJCualp0s"] is not None
    assert by_id["7mgJCualp0s"].property_type is PropertyType.DUAL_FAMILY

    private = by_id[PRIVATE_ID]
    assert private is not None
    assert (private.street, private.house_number, private.neighborhood) == ("רוחמה", "24", "נגה")
    assert (private.price_ils, private.size_sqm, private.rooms, private.floor) == (
        4_800_000,
        78,
        3,
        5,
    )
    assert private.is_agent is False
    assert private.lat == pytest.approx(32.054983)


@pytest.mark.anyio
async def test_fetch_with_details_adds_contacts_and_gush_helka() -> None:
    loader = FakeLoader(
        {
            search_url(TEL_AVIV, 1): SEARCH,
            listing_url(PRIVATE_ID): PRIVATE,
            listing_url(AGENT_ID): AGENT,
        }
    )
    options = FetchOptions(
        max_pages=1, skip_details=lambda listing_id: listing_id not in {PRIVATE_ID, AGENT_ID}
    )
    source = source_with(loader)
    [page] = [page async for page in source.fetch(TEL_AVIV, options)]
    assert loader.loaded[1:] == [listing_url(PRIVATE_ID), listing_url(AGENT_ID)]
    by_id = {raw.source_listing_id: source.parse(raw) for raw in page.listings}

    private = by_id[PRIVATE_ID]
    assert private is not None
    assert (private.gush, private.helka, private.gush_helka_source) == (
        7016,
        47,
        GushHelkaSource.LISTING,
    )
    assert private.total_floors == 8
    assert private.contact_name == "ישראל"
    assert private.phones == ["+972507654321", "+972737000001"]
    assert private.description is not None and "נגה" in private.description

    agent = by_id[AGENT_ID]
    assert agent is not None
    assert agent.is_agent
    assert agent.contact_name == "רונית כהן (Franchi Real Estate)"
    assert agent.phones[0] == "+972547654321"
    assert agent.gush is None


@pytest.mark.anyio
async def test_challenge_and_layout_errors_are_raised() -> None:
    url = search_url(TEL_AVIV, 1)
    blocked = FakeLoader({url: ""}, titles={url: "Access to this page has been denied"})
    with pytest.raises(BlockedError):
        _ = [page async for page in source_with(blocked).fetch(TEL_AVIV, FetchOptions())]

    changed = FakeLoader({url: "<html><body>new layout</body></html>"})
    with pytest.raises(SourceLayoutError):
        _ = [page async for page in source_with(changed).fetch(TEL_AVIV, FetchOptions())]


@pytest.mark.anyio
async def test_empty_page_ends_the_run() -> None:
    empty = SEARCH.replace('"type": "bulletin"', '"type": "project"')
    loader = FakeLoader({search_url(TEL_AVIV, 5): empty})
    options = FetchOptions(start_page=5, details=False)
    pages = [page async for page in source_with(loader).fetch(TEL_AVIV, options)]
    assert [(page.listings, page.is_last) for page in pages] == [([], True)]
