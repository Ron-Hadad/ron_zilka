"""Approved building rights per parcel, read from official municipal rights sheets."""

from typing import Protocol

from ron_zilka.rights.models import ParcelContext, SheetIndex, SheetOption


class RightsProvider(Protocol):
    """A source of official rights sheets: an options page plus one PDF per option."""

    async def options(self, gush: int, helka: int) -> SheetIndex | None: ...

    async def report(self, index: SheetIndex, option: SheetOption) -> bytes: ...

    def sheet_url(self, gush: int, helka: int) -> str: ...


class ParcelContextProvider(Protocol):
    """Parcel geometry and existing-building facts, e.g. from a municipal GIS."""

    async def fetch(
        self, gush: int, helka: int, *, fresh: bool = False
    ) -> ParcelContext | None: ...
