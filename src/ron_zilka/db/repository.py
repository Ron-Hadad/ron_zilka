"""Data access for listings, price history, crawl runs and caches."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from ron_zilka.db.schema import (
    CrawlRunRow,
    GisCacheRow,
    HttpCacheRow,
    ListingRow,
    PriceHistoryRow,
)
from ron_zilka.http_client import CachedResponse
from ron_zilka.models import Listing, Source, utcnow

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
