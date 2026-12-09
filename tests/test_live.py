"""Smoke tests against the real sites. Run manually: `pytest -m live`."""

import pytest

from ron_zilka.cities import TEL_AVIV
from ron_zilka.config import Settings
from ron_zilka.http_client import make_client
from ron_zilka.sources.base import FetchOptions
from ron_zilka.sources.bidspirit import BidspiritSource
from ron_zilka.sources.browser import open_browser
from ron_zilka.sources.madlan import MadlanSource

pytestmark = [pytest.mark.live, pytest.mark.anyio]

ONE_PAGE = FetchOptions(max_pages=1, details=False)


async def test_bidspirit_feed() -> None:
    async with make_client(Settings()) as client:
        source = BidspiritSource(client)
        pages = [page async for page in source.fetch(TEL_AVIV, ONE_PAGE)]
    assert pages


async def test_madlan_search_page(tmp_path_factory: pytest.TempPathFactory) -> None:
    settings = Settings(data_dir=tmp_path_factory.mktemp("live"))
    async with open_browser(settings, headed=False) as loader:
        source = MadlanSource(loader, settings)
        [page] = [page async for page in source.fetch(TEL_AVIV, ONE_PAGE)]
    listings = [listing for raw in page.listings if (listing := source.parse(raw))]
    assert listings
    assert all(listing.url.startswith("https://www.madlan.co.il/listings/") for listing in listings)
    assert any(listing.price_ils for listing in listings)
