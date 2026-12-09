from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from ron_zilka import cli
from ron_zilka.config import Settings
from ron_zilka.db.repository import RunStatus
from ron_zilka.models import Source
from ron_zilka.pipeline import CollectStats
from ron_zilka.sources.browser import BrowserCheckResult, BrowserSetupError

runner = CliRunner()


def test_browser_install_command_success_and_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[bool] = []
    monkeypatch.setattr(
        cli, "install_chromium", lambda *, with_deps=False: received.append(with_deps)
    )

    ok = runner.invoke(cli.app, ["browser", "install", "--with-deps"])
    assert ok.exit_code == 0
    assert received == [True]
    assert "Playwright Chromium is installed." in ok.output

    def fail(*, with_deps: bool = False) -> None:
        raise BrowserSetupError("download failed")

    monkeypatch.setattr(cli, "install_chromium", fail)
    err = runner.invoke(cli.app, ["browser", "install"])
    assert err.exit_code == 1
    assert "download failed" in err.output


def test_browser_check_command_success_and_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(data_dir=tmp_path))

    async def ok_check(_settings: Settings, *, headed: bool = False) -> BrowserCheckResult:
        return BrowserCheckResult(
            executable_path=Path(
                "/home/ron/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome"
            ),
            channel=None,
            browsers_path_env="/custom/pw",
            headed=headed,
            has_display=True,
            headed_executable_exists=False,
        )

    monkeypatch.setattr(cli, "verify_browser", ok_check)
    result = runner.invoke(cli.app, ["browser", "check"])
    assert result.exit_code == 0
    assert "Browser check passed (headless)" in result.output
    assert "PLAYWRIGHT_BROWSERS_PATH=/custom/pw" in result.output
    assert "headed Chromium binary is missing" in result.output

    async def fail_check(_settings: Settings, *, headed: bool = False) -> BrowserCheckResult:
        raise BrowserSetupError("Playwright Chromium is not installed.")

    monkeypatch.setattr(cli, "verify_browser", fail_check)
    failed = runner.invoke(cli.app, ["browser", "check", "--headed"])
    assert failed.exit_code == 1
    assert "Browser check failed: Playwright Chromium is not installed." in failed.output


def test_collect_all_skips_second_browser_source_after_browser_setup_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(data_dir=tmp_path))
    opened: list[Source] = []

    @asynccontextmanager
    async def fake_open_source(source: Source, **_kwargs: Any) -> AsyncIterator[object]:
        opened.append(source)
        if source is not Source.BIDSPIRIT:
            raise BrowserSetupError(
                "Playwright Chromium is not installed. Run `ron-zilka browser install`."
            )
        yield object()

    async def fake_collect_listings(*_args: Any, **_kwargs: Any) -> CollectStats:
        return CollectStats(status=RunStatus.COMPLETED, created=2)

    monkeypatch.setattr(cli, "open_source", fake_open_source)
    monkeypatch.setattr(cli, "collect_listings", fake_collect_listings)

    result = runner.invoke(cli.app, ["collect", "--no-enrich"])
    assert result.exit_code == 1
    assert opened == [Source.BIDSPIRIT, Source.YAD2]
    assert "Browser setup error: Playwright Chromium is not installed." in result.output
    assert "Failed sources: yad2, madlan" in result.output
