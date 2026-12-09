"""Enrichment of listings from external public data (e.g. municipal GIS)."""

from dataclasses import dataclass
from typing import Protocol

from ron_zilka.models import GushHelkaSource


@dataclass(frozen=True)
class ParcelMatch:
    gush: int
    helka: int
    source: GushHelkaSource
    lat: float | None = None
    lon: float | None = None


class ParcelLookup(Protocol):
    async def lookup(
        self,
        *,
        street: str | None,
        house_number: str | None,
        lat: float | None,
        lon: float | None,
    ) -> ParcelMatch | None: ...
