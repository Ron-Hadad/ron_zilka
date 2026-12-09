"""Playwright browser session shared by browser-based sources (Yad2, Madlan).

A persistent profile keeps cookies between runs, so a bot challenge solved once in headed
mode (`--headed`) usually stays solved for later headless runs.
"""

import asyncio
import html as html_lib
import json
import re
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from playwright.async_api import BrowserContext, async_playwright
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page as BrowserTab
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ron_zilka.config import Settings
from ron_zilka.log import get_logger

NAVIGATION_TIMEOUT_MS = 60_000
TEL_LINK_TIMEOUT_MS = 5_000
_CHALLENGE_POLL_SECONDS = 2.0

log = get_logger(__name__)


@dataclass(frozen=True)
class LoadedPage:
    url: str
    title: str
    html: str


BlockCheck = Callable[[LoadedPage], bool]


class BlockedError(RuntimeError):
    """The site served a bot challenge that was not solved."""


class SourceLayoutError(RuntimeError):
    """A page loaded but did not contain the data structure the parser expects."""


class PageLoader(Protocol):
    async def load(self, url: str, *, is_blocked: BlockCheck) -> LoadedPage: ...

    async def reveal_tel_links(self, button_names: Sequence[str]) -> list[str]:
        """Click the first matching button on the current page and return `tel:` numbers."""
        ...


class BrowserPageLoader:
    def __init__(
        self, context: BrowserContext, *, headed: bool, challenge_wait_seconds: float
    ) -> None:
        self._context = context
        self._headed = headed
        self._challenge_wait_seconds = challenge_wait_seconds
        self._tab: BrowserTab | None = None

    async def _get_tab(self) -> BrowserTab:
        if self._tab is None or self._tab.is_closed():
            self._tab = (
                self._context.pages[0] if self._context.pages else await self._context.new_page()
            )
        return self._tab

    @staticmethod
    async def _snapshot(tab: BrowserTab) -> LoadedPage:
        return LoadedPage(url=tab.url, title=await tab.title(), html=await tab.content())

    async def load(self, url: str, *, is_blocked: BlockCheck) -> LoadedPage:
        tab = await self._get_tab()
        await tab.goto(url, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS)
        snapshot = await self._snapshot(tab)
        if is_blocked(snapshot):
            snapshot = await self._wait_for_challenge(tab, url, is_blocked)
        return snapshot

    async def _wait_for_challenge(
        self, tab: BrowserTab, url: str, is_blocked: BlockCheck
    ) -> LoadedPage:
        if not self._headed:
            raise BlockedError(
                f"Bot challenge on {url}. Run again with --headed, solve it in the browser "
                "window once, and later runs can go back to headless."
            )
        log.warning("browser.challenge", url=url, action="solve it in the browser window")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._challenge_wait_seconds
        while loop.time() < deadline:
            await asyncio.sleep(_CHALLENGE_POLL_SECONDS)
            try:
                snapshot = await self._snapshot(tab)
            except PlaywrightError:
                continue  # the page is navigating after the challenge was solved
            if not is_blocked(snapshot):
                await tab.wait_for_load_state("domcontentloaded")
                if tab.url != url:
                    await tab.goto(url, wait_until="domcontentloaded")
                return await self._snapshot(tab)
        raise BlockedError(f"Bot challenge on {url} was not solved in time.")

    async def reveal_tel_links(self, button_names: Sequence[str]) -> list[str]:
        tab = await self._get_tab()
        pattern = re.compile("|".join(re.escape(name) for name in button_names))
        button = tab.get_by_role("button", name=pattern)
        if await button.count() == 0:
            return []
        try:
            await button.first.click()
            await tab.wait_for_selector("a[href^='tel:']", timeout=TEL_LINK_TIMEOUT_MS)
        except (PlaywrightTimeoutError, PlaywrightError):
            return []
        hrefs: list[str | None] = await tab.eval_on_selector_all(
            "a[href^='tel:']", "elements => elements.map(e => e.getAttribute('href'))"
        )
        return [href.removeprefix("tel:") for href in hrefs if href]


@asynccontextmanager
async def open_browser(settings: Settings, *, headed: bool) -> AsyncIterator[BrowserPageLoader]:
    profile = settings.resolved_browser_profile_dir
    profile.mkdir(parents=True, exist_ok=True)
    headless = settings.headless and not headed
    extra: dict[str, Any] = {"user_agent": settings.user_agent} if headless else {}
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            str(profile),
            headless=headless,
            locale="he-IL",
            timezone_id="Asia/Jerusalem",
            viewport={"width": 1366, "height": 900},
            args=["--disable-blink-features=AutomationControlled"],
            **extra,
        )
        try:
            yield BrowserPageLoader(
                context,
                headed=not headless,
                challenge_wait_seconds=settings.captcha_wait_seconds,
            )
        finally:
            await context.close()


_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)
_META = '<meta[^>]+(?:property|name)="{name}"[^>]+content="([^"]*)"'


def extract_next_data(html: str) -> dict[str, Any] | None:
    """The JSON a Next.js page embeds in `<script id="__NEXT_DATA__">`."""
    match = _NEXT_DATA.search(html)
    if not match:
        return None
    data: dict[str, Any] = json.loads(match[1])
    return data


def extract_meta(html: str, name: str) -> str | None:
    match = re.search(_META.format(name=re.escape(name)), html)
    if not match:
        return None
    return html_lib.unescape(match[1]).strip() or None
