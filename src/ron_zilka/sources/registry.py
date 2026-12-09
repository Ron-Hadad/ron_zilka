"""Construction of sources, including the browser lifecycle for browser-based ones."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from sqlalchemy.orm import Session, sessionmaker

from ron_zilka.config import Settings
from ron_zilka.db.repository import HttpCacheRepository
from ron_zilka.models import Source
from ron_zilka.sources.base import FetchOptions, ListingSource


def uses_browser(source: Source) -> bool:
    """Return True if the source requires a Playwright browser session."""
    return source is not Source.BIDSPIRIT


@asynccontextmanager
async def open_source(
    source: Source,
    *,
    client: httpx.AsyncClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    options: FetchOptions,
) -> AsyncIterator[ListingSource]:
    if source is Source.BIDSPIRIT:
        from ron_zilka.sources.bidspirit import BidspiritSource

        yield BidspiritSource(
            client,
            cache=HttpCacheRepository(session_factory),
            concurrency=settings.http_concurrency,
        )
        return

    from ron_zilka.sources.browser import open_browser

    async with open_browser(settings, headed=options.headed) as browser:
        if source is Source.YAD2:
            from ron_zilka.sources.yad2 import Yad2Source

            yield Yad2Source(browser, settings)
        else:
            from ron_zilka.sources.madlan import MadlanSource

            yield MadlanSource(browser, settings)
