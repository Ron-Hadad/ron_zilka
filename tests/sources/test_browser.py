import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError
from pydantic import ValidationError

from ron_zilka.config import Settings
from ron_zilka.sources import browser as browser_module
from ron_zilka.sources.browser import (
    BlockedError,
    BrowserPageLoader,
    BrowserSetupError,
    LoadedPage,
    _classify_launch_error,
    install_chromium,
    open_browser,
)

MISSING_EXEC_MESSAGE = (
    "BrowserType.launch_persistent_context: Executable doesn't exist at "
    "/home/ron/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome\n"
    "╔════════════════════════════════════════════════════════════╗\n"
    "║ Looks like Playwright was just installed or updated.       ║\n"
    "╚════════════════════════════════════════════════════════════╝"
)


class FakeContext:
    def __init__(self) -> None:
        self.closed = False
        self.pages: list[Any] = []

    async def close(self) -> None:
        self.closed = True


class FakeBrowserType:
    def __init__(
        self,
        outcomes: list[FakeContext | Exception],
        *,
        executable_path: str = "/cache/chromium-1255/chrome-linux64/chrome",
    ) -> None:
        self.outcomes = list(outcomes)
        self.executable_path = executable_path
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def launch_persistent_context(self, user_data_dir: str, **kwargs: Any) -> FakeContext:
        self.calls.append((user_data_dir, kwargs))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _patch_playwright(monkeypatch: pytest.MonkeyPatch, browser_type: FakeBrowserType) -> None:
    class FakePlaywright:
        chromium = browser_type

    @asynccontextmanager
    async def fake_async_playwright() -> AsyncIterator[FakePlaywright]:
        yield FakePlaywright()

    monkeypatch.setattr(browser_module, "async_playwright", fake_async_playwright)


def test_settings_rejects_both_executable_path_and_channel() -> None:
    with pytest.raises(ValidationError, match="not both"):
        Settings(browser_executable_path=Path("/usr/bin/chromium"), browser_channel="chrome")


def test_classify_missing_playwright_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    err = _classify_launch_error(
        PlaywrightError(MISSING_EXEC_MESSAGE),
        settings=Settings(),
        profile=Path("data/browser-profile"),
        headless=False,
    )
    assert isinstance(err, BrowserSetupError)
    message = str(err)
    assert "Executable doesn't exist" in message
    assert "ron-zilka browser install" in message
    assert "╔" not in message
    assert "PLAYWRIGHT_BROWSERS_PATH" not in message

    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", "/tmp/sandbox/playwright")
    err_with_env = _classify_launch_error(
        PlaywrightError(MISSING_EXEC_MESSAGE),
        settings=Settings(),
        profile=Path("data/browser-profile"),
        headless=False,
    )
    assert err_with_env is not None
    assert "PLAYWRIGHT_BROWSERS_PATH=/tmp/sandbox/playwright" in str(err_with_env)


def test_classify_missing_channel() -> None:
    err = _classify_launch_error(
        PlaywrightError("Chromium distribution 'chrome' is not found at /opt/google/chrome/chrome"),
        settings=Settings(browser_channel="chrome"),
        profile=Path("data/browser-profile"),
        headless=True,
    )
    assert isinstance(err, BrowserSetupError)
    assert "channel 'chrome'" in str(err)
    assert "RON_ZILKA_BROWSER_CHANNEL" in str(err)


@pytest.mark.parametrize(
    "raw_message",
    [
        "Host system is missing dependencies to run browsers.",
        "error while loading shared libraries: libnss3.so: cannot open shared object file",
        "process did exit: exitCode=127",
    ],
)
def test_classify_missing_system_dependencies(raw_message: str) -> None:
    err = _classify_launch_error(
        PlaywrightError(raw_message),
        settings=Settings(),
        profile=Path("data/browser-profile"),
        headless=True,
    )
    assert isinstance(err, BrowserSetupError)
    assert "install-deps chromium" in str(err)


def test_classify_profile_locked() -> None:
    err = _classify_launch_error(
        PlaywrightError("Failed to create a ProcessSingleton for your profile directory"),
        settings=Settings(),
        profile=Path("data/browser-profile"),
        headless=False,
    )
    assert isinstance(err, BrowserSetupError)
    assert "already in use" in str(err)


def test_classify_missing_display_error() -> None:
    err = _classify_launch_error(
        PlaywrightError("Missing X server or $DISPLAY"),
        settings=Settings(),
        profile=Path("data/browser-profile"),
        headless=False,
    )
    assert isinstance(err, BrowserSetupError)
    assert "WSLg" in str(err)


def test_classify_unknown_error_returns_none() -> None:
    err = _classify_launch_error(
        PlaywrightError("Some unexpected protocol error"),
        settings=Settings(),
        profile=Path("data/browser-profile"),
        headless=True,
    )
    assert err is None


@pytest.mark.anyio
async def test_open_browser_missing_custom_executable_fails_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_type = FakeBrowserType([FakeContext()])
    _patch_playwright(monkeypatch, fake_type)
    settings = Settings(
        data_dir=tmp_path, browser_executable_path=tmp_path / "does-not-exist-chrome"
    )
    with pytest.raises(BrowserSetupError, match="RON_ZILKA_BROWSER_EXECUTABLE_PATH"):
        async with open_browser(settings, headed=False):
            pass
    assert fake_type.calls == []


@pytest.mark.anyio
async def test_open_browser_headed_without_display_fails_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_type = FakeBrowserType([FakeContext()])
    _patch_playwright(monkeypatch, fake_type)
    monkeypatch.setattr(browser_module, "has_graphical_display", lambda: False)
    settings = Settings(data_dir=tmp_path)
    with pytest.raises(BrowserSetupError, match="DISPLAY"):
        async with open_browser(settings, headed=True):
            pass
    assert fake_type.calls == []


@pytest.mark.anyio
async def test_open_browser_missing_managed_browser_raises_setup_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_type = FakeBrowserType([PlaywrightError(MISSING_EXEC_MESSAGE)])
    _patch_playwright(monkeypatch, fake_type)
    monkeypatch.setattr(browser_module, "has_graphical_display", lambda: True)
    settings = Settings(data_dir=tmp_path, auto_install_browser=False)
    with pytest.raises(BrowserSetupError, match="ron-zilka browser install"):
        async with open_browser(settings, headed=True):
            pass
    assert len(fake_type.calls) == 1


@pytest.mark.anyio
async def test_open_browser_auto_installs_once_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = FakeContext()
    fake_type = FakeBrowserType([PlaywrightError(MISSING_EXEC_MESSAGE), context])
    _patch_playwright(monkeypatch, fake_type)
    monkeypatch.setattr(browser_module, "has_graphical_display", lambda: True)

    installed: list[bool] = []
    monkeypatch.setattr(
        browser_module,
        "install_chromium",
        lambda *, with_deps=False: installed.append(with_deps),
    )

    settings = Settings(data_dir=tmp_path, auto_install_browser=True)
    async with open_browser(settings, headed=True) as loader:
        assert loader.executable_path == Path("/cache/chromium-1255/chrome-linux64/chrome")
    assert installed == [False]
    assert len(fake_type.calls) == 2
    assert context.closed


@pytest.mark.anyio
async def test_open_browser_auto_install_does_not_retry_infinitely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_type = FakeBrowserType(
        [PlaywrightError(MISSING_EXEC_MESSAGE), PlaywrightError(MISSING_EXEC_MESSAGE)]
    )
    _patch_playwright(monkeypatch, fake_type)
    monkeypatch.setattr(browser_module, "has_graphical_display", lambda: True)

    install_calls = 0

    def fake_install(*, with_deps: bool = False) -> None:
        nonlocal install_calls
        install_calls += 1

    monkeypatch.setattr(browser_module, "install_chromium", fake_install)

    settings = Settings(data_dir=tmp_path, auto_install_browser=True)
    with pytest.raises(BrowserSetupError, match="Playwright Chromium is not installed"):
        async with open_browser(settings, headed=False):
            pass
    assert install_calls == 1
    assert len(fake_type.calls) == 2


@pytest.mark.anyio
async def test_open_browser_auto_install_skipped_for_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_type = FakeBrowserType([PlaywrightError("Chromium distribution 'chrome' is not found")])
    _patch_playwright(monkeypatch, fake_type)
    install_called = False

    def fake_install(*, with_deps: bool = False) -> None:
        nonlocal install_called
        install_called = True

    monkeypatch.setattr(browser_module, "install_chromium", fake_install)
    settings = Settings(data_dir=tmp_path, browser_channel="chrome", auto_install_browser=True)
    with pytest.raises(BrowserSetupError, match="channel 'chrome'"):
        async with open_browser(settings, headed=False):
            pass
    assert not install_called


@pytest.mark.anyio
async def test_open_browser_passes_launch_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_chrome = tmp_path / "chrome"
    fake_chrome.write_text("#!/bin/sh\n", encoding="utf-8")

    context = FakeContext()
    fake_type = FakeBrowserType([context])
    _patch_playwright(monkeypatch, fake_type)

    settings = Settings(data_dir=tmp_path, browser_executable_path=fake_chrome)
    async with open_browser(settings, headed=False) as loader:
        assert loader.executable_path == fake_chrome
    [(_, kwargs)] = fake_type.calls
    assert kwargs["headless"] is True
    assert kwargs["executable_path"] == str(fake_chrome)
    assert kwargs["user_agent"] == settings.user_agent
    assert "channel" not in kwargs

    fake_type_headed = FakeBrowserType([FakeContext()])
    _patch_playwright(monkeypatch, fake_type_headed)
    monkeypatch.setattr(browser_module, "has_graphical_display", lambda: True)
    channel_settings = Settings(data_dir=tmp_path, browser_channel="chrome")
    async with open_browser(channel_settings, headed=True) as loader:
        assert loader.executable_path is None
    [(_, headed_kwargs)] = fake_type_headed.calls
    assert headed_kwargs["headless"] is False
    assert headed_kwargs["channel"] == "chrome"
    assert "user_agent" not in headed_kwargs


def test_install_chromium_runs_active_python_module(monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []

    def fake_run(command: list[str], *, check: bool = False) -> subprocess.CompletedProcess[bytes]:
        commands.append(command)
        return subprocess.CompletedProcess(command, returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    install_chromium()
    install_chromium(with_deps=True)
    assert commands == [
        [sys.executable, "-m", "playwright", "install", "chromium"],
        [sys.executable, "-m", "playwright", "install", "--with-deps", "chromium"],
    ]

    def failing_run(
        command: list[str], *, check: bool = False
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(command, returncode=2)

    monkeypatch.setattr(subprocess, "run", failing_run)
    with pytest.raises(BrowserSetupError, match="install-deps chromium"):
        install_chromium(with_deps=True)


class FakeTab:
    def __init__(self, states: list[tuple[str, str, str, bool]]) -> None:
        self._states = list(states)
        self._index = 0
        self.goto_urls: list[str] = []

    @property
    def _current(self) -> tuple[str, str, str, bool]:
        return self._states[min(self._index, len(self._states) - 1)]

    @property
    def url(self) -> str:
        return self._current[0]

    def is_closed(self) -> bool:
        return self._current[3]

    async def goto(self, url: str, **_kwargs: Any) -> None:
        self.goto_urls.append(url)

    async def title(self) -> str:
        return self._current[1]

    async def content(self) -> str:
        html = self._current[2]
        if self._index < len(self._states) - 1:
            self._index += 1
        return html

    async def wait_for_load_state(self, _state: str) -> None:
        pass


@pytest.mark.anyio
async def test_wait_for_challenge_fails_immediately_when_tab_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(browser_module, "_CHALLENGE_POLL_SECONDS", 0.0)
    tab = FakeTab(
        [
            ("https://www.yad2.co.il/realestate/forsale?city=5000&page=1", "Captcha", "", False),
            ("https://www.yad2.co.il/realestate/forsale?city=5000&page=1", "Captcha", "", True),
        ]
    )
    context = FakeContext()
    context.pages = [tab]
    loader = BrowserPageLoader(context, headed=True, challenge_wait_seconds=60.0)  # type: ignore[arg-type]

    with pytest.raises(BlockedError, match="Browser window was closed"):
        await loader.load(
            "https://www.yad2.co.il/realestate/forsale?city=5000&page=1",
            is_blocked=lambda page: "captcha" in page.title.lower(),
        )


@pytest.mark.anyio
async def test_wait_for_challenge_succeeds_after_challenge_clears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(browser_module, "_CHALLENGE_POLL_SECONDS", 0.0)
    url = "https://www.yad2.co.il/realestate/forsale?city=5000&page=1"
    tab = FakeTab(
        [
            (url, "Radware Captcha", "<html>blocked</html>", False),
            (url, "יד2", "<html>ok</html>", False),
            (url, "יד2", "<html>ok</html>", False),
        ]
    )
    context = FakeContext()
    context.pages = [tab]
    loader = BrowserPageLoader(context, headed=True, challenge_wait_seconds=10.0)  # type: ignore[arg-type]

    loaded = await loader.load(url, is_blocked=lambda page: "captcha" in page.title.lower())
    assert loaded == LoadedPage(url=url, title="יד2", html="<html>ok</html>")


@pytest.mark.anyio
async def test_wait_for_challenge_headless_raises_blocked_error() -> None:
    url = "https://www.yad2.co.il/realestate/forsale?city=5000&page=1"
    tab = FakeTab([(url, "Radware Captcha", "<html>blocked</html>", False)])
    context = FakeContext()
    context.pages = [tab]
    loader = BrowserPageLoader(context, headed=False, challenge_wait_seconds=10.0)  # type: ignore[arg-type]

    with pytest.raises(BlockedError, match="--headed"):
        await loader.load(url, is_blocked=lambda page: "captcha" in page.title.lower())
