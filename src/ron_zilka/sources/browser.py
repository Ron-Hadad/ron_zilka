"""Playwright browser session shared by browser-based sources (Yad2, Madlan).

A persistent profile keeps cookies between runs, so a bot challenge solved once in headed
mode (`--headed`) usually stays solved for later headless runs.
"""

import asyncio
import html as html_lib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from playwright.async_api import BrowserContext, BrowserType, async_playwright
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page as BrowserTab
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ron_zilka.config import Settings
from ron_zilka.log import get_logger

BROWSER_NAME = "chromium"
NAVIGATION_TIMEOUT_MS = 60_000
TEL_LINK_TIMEOUT_MS = 5_000
_CHALLENGE_POLL_SECONDS = 2.0

log = get_logger(__name__)


@dataclass(frozen=True)
class LoadedPage:
    url: str
    title: str
    html: str


@dataclass(frozen=True)
class BrowserCheckResult:
    executable_path: Path | None
    channel: str | None
    browsers_path_env: str | None
    headed: bool
    has_display: bool
    headed_executable_exists: bool | None


BlockCheck = Callable[[LoadedPage], bool]


class BrowserSetupError(RuntimeError):
    """Playwright Chromium is missing, misconfigured, or cannot start in this environment."""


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
        self,
        context: BrowserContext,
        *,
        headed: bool,
        challenge_wait_seconds: float,
        executable_path: Path | None = None,
    ) -> None:
        self._context = context
        self._headed = headed
        self._challenge_wait_seconds = challenge_wait_seconds
        self.executable_path = executable_path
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
            if tab.is_closed():
                raise BlockedError(
                    f"Browser window was closed before the bot challenge on {url} was solved."
                )
            try:
                snapshot = await self._snapshot(tab)
            except PlaywrightError:
                if tab.is_closed():
                    raise BlockedError(
                        f"Browser window was closed before the bot challenge on {url} was solved."
                    ) from None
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


def has_graphical_display() -> bool:
    """Return True when a graphical display is available for headed browser runs."""
    if not sys.platform.startswith("linux"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _playwright_command(*args: str) -> list[str]:
    return [sys.executable, "-m", "playwright", *args]


def install_chromium(*, with_deps: bool = False) -> None:
    """Download Playwright's Chromium binaries using the active Python environment."""
    args = ["install", BROWSER_NAME]
    if with_deps:
        args.insert(1, "--with-deps")
    command = _playwright_command(*args)
    log.info("browser.install", command=shlex.join(command))
    result = subprocess.run(command, check=False)
    if result.returncode != 0:
        deps_hint = ""
        if with_deps:
            deps_cmd = shlex.join(_playwright_command("install-deps", BROWSER_NAME))
            deps_hint = f" If installing OS libraries failed, run: sudo {deps_cmd}"
        raise BrowserSetupError(
            f"Playwright Chromium installation failed (exit code {result.returncode}).{deps_hint}"
        )


def _first_error_line(error: BaseException) -> str:
    first = next((line.strip() for line in str(error).splitlines() if line.strip()), str(error))
    return first.removeprefix("BrowserType.launch_persistent_context:").strip()


def _is_missing_executable_error(message: str) -> bool:
    return "Executable doesn't exist" in message or "Chromium distribution" in message


def _is_missing_deps_error(message: str) -> bool:
    lower = message.lower()
    return (
        "host system is missing dependencies" in lower
        or "error while loading shared libraries" in lower
        or "exitcode=127" in lower
        or "exited with code 127" in lower
    )


def _is_profile_locked_error(message: str) -> bool:
    lower = message.lower()
    return "processsingleton" in lower or "profile appears to be in use" in lower


def _classify_launch_error(
    error: PlaywrightError, *, settings: Settings, profile: Path, headless: bool
) -> BrowserSetupError | None:
    message = str(error)
    summary = _first_error_line(error)

    if _is_missing_executable_error(message):
        if settings.browser_channel is not None:
            channel = settings.browser_channel
            install_cmd = shlex.join(_playwright_command("install", channel))
            return BrowserSetupError(
                f"Browser channel '{channel}' is not available ({summary}). "
                f"Install it with `{install_cmd}` or unset RON_ZILKA_BROWSER_CHANNEL."
            )
        browsers_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
        env_note = f" (PLAYWRIGHT_BROWSERS_PATH={browsers_path})" if browsers_path else ""
        install_cmd = shlex.join(_playwright_command("install", BROWSER_NAME))
        return BrowserSetupError(
            f"Playwright Chromium is not installed ({summary}){env_note}. "
            f"Run `ron-zilka browser install` (or `{install_cmd}`)."
        )

    if _is_missing_deps_error(message):
        deps_cmd = shlex.join(_playwright_command("install-deps", BROWSER_NAME))
        return BrowserSetupError(
            "Chromium failed to start because required system libraries are missing. "
            f"Install them once with: sudo {deps_cmd}"
        )

    if _is_profile_locked_error(message):
        return BrowserSetupError(
            f"Browser profile '{profile}' is already in use by another Chromium process. "
            "Close the other browser window or set RON_ZILKA_BROWSER_PROFILE_DIR."
        )

    lower = message.lower()
    if not headless and ("missing x server or $display" in lower or "cannot open display" in lower):
        return BrowserSetupError(
            "Headed browser could not connect to a graphical display. "
            "On WSL, ensure WSLg (Windows 11) or an X server is running, or run without --headed."
        )

    return None


def _preflight_browser(settings: Settings, *, headless: bool) -> None:
    if (
        settings.browser_executable_path is not None
        and not settings.browser_executable_path.is_file()
    ):
        raise BrowserSetupError(
            f"Configured browser executable does not exist: {settings.browser_executable_path}. "
            "Check RON_ZILKA_BROWSER_EXECUTABLE_PATH."
        )
    if not headless and not has_graphical_display():
        raise BrowserSetupError(
            "Headed browser requested, but neither DISPLAY nor WAYLAND_DISPLAY is set. "
            "On WSL, enable WSLg (Windows 11) or start an X server, or run without --headed."
        )


def _build_launch_kwargs(settings: Settings, *, headless: bool) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "headless": headless,
        "locale": "he-IL",
        "timezone_id": "Asia/Jerusalem",
        "viewport": {"width": 1366, "height": 900},
        "args": ["--disable-blink-features=AutomationControlled"],
    }
    if headless:
        kwargs["user_agent"] = settings.user_agent
    if settings.browser_executable_path is not None:
        kwargs["executable_path"] = str(settings.browser_executable_path)
    if settings.browser_channel is not None:
        kwargs["channel"] = settings.browser_channel
    return kwargs


async def _launch_context(
    browser_type: BrowserType,
    *,
    profile: Path,
    settings: Settings,
    headless: bool,
    launch_kwargs: dict[str, Any],
) -> BrowserContext:
    can_auto_install = (
        settings.auto_install_browser
        and settings.browser_executable_path is None
        and settings.browser_channel is None
    )
    try:
        return await browser_type.launch_persistent_context(str(profile), **launch_kwargs)
    except PlaywrightError as error:
        if can_auto_install and _is_missing_executable_error(str(error)):
            log.warning("browser.missing", action="installing Playwright Chromium")
            await asyncio.to_thread(install_chromium)
            try:
                return await browser_type.launch_persistent_context(str(profile), **launch_kwargs)
            except PlaywrightError as retry_error:
                setup_error = _classify_launch_error(
                    retry_error, settings=settings, profile=profile, headless=headless
                )
                if setup_error is not None:
                    raise setup_error from retry_error
                raise
        setup_error = _classify_launch_error(
            error, settings=settings, profile=profile, headless=headless
        )
        if setup_error is not None:
            raise setup_error from error
        raise


@asynccontextmanager
async def open_browser(settings: Settings, *, headed: bool) -> AsyncIterator[BrowserPageLoader]:
    profile = settings.resolved_browser_profile_dir
    headless = settings.headless and not headed
    _preflight_browser(settings, headless=headless)
    profile.mkdir(parents=True, exist_ok=True)
    launch_kwargs = _build_launch_kwargs(settings, headless=headless)

    async with async_playwright() as playwright:
        context = await _launch_context(
            playwright.chromium,
            profile=profile,
            settings=settings,
            headless=headless,
            launch_kwargs=launch_kwargs,
        )
        executable_path = (
            settings.browser_executable_path
            if settings.browser_executable_path is not None
            else (
                Path(playwright.chromium.executable_path)
                if settings.browser_channel is None
                else None
            )
        )
        try:
            yield BrowserPageLoader(
                context,
                headed=not headless,
                challenge_wait_seconds=settings.captcha_wait_seconds,
                executable_path=executable_path,
            )
        finally:
            await context.close()


async def verify_browser(settings: Settings, *, headed: bool = False) -> BrowserCheckResult:
    """Verify that Chromium can launch and shut down cleanly."""
    headless = settings.headless and not headed
    with tempfile.TemporaryDirectory(prefix="ron-zilka-browser-check-") as tmp_dir:
        check_settings = settings.model_copy(
            update={"browser_profile_dir": Path(tmp_dir), "auto_install_browser": False}
        )
        async with open_browser(check_settings, headed=headed) as loader:
            executable_path = loader.executable_path
        headed_exists = (
            executable_path.is_file()
            if executable_path is not None and settings.browser_channel is None
            else None
        )
        return BrowserCheckResult(
            executable_path=executable_path,
            channel=settings.browser_channel,
            browsers_path_env=os.environ.get("PLAYWRIGHT_BROWSERS_PATH"),
            headed=not headless,
            has_display=has_graphical_display(),
            headed_executable_exists=headed_exists,
        )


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
