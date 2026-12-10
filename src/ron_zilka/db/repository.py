"""Data access for listings, price history, crawl runs and caches."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import select, tuple_, update
from sqlalchemy.orm import Session, selectinload, sessionmaker

from ron_zilka.db.schema import (
    CrawlRunRow,
    GisCacheRow,
    HttpCacheRow,
    ListingRow,
    ParcelPlanRow,
    ParcelRow,
    PriceHistoryRow,
    RightsItemRow,
    RightsReportRow,
    UtilizedEntryRow,
)
from ron_zilka.http_client import CachedResponse
from ron_zilka.models import Listing, Source, utcnow
from ron_zilka.rights.models import (
    ManualUtilized,
    ParcelContext,
    ParsedSheet,
    RightsSummary,
    SheetIndex,
    SheetOption,
)

# Values that enrichment or an opt-in collection step may have filled in. A later plain
# collection that lacks them must not erase them.
_STICKY_FIELDS = frozenset(
    {
        "gush",
        "helka",
        "sub_helka",
        "gush_helka_source",
        "lat",
        "lon",
        "phones",
        "contact_name",
        "plot_sqm",
    }
)


class UpsertOutcome(StrEnum):
    CREATED = "created"
    UPDATED = "updated"


@dataclass(frozen=True)
class UpsertResult:
    outcome: UpsertOutcome
    price_changed: bool
    row: ListingRow


class ListingRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, source: Source, source_listing_id: str) -> ListingRow | None:
        return self._session.scalars(
            select(ListingRow).where(
                ListingRow.source == source.value,
                ListingRow.source_listing_id == source_listing_id,
            )
        ).one_or_none()

    def upsert(self, listing: Listing, *, seen_at: datetime | None = None) -> UpsertResult:
        seen_at = seen_at or utcnow()
        values = listing.model_dump(mode="json")
        row = self.get(listing.source, listing.source_listing_id)

        if row is None:
            row = ListingRow(**values, first_seen_at=seen_at, last_seen_at=seen_at)
            self._session.add(row)
            if listing.price_ils is not None:
                row.price_history.append(
                    PriceHistoryRow(price_ils=listing.price_ils, observed_at=seen_at)
                )
            self._session.flush()
            return UpsertResult(UpsertOutcome.CREATED, price_changed=False, row=row)

        price_changed = listing.price_ils is not None and listing.price_ils != row.price_ils
        for key, value in values.items():
            if key in _STICKY_FIELDS and value in (None, []):
                continue
            setattr(row, key, value)
        row.last_seen_at = seen_at
        row.is_active = True
        if price_changed and listing.price_ils is not None:
            row.price_history.append(
                PriceHistoryRow(price_ils=listing.price_ils, observed_at=seen_at)
            )
        self._session.flush()
        return UpsertResult(UpsertOutcome.UPDATED, price_changed=price_changed, row=row)

    def stored_payload(self, source: Source, source_listing_id: str) -> dict[str, Any] | None:
        row = self.get(source, source_listing_id)
        return dict(row.raw_payload) if row is not None else None

    def deactivate_unseen(self, source: Source, city: str, *, seen_before: datetime) -> int:
        result = self._session.execute(
            update(ListingRow)
            .where(
                ListingRow.source == source.value,
                ListingRow.city == city,
                ListingRow.is_active.is_(True),
                ListingRow.last_seen_at < seen_before,
            )
            .values(is_active=False)
        )
        return int(getattr(result, "rowcount", 0) or 0)

    def missing_gush_helka(self, *, city: str | None = None) -> Sequence[ListingRow]:
        query = select(ListingRow).where(
            ListingRow.is_active.is_(True),
            (ListingRow.gush.is_(None)) | (ListingRow.helka.is_(None)),
        )
        if city:
            query = query.where(ListingRow.city == city)
        return self._session.scalars(query.order_by(ListingRow.id)).all()

    def search(
        self,
        *,
        sources: Sequence[Source] = (),
        city: str | None = None,
        include_inactive: bool = False,
        building_rights_only: bool = False,
    ) -> Sequence[ListingRow]:
        query = select(ListingRow)
        if sources:
            query = query.where(ListingRow.source.in_([s.value for s in sources]))
        if city:
            query = query.where(ListingRow.city == city)
        if not include_inactive:
            query = query.where(ListingRow.is_active.is_(True))
        if building_rights_only:
            query = query.where(ListingRow.mentions_building_rights.is_(True))
        return self._session.scalars(
            query.order_by(ListingRow.source, ListingRow.last_seen_at.desc())
        ).all()


class RunStatus(StrEnum):
    RUNNING = "running"
    PARTIAL = "partial"
    COMPLETED = "completed"
    FAILED = "failed"


class CrawlRunRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def start(self, source: Source, city: str, *, resume: bool) -> CrawlRunRow:
        """Start a new run, or continue the latest unfinished one when `resume` is set."""
        if resume:
            latest = self._session.scalars(
                select(CrawlRunRow)
                .where(CrawlRunRow.source == source.value, CrawlRunRow.city == city)
                .order_by(CrawlRunRow.id.desc())
                .limit(1)
            ).one_or_none()
            if latest is not None and latest.status != RunStatus.COMPLETED:
                latest.status = RunStatus.RUNNING
                latest.error = None
                self._session.flush()
                return latest
        run = CrawlRunRow(source=source.value, city=city, status=RunStatus.RUNNING)
        self._session.add(run)
        self._session.flush()
        return run

    def record_page(self, run: CrawlRunRow, *, page: int, listings: int) -> None:
        run.last_page = max(run.last_page, page)
        run.listings_seen += listings
        self._session.flush()

    def finish(self, run: CrawlRunRow, status: RunStatus, *, error: str | None = None) -> None:
        run.status = status
        run.error = error
        run.finished_at = utcnow()
        self._session.flush()


class HttpCacheRepository:
    """ETag cache. Each call uses its own short transaction, so it never holds SQLite's
    single write lock while the pipeline's session is committing."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def get(self, url: str) -> CachedResponse | None:
        with self._session_factory() as session:
            row = session.get(HttpCacheRow, url)
            return CachedResponse(row.etag, row.body) if row else None

    def put(self, url: str, *, etag: str | None, body: str) -> None:
        with self._session_factory.begin() as session:
            row = session.get(HttpCacheRow, url)
            if row is None:
                session.add(HttpCacheRow(url=url, etag=etag, body=body))
            else:
                row.etag, row.body, row.fetched_at = etag, body, utcnow()


class GisCacheRepository:
    """GIS response cache, with the same short-transaction behavior as `HttpCacheRepository`."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def get(self, key: str) -> dict[str, Any] | None:
        with self._session_factory() as session:
            row = session.get(GisCacheRow, key)
            return dict(row.payload) if row else None

    def put(self, key: str, payload: dict[str, Any]) -> None:
        with self._session_factory.begin() as session:
            row = session.get(GisCacheRow, key)
            if row is None:
                session.add(GisCacheRow(key=key, payload=payload))
            else:
                row.payload, row.fetched_at = payload, utcnow()


ParcelKey = tuple[int, int]

_SUMMARY_FIELDS = tuple(RightsSummary.model_fields)
_CONTEXT_FIELDS = tuple(ParcelContext.model_fields)
_MANUAL_FIELDS = tuple(ManualUtilized.model_fields)


class ParcelRepository:
    """Parcels, their rights sheets (one report per option) and listed plans."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, city: str, gush: int, helka: int) -> ParcelRow | None:
        return self._session.scalars(
            select(ParcelRow).where(
                ParcelRow.city == city, ParcelRow.gush == gush, ParcelRow.helka == helka
            )
        ).one_or_none()

    def get_or_create(self, city: str, gush: int, helka: int) -> ParcelRow:
        parcel = self.get(city, gush, helka)
        if parcel is None:
            parcel = ParcelRow(city=city, gush=gush, helka=helka)
            self._session.add(parcel)
            self._session.flush()
        return parcel

    def listed_keys(self, *, city: str) -> list[ParcelKey]:
        """Distinct parcels of active listings, in Gush/Helka order."""
        listed = (
            select(ListingRow.gush, ListingRow.helka)
            .where(
                ListingRow.city == city,
                ListingRow.is_active.is_(True),
                ListingRow.gush.is_not(None),
                ListingRow.helka.is_not(None),
            )
            .distinct()
            .order_by(ListingRow.gush, ListingRow.helka)
        )
        return [
            (gush, helka)
            for gush, helka in self._session.execute(listed)
            if gush is not None and helka is not None
        ]

    def parcels_to_fetch(
        self,
        *,
        city: str,
        max_age: timedelta,
        refresh: bool = False,
        limit: int | None = None,
    ) -> list[ParcelKey]:
        """Parcels of active listings whose rights sheet is missing or older than `max_age`."""
        keys = self.listed_keys(city=city)
        if not refresh:
            cutoff = utcnow() - max_age
            fresh = {
                (parcel.gush, parcel.helka)
                for parcel in self._session.scalars(
                    select(ParcelRow).where(
                        ParcelRow.city == city, ParcelRow.rights_fetched_at >= cutoff
                    )
                )
            }
            keys = [key for key in keys if key not in fresh]
        return keys[:limit] if limit is not None else keys

    def record_index(self, parcel: ParcelRow, index: SheetIndex) -> None:
        parcel.migrash = index.migrash
        parcel.gush_status = index.gush_status
        self._session.flush()

    def save_report(
        self,
        parcel: ParcelRow,
        option: SheetOption,
        *,
        pdf_path: str,
        pdf_sha256: str,
        fetched_at: datetime | None = None,
    ) -> RightsReportRow:
        report = next((r for r in parcel.reports if r.option_code == option.code), None)
        if report is None:
            report = RightsReportRow(
                option_code=option.code, option_label=option.label, pdf_path="", pdf_sha256=""
            )
            parcel.reports.append(report)
        report.option_label = option.label
        report.pdf_path = pdf_path
        report.pdf_sha256 = pdf_sha256
        report.fetched_at = fetched_at or utcnow()
        self._session.flush()
        return report

    def drop_reports_except(self, parcel: ParcelRow, option_codes: Iterable[str]) -> None:
        """Forget report options the municipality no longer offers for this parcel."""
        keep = set(option_codes)
        parcel.reports = [report for report in parcel.reports if report.option_code in keep]
        self._session.flush()

    def apply_parse(
        self,
        report: RightsReportRow,
        sheet: ParsedSheet | None,
        summary: RightsSummary | None,
        *,
        error: str | None = None,
    ) -> None:
        report.parsed_at = utcnow()
        report.parse_error = error
        report.parser_version = sheet.parser_version if sheet else None
        report.produced_on = sheet.produced_on if sheet else None
        report.sections = dict(sheet.sections) if sheet else {}
        report.items = [
            RightsItemRow(
                position=item.position,
                name=item.right,
                structure=item.structure,
                floor=item.floor,
                location=item.location,
                value_text=item.value_text,
                value=item.value,
                unit=item.unit,
                qualifier=item.qualifier,
                use=item.use,
                plan=item.plan,
                note=item.note,
            )
            for item in (sheet.items if sheet else [])
        ]
        values = (summary or RightsSummary()).model_dump(mode="json")
        for field in _SUMMARY_FIELDS:
            setattr(report, field, values[field])
        if summary is None:
            report.rights_model = None
        self._session.flush()

    def apply_sheet(self, parcel: ParcelRow, sheet: ParsedSheet) -> None:
        """Copy parcel-level facts (address, lot, plans, alerts) from a parsed sheet."""
        parcel.street = sheet.street
        parcel.street_code = sheet.street_code
        parcel.house_number = sheet.house_number
        parcel.road_width_m = sheet.road_width_m
        parcel.front_line_m = sheet.front_line_m
        parcel.lot_area_sqm = sheet.lot_area_sqm
        parcel.rights_area_sqm = sheet.rights_area_sqm
        parcel.land_uses = list(sheet.land_uses)
        parcel.lot_notes = list(sheet.lot_notes)
        parcel.alerts = [alert.model_dump(mode="json") for alert in sheet.alerts]
        parcel.policies = [policy.model_dump(mode="json") for policy in sheet.policies]
        if sheet.gush_status:
            parcel.gush_status = sheet.gush_status
        parcel.plans = [
            ParcelPlanRow(
                number=plan.number,
                scope=plan.scope.value,
                status=plan.status.value,
                name=plan.name,
                mavat_number=plan.mavat_number,
                deposited_on=plan.deposited_on,
                approved_on=plan.approved_on,
                section_77_on=plan.section_77_on,
                section_78_on=plan.section_78_on,
                publication=plan.publication,
            )
            for plan in sheet.plans
        ]
        self._session.flush()

    def apply_context(self, parcel: ParcelRow, context: ParcelContext) -> None:
        for field in _CONTEXT_FIELDS:
            setattr(parcel, field, getattr(context, field))
        parcel.context_fetched_at = utcnow()
        self._session.flush()

    def set_utilized(self, parcel: ParcelRow, manual: ManualUtilized) -> UtilizedEntryRow:
        """Store a person's utilized-rights entry, replacing any earlier one."""
        entry = parcel.utilized_entry or UtilizedEntryRow()
        for field in _MANUAL_FIELDS:
            setattr(entry, field, getattr(manual, field))
        entry.entered_at = utcnow()
        parcel.utilized_entry = entry
        self._session.flush()
        return entry

    def clear_utilized(self, parcel: ParcelRow) -> bool:
        """Remove a parcel's utilized-rights entry; False when it had none."""
        if parcel.utilized_entry is None:
            return False
        parcel.utilized_entry = None
        self._session.flush()
        return True

    def mark_fetched(self, parcel: ParcelRow, *, error: str | None = None) -> None:
        parcel.rights_fetched_at = utcnow()
        parcel.rights_error = error
        self._session.flush()

    def reports(self, *, city: str | None = None) -> Sequence[RightsReportRow]:
        query = (
            select(RightsReportRow).join(ParcelRow).options(selectinload(RightsReportRow.parcel))
        )
        if city:
            query = query.where(ParcelRow.city == city)
        return self._session.scalars(query.order_by(RightsReportRow.id)).all()

    def by_keys(self, city: str, keys: Iterable[ParcelKey]) -> dict[ParcelKey, ParcelRow]:
        """Parcels with their reports, items and plans loaded, for export."""
        wanted = sorted(set(keys))
        found: dict[ParcelKey, ParcelRow] = {}
        for start in range(0, len(wanted), 500):
            chunk = wanted[start : start + 500]
            query = (
                select(ParcelRow)
                .where(
                    ParcelRow.city == city,
                    tuple_(ParcelRow.gush, ParcelRow.helka).in_(chunk),
                )
                .options(
                    selectinload(ParcelRow.reports).selectinload(RightsReportRow.items),
                    selectinload(ParcelRow.plans),
                    selectinload(ParcelRow.utilized_entry),
                )
            )
            for parcel in self._session.scalars(query):
                found[(parcel.gush, parcel.helka)] = parcel
        return found
