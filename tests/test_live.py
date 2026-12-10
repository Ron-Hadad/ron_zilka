"""Smoke tests against the real sites. Run manually: `pytest -m live`."""

import pytest

from ron_zilka.cities import TEL_AVIV
from ron_zilka.config import Settings
from ron_zilka.enrich.tlv_parcel_context import TelAvivParcelContext
from ron_zilka.http_client import make_client
from ron_zilka.rights.sheet_parser import parse_sheet
from ron_zilka.rights.tlv_sheet import TelAvivRightsSheet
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


async def test_tel_aviv_rights_sheet() -> None:
    async with make_client(Settings()) as client:
        provider = TelAvivRightsSheet(client)
        index = await provider.options(6212, 543)
        assert index is not None and index.options
        pdf = await provider.report(index, index.options[0])
        context = await TelAvivParcelContext(client, cache=None).fetch(6212, 543)
    sheet = parse_sheet(pdf)
    assert sheet.lot_area_sqm and sheet.street
    assert sheet.items and sheet.plans
    assert context is not None and context.polygon_wkt
