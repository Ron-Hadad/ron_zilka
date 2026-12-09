"""Helpers for loading recorded source responses from `tests/fixtures`."""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ron_zilka.sources.browser import BlockCheck, BlockedError, LoadedPage

FIXTURES = Path(__file__).parent / "fixtures"


def load_json(relative_path: str) -> Any:
    return json.loads((FIXTURES / relative_path).read_text(encoding="utf-8"))


def load_text(relative_path: str) -> str:
    return (FIXTURES / relative_path).read_text(encoding="utf-8")


class FakeLoader:
    """A `PageLoader` serving fixture HTML by URL; unknown URLs get an empty page."""

    def __init__(
        self,
        pages: dict[str, str],
        *,
        titles: dict[str, str] | None = None,
        tel_links: list[str] | None = None,
    ) -> None:
        self.pages = pages
        self.titles = titles or {}
        self.tel_links = tel_links or []
        self.loaded: list[str] = []
        self.reveals = 0

    async def load(self, url: str, *, is_blocked: BlockCheck) -> LoadedPage:
        self.loaded.append(url)
        page = LoadedPage(url=url, title=self.titles.get(url, ""), html=self.pages.get(url, ""))
        if is_blocked(page):
            raise BlockedError(url)
        return page

    async def reveal_tel_links(self, button_names: Sequence[str]) -> list[str]:
        self.reveals += 1
        return list(self.tel_links)
