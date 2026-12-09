"""SQLAlchemy 2.0 table definitions."""

from datetime import UTC, datetime
from typing import Any, ClassVar

from sqlalchemy import (
    JSON,
    DateTime,
    Dialect,
    ForeignKey,
    Index,
    MetaData,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from ron_zilka.models import utcnow


class UTCDateTime(TypeDecorator[datetime]):
    """Stores aware datetimes as naive UTC; SQLite has no time zone support."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetimes are not allowed; use an aware UTC datetime")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return value.replace(tzinfo=UTC) if value is not None else None


NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        datetime: UTCDateTime,
        dict[str, Any]: JSON,
        list[str]: JSON,
    }


class ListingRow(Base):
    __tablename__ = "listings"
    __table_args__ = (
        UniqueConstraint("source", "source_listing_id"),
        Index("ix_listings_gush_helka", "gush", "helka"),
        Index("ix_listings_source_city_active", "source", "city", "is_active"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    source_listing_id: Mapped[str] = mapped_column(String(128))
    url: Mapped[str] = mapped_column(Text)

    title: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)

    price_ils: Mapped[int | None]

    city: Mapped[str | None] = mapped_column(String(128))
    street: Mapped[str | None] = mapped_column(String(256))
    house_number: Mapped[str | None] = mapped_column(String(32))
    neighborhood: Mapped[str | None] = mapped_column(String(256))
    raw_address: Mapped[str | None] = mapped_column(Text)
    lat: Mapped[float | None]
    lon: Mapped[float | None]

    phones: Mapped[list[str]] = mapped_column(default=list)
    contact_name: Mapped[str | None] = mapped_column(String(256))
    is_agent: Mapped[bool | None]

    gush: Mapped[int | None]
    helka: Mapped[int | None]
    sub_helka: Mapped[int | None]
    gush_helka_source: Mapped[str | None] = mapped_column(String(16))

    size_sqm: Mapped[float | None]
    plot_sqm: Mapped[float | None]
    rooms: Mapped[float | None]

    property_type: Mapped[str] = mapped_column(String(32))
    property_type_label: Mapped[str | None] = mapped_column(String(256))

    floor: Mapped[int | None]
    total_floors: Mapped[int | None]

    mentions_building_rights: Mapped[bool] = mapped_column(default=False, index=True)
    building_rights_terms: Mapped[list[str]] = mapped_column(default=list)
    building_rights_snippet: Mapped[str | None] = mapped_column(Text)

    raw_payload: Mapped[dict[str, Any]] = mapped_column(default=dict)

    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    is_active: Mapped[bool] = mapped_column(default=True)

    price_history: Mapped[list["PriceHistoryRow"]] = relationship(
        back_populates="listing",
        cascade="all, delete-orphan",
        order_by="PriceHistoryRow.observed_at",
    )


class PriceHistoryRow(Base):
    __tablename__ = "price_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"), index=True
    )
    price_ils: Mapped[int]
    observed_at: Mapped[datetime] = mapped_column(default=utcnow)

    listing: Mapped[ListingRow] = relationship(back_populates="price_history")


class CrawlRunRow(Base):
    """One collection run per source and city; lets interrupted runs resume."""

    __tablename__ = "crawl_runs"
    __table_args__ = (Index("ix_crawl_runs_source_city", "source", "city"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    city: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]
    last_page: Mapped[int] = mapped_column(default=0)
    listings_seen: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(Text)


class HttpCacheRow(Base):
    """Conditional-request cache (ETag) for sources that support it."""

    __tablename__ = "http_cache"

    url: Mapped[str] = mapped_column(String(1024), primary_key=True)
    etag: Mapped[str | None] = mapped_column(String(256))
    body: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(default=utcnow)


class GisCacheRow(Base):
    """Cached GIS lookups keyed by a normalized query string."""

    __tablename__ = "gis_cache"

    key: Mapped[str] = mapped_column(String(512), primary_key=True)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    fetched_at: Mapped[datetime] = mapped_column(default=utcnow)
