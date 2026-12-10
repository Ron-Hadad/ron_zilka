"""SQLAlchemy 2.0 table definitions."""

from datetime import UTC, date, datetime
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
        dict[str, str]: JSON,
        list[str]: JSON,
        list[dict[str, Any]]: JSON,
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


class ParcelRow(Base):
    """A cadastral parcel with its official rights sheet details and municipal GIS context."""

    __tablename__ = "parcels"
    __table_args__ = (UniqueConstraint("city", "gush", "helka"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    city: Mapped[str] = mapped_column(String(128))
    gush: Mapped[int]
    helka: Mapped[int]
    migrash: Mapped[int | None]
    gush_status: Mapped[str | None] = mapped_column(String(32))

    street: Mapped[str | None] = mapped_column(String(256))
    street_code: Mapped[int | None]
    house_number: Mapped[str | None] = mapped_column(String(32))
    road_width_m: Mapped[float | None]
    front_line_m: Mapped[float | None]
    lot_area_sqm: Mapped[float | None]
    rights_area_sqm: Mapped[float | None]
    land_uses: Mapped[list[str]] = mapped_column(default=list)
    lot_notes: Mapped[list[str]] = mapped_column(default=list)
    alerts: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    policies: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    rights_fetched_at: Mapped[datetime | None]
    rights_error: Mapped[str | None] = mapped_column(Text)

    polygon_wkt: Mapped[str | None] = mapped_column(Text)
    streets_wkt: Mapped[str | None] = mapped_column(Text)
    registered_area_sqm: Mapped[float | None]
    existing_buildings: Mapped[int | None]
    existing_max_floors: Mapped[int | None]
    existing_year_built: Mapped[int | None]
    existing_footprint_sqm: Mapped[float | None]
    existing_built_sqm: Mapped[float | None]
    permits_count: Mapped[int | None]
    last_permit_on: Mapped[date | None]
    last_permit_number: Mapped[str | None] = mapped_column(String(64))
    last_permit_units: Mapped[int | None]
    has_tama38_permit: Mapped[bool | None]
    preservation: Mapped[bool | None]
    preservation_name: Mapped[str | None] = mapped_column(String(256))
    white_city_zone: Mapped[str | None] = mapped_column(String(128))
    tama38_zone: Mapped[str | None] = mapped_column(String(256))
    building_file: Mapped[str | None] = mapped_column(String(16))
    new_building_status: Mapped[str | None] = mapped_column(String(16))
    new_building_on: Mapped[date | None]
    new_building_permit: Mapped[str | None] = mapped_column(String(64))
    new_building_units: Mapped[int | None]
    new_building_floors: Mapped[int | None]
    demolished_floors: Mapped[int | None]
    demolished_sqm: Mapped[float | None]
    context_fetched_at: Mapped[datetime | None]

    reports: Mapped[list["RightsReportRow"]] = relationship(
        back_populates="parcel",
        cascade="all, delete-orphan",
        order_by="RightsReportRow.option_code",
    )
    plans: Mapped[list["ParcelPlanRow"]] = relationship(
        back_populates="parcel",
        cascade="all, delete-orphan",
        order_by="ParcelPlanRow.id",
    )
    utilized_entry: Mapped["UtilizedEntryRow | None"] = relationship(
        back_populates="parcel", cascade="all, delete-orphan"
    )


class RightsReportRow(Base):
    """One rights sheet PDF (one report option) of a parcel, with its parsed summary."""

    __tablename__ = "rights_reports"
    __table_args__ = (UniqueConstraint("parcel_id", "option_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    parcel_id: Mapped[int] = mapped_column(ForeignKey("parcels.id", ondelete="CASCADE"))
    option_code: Mapped[str] = mapped_column(String(16))
    option_label: Mapped[str] = mapped_column(String(256))
    produced_on: Mapped[date | None]
    pdf_path: Mapped[str] = mapped_column(String(512))
    pdf_sha256: Mapped[str] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(default=utcnow)
    parser_version: Mapped[int | None]
    parsed_at: Mapped[datetime | None]
    parse_error: Mapped[str | None] = mapped_column(Text)

    rights_model: Mapped[str | None] = mapped_column(String(16))
    rights_plan: Mapped[str | None] = mapped_column(String(64))
    max_floors: Mapped[int | None]
    max_units: Mapped[int | None]
    total_area_pct: Mapped[float | None]
    total_area_sqm: Mapped[float | None]
    area_is_estimate: Mapped[bool] = mapped_column(default=False)
    estimate_method: Mapped[str | None] = mapped_column(String(32))
    estimate_confidence: Mapped[str | None] = mapped_column(String(16))
    density_factor_sqm: Mapped[float | None]
    side_line_m: Mapped[float | None]
    rear_line_m: Mapped[float | None]
    assumptions: Mapped[list[str]] = mapped_column(default=list)
    flags: Mapped[list[str]] = mapped_column(default=list)
    governing_plans: Mapped[list[str]] = mapped_column(default=list)
    sections: Mapped[dict[str, str]] = mapped_column(default=dict)

    parcel: Mapped[ParcelRow] = relationship(back_populates="reports")
    items: Mapped[list["RightsItemRow"]] = relationship(
        back_populates="report",
        cascade="all, delete-orphan",
        order_by="RightsItemRow.position",
    )


class RightsItemRow(Base):
    """One row of a rights sheet's "פירוט זכויות" table."""

    __tablename__ = "rights_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(
        ForeignKey("rights_reports.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int]
    name: Mapped[str] = mapped_column(String(256))
    structure: Mapped[str | None] = mapped_column(String(128))
    floor: Mapped[str | None] = mapped_column(String(128))
    location: Mapped[str | None] = mapped_column(String(128))
    value_text: Mapped[str | None] = mapped_column(String(128))
    value: Mapped[float | None]
    unit: Mapped[str | None] = mapped_column(String(128))
    qualifier: Mapped[str | None] = mapped_column(String(64))
    use: Mapped[str | None] = mapped_column(String(128))
    plan: Mapped[str | None] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(Text)

    report: Mapped[RightsReportRow] = relationship(back_populates="items")


class ParcelPlanRow(Base):
    """A statutory plan listed on a parcel's rights sheet, in force or in preparation."""

    __tablename__ = "parcel_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    parcel_id: Mapped[int] = mapped_column(ForeignKey("parcels.id", ondelete="CASCADE"), index=True)
    number: Mapped[str] = mapped_column(String(64))
    scope: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    name: Mapped[str | None] = mapped_column(Text)
    mavat_number: Mapped[str | None] = mapped_column(String(32))
    deposited_on: Mapped[date | None]
    approved_on: Mapped[date | None]
    section_77_on: Mapped[date | None]
    section_78_on: Mapped[date | None]
    publication: Mapped[str | None] = mapped_column(String(64))

    parcel: Mapped[ParcelRow] = relationship(back_populates="plans")


class UtilizedEntryRow(Base):
    """Utilized rights of a parcel entered by a person, e.g. from its building file."""

    __tablename__ = "utilized_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    parcel_id: Mapped[int] = mapped_column(
        ForeignKey("parcels.id", ondelete="CASCADE"), unique=True
    )
    main_sqm: Mapped[float | None]
    service_sqm: Mapped[float | None]
    total_sqm: Mapped[float | None]
    floors: Mapped[int | None]
    units: Mapped[int | None]
    note: Mapped[str | None] = mapped_column(Text)
    document_url: Mapped[str | None] = mapped_column(Text)
    entered_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)

    parcel: Mapped[ParcelRow] = relationship(back_populates="utilized_entry")
