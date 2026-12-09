"""Domain models shared by sources, the pipeline, storage and export."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Source(StrEnum):
    BIDSPIRIT = "bidspirit"
    YAD2 = "yad2"
    MADLAN = "madlan"


class PropertyType(StrEnum):
    APARTMENT = "apartment"
    PENTHOUSE = "penthouse"
    MINI_PENTHOUSE = "mini_penthouse"
    GARDEN_APARTMENT = "garden_apartment"
    PRIVATE_HOUSE = "private_house"
    DUAL_FAMILY = "dual_family"
    COTTAGE = "cottage"
    DUPLEX = "duplex"
    OTHER = "other"


class GushHelkaSource(StrEnum):
    LISTING = "listing"
    TLV_GIS = "tlv_gis"
    GOVMAP = "govmap"


def utcnow() -> datetime:
    return datetime.now(UTC)


class RawListing(BaseModel):
    """A listing exactly as a source returned it, before any normalization."""

    model_config = ConfigDict(frozen=True)

    source: Source
    source_listing_id: str
    url: str
    payload: dict[str, Any]
    fetched_at: datetime = Field(default_factory=utcnow)


class Listing(BaseModel):
    """A normalized for-sale listing."""

    source: Source
    source_listing_id: str
    url: str

    title: str | None = None
    description: str | None = None

    price_ils: int | None = None

    city: str | None = None
    street: str | None = None
    house_number: str | None = None
    neighborhood: str | None = None
    raw_address: str | None = None
    lat: float | None = None
    lon: float | None = None

    phones: list[str] = Field(default_factory=list)
    contact_name: str | None = None
    is_agent: bool | None = None

    gush: int | None = None
    helka: int | None = None
    sub_helka: int | None = None
    gush_helka_source: GushHelkaSource | None = None

    size_sqm: float | None = None
    plot_sqm: float | None = None
    rooms: float | None = None

    property_type: PropertyType = PropertyType.OTHER
    property_type_label: str | None = None

    floor: int | None = None
    total_floors: int | None = None

    mentions_building_rights: bool = False
    building_rights_terms: list[str] = Field(default_factory=list)
    building_rights_snippet: str | None = None

    raw_payload: dict[str, Any] = Field(default_factory=dict)

    @property
    def text_blob(self) -> str:
        """All free text of the listing, used for keyword and pattern detection."""
        return "\n".join(part for part in (self.title, self.description) if part)
