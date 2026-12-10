"""Helpers for loading recorded source responses from `tests/fixtures`."""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ron_zilka.enrich.tlv_parcel_context import build_context, esri_polygon
from ron_zilka.rights.models import ParcelContext, ParsedSheet, SheetIndex, SheetOption
from ron_zilka.rights.tlv_sheet import SheetError, sheet_url
from ron_zilka.sources.browser import BlockCheck, BlockedError, LoadedPage

FIXTURES = Path(__file__).parent / "fixtures"
RIGHTS_FIXTURES = FIXTURES / "tlv_rights"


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


def golden_sheet(name: str) -> ParsedSheet:
    """The recorded parse of `tests/fixtures/tlv_rights/<name>.pdf`."""
    path = RIGHTS_FIXTURES / f"{name}.golden.json"
    return ParsedSheet.model_validate_json(path.read_text(encoding="utf-8"))


def fake_pdf(name: str) -> bytes:
    """Stand-in PDF bytes that `golden_parse` maps back to a recorded parse."""
    return f"%PDF {name}".encode()


def golden_parse(pdf: bytes) -> ParsedSheet:
    """A `parse_sheet` replacement for tests of everything around the parser."""
    return golden_sheet(pdf.decode().removeprefix("%PDF "))


def recorded_context(gush: int, helka: int) -> ParcelContext:
    """Parcel context built from recorded GIS responses."""
    data = json.loads((RIGHTS_FIXTURES / f"context_{gush}_{helka}.json").read_text("utf-8"))
    prefix = f"tlv:ctx:{gush}:{helka}"
    parcel_feature = data[f"{prefix}:parcel"]["features"][0]
    parcel = esri_polygon(parcel_feature["geometry"])
    assert parcel is not None
    return build_context(
        parcel,
        registered_area=parcel_feature["attributes"].get("ms_shetach_rashum"),
        streets=data[f"{prefix}:streets"]["features"],
        buildings=data[f"{prefix}:buildings"]["features"],
        permits=data[f"{prefix}:permits"]["features"],
        preservation=data[f"{prefix}:preservation"]["features"],
        white_city=data[f"{prefix}:white_city"]["features"],
        tama38=data[f"{prefix}:tama38"]["features"],
    )


class FakeRightsSheets:
    """A `RightsProvider` serving recorded sheets: {(gush, helka): {option label: fixture}}."""

    def __init__(
        self,
        sheets: dict[tuple[int, int], dict[str, str]],
        *,
        failing: frozenset[tuple[int, int]] = frozenset(),
    ) -> None:
        self.sheets = sheets
        self.failing = failing
        self.requested: list[tuple[int, int]] = []

    async def options(self, gush: int, helka: int) -> SheetIndex | None:
        self.requested.append((gush, helka))
        if (gush, helka) in self.failing:
            raise SheetError(f"options page for {gush}/{helka}: HTTP 500")
        labels = self.sheets.get((gush, helka))
        if labels is None:
            return None
        options = [SheetOption(code=str(code), label=label) for code, label in enumerate(labels, 1)]
        return SheetIndex(gush=gush, helka=helka, gush_status="מוסדר", options=options)

    async def report(self, index: SheetIndex, option: SheetOption) -> bytes:
        return fake_pdf(self.sheets[(index.gush, index.helka)][option.label])

    def sheet_url(self, gush: int, helka: int) -> str:
        return sheet_url(gush, helka)


class FakeParcelContext:
    async def fetch(self, gush: int, helka: int, *, fresh: bool = False) -> ParcelContext | None:
        try:
            return recorded_context(gush, helka)
        except FileNotFoundError:
            return None
