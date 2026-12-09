from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ron_zilka.cities import TEL_AVIV, City
from ron_zilka.db.repository import GisCacheRepository, RunStatus
from ron_zilka.db.schema import CrawlRunRow, ListingRow
from ron_zilka.enrich import ParcelMatch
from ron_zilka.models import GushHelkaSource, Listing, PropertyType, RawListing, Source
from ron_zilka.pipeline import apply_text_detection, collect, enrich_missing_parcels
from ron_zilka.sources.base import FetchOptions, Page
from ron_zilka.sources.bidspirit import parse_bidspirit_lot

from support import load_json


def make_raw(listing_id: str, **fields: Any) -> RawListing:
    return RawListing(
        source=Source.YAD2,
        source_listing_id=listing_id,
        url=f"https://example.test/{listing_id}",
        payload={"street": "דיזנגוף", "house_number": "100", **fields},
    )


class FakeSource:
    source = Source.YAD2

    def __init__(self, pages: list[list[RawListing]], *, fail_on_page: int | None = None):
        self._pages = pages
        self._fail_on_page = fail_on_page

    async def fetch(self, city: City, options: FetchOptions) -> AsyncIterator[Page]:
        fetched = 0
        for number, listings in enumerate(self._pages, start=1):
            if number < options.start_page:
                continue
            if options.max_pages is not None and fetched >= options.max_pages:
                return
            if number == self._fail_on_page:
                raise RuntimeError("blocked")
            fetched += 1
            yield Page(number=number, listings=listings, is_last=number == len(self._pages))

    def parse(self, raw: RawListing) -> Listing | None:
        if raw.payload.get("skip"):
            return None
        return Listing(
            source=raw.source,
            source_listing_id=raw.source_listing_id,
            url=raw.url,
            description=raw.payload.get("description"),
            price_ils=raw.payload.get("price"),
            street=raw.payload["street"],
            house_number=raw.payload["house_number"],
            property_type_label=raw.payload.get("label"),
            property_type=PropertyType.APARTMENT,
        )


class FakeParcels:
    def __init__(self) -> None:
        self.calls = 0

    async def lookup(
        self,
        *,
        street: str | None,
        house_number: str | None,
        lat: float | None,
        lon: float | None,
    ) -> ParcelMatch | None:
        self.calls += 1
        if street == "דיזנגוף":
            return ParcelMatch(7091, 7, GushHelkaSource.TLV_GIS, lat=32.07, lon=34.77)
        return None


def rows(session_factory: sessionmaker[Session]) -> dict[str, ListingRow]:
    with session_factory() as session:
        found = session.scalars(select(ListingRow)).all()
        for row in found:
            _ = row.price_history
        return {row.source_listing_id: row for row in found}


def runs(session_factory: sessionmaker[Session]) -> list[CrawlRunRow]:
    with session_factory() as session:
        return list(session.scalars(select(CrawlRunRow).order_by(CrawlRunRow.id)).all())


@pytest.mark.anyio
async def test_collect_stores_detects_and_tracks_history(
    session_factory: sessionmaker[Session],
) -> None:
    first = FakeSource(
        [
            [
                make_raw(
                    "a",
                    price=3_000_000,
                    description="דירה עם זכויות בנייה על הגג. גוש 6904 חלקה 12. 050-7654321",
                ),
                make_raw("b", price=2_000_000),
            ],
            [make_raw("office", skip=True)],
        ]
    )
    stats = await collect(first, TEL_AVIV, session_factory=session_factory)
    assert (stats.pages, stats.seen, stats.created, stats.skipped) == (2, 3, 2, 1)
    assert stats.status is RunStatus.COMPLETED

    stored = rows(session_factory)
    a = stored["a"]
    assert a.city == TEL_AVIV.name_he
    assert a.mentions_building_rights
    assert a.building_rights_terms == ["זכויות בנייה", "זכויות על הגג"]
    assert (a.gush, a.helka, a.gush_helka_source) == (6904, 12, "listing")
    assert a.phones == ["+972507654321"]
    assert [p.price_ils for p in a.price_history] == [3_000_000]

    second = FakeSource([[make_raw("a", price=2_800_000)]])
    stats = await collect(second, TEL_AVIV, session_factory=session_factory)
    assert (stats.updated, stats.price_changes, stats.deactivated) == (1, 1, 1)

    stored = rows(session_factory)
    assert [p.price_ils for p in stored["a"].price_history] == [3_000_000, 2_800_000]
    assert stored["a"].first_seen_at < stored["a"].last_seen_at
    assert stored["a"].gush == 6904, "values found earlier must survive a sparser re-collection"
    assert stored["a"].phones == ["+972507654321"]
    assert stored["a"].is_active
    assert not stored["b"].is_active


@pytest.mark.anyio
async def test_partial_run_resumes_from_next_page(session_factory: sessionmaker[Session]) -> None:
    pages = [[make_raw("p1")], [make_raw("p2")], [make_raw("p3")]]

    stats = await collect(
        FakeSource(pages),
        TEL_AVIV,
        session_factory=session_factory,
        options=FetchOptions(max_pages=1),
    )
    assert stats.status is RunStatus.PARTIAL
    assert stats.deactivated == 0

    stats = await collect(FakeSource(pages), TEL_AVIV, session_factory=session_factory, resume=True)
    assert stats.status is RunStatus.COMPLETED
    assert stats.pages == 2
    assert set(rows(session_factory)) == {"p1", "p2", "p3"}
    assert all(row.is_active for row in rows(session_factory).values())
    assert len(runs(session_factory)) == 1


@pytest.mark.anyio
async def test_failed_run_is_recorded_and_resumable(session_factory: sessionmaker[Session]) -> None:
    pages = [[make_raw("p1")], [make_raw("p2")]]
    with pytest.raises(RuntimeError, match="blocked"):
        await collect(FakeSource(pages, fail_on_page=2), TEL_AVIV, session_factory=session_factory)

    [run] = runs(session_factory)
    assert (run.status, run.last_page) == (RunStatus.FAILED, 1)
    assert run.error is not None

    stats = await collect(FakeSource(pages), TEL_AVIV, session_factory=session_factory, resume=True)
    assert stats.pages == 1
    assert stats.status is RunStatus.COMPLETED


@pytest.mark.anyio
async def test_parcel_lookup_fills_missing_gush_helka(
    session_factory: sessionmaker[Session],
) -> None:
    parcels = FakeParcels()
    source = FakeSource([[make_raw("x"), make_raw("y", street="לא קיים")]])
    stats = await collect(source, TEL_AVIV, session_factory=session_factory, parcel_lookup=parcels)
    assert stats.enriched == 1
    stored = rows(session_factory)
    assert (stored["x"].gush, stored["x"].helka, stored["x"].gush_helka_source) == (
        7091,
        7,
        "tlv_gis",
    )
    assert stored["x"].lat == 32.07
    assert stored["y"].gush is None


class CachingParcels(FakeParcels):
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        super().__init__()
        self.cache = GisCacheRepository(session_factory)

    async def lookup(
        self,
        *,
        street: str | None,
        house_number: str | None,
        lat: float | None,
        lon: float | None,
    ) -> ParcelMatch | None:
        self.cache.put(f"{street}:{house_number}", {"features": []})
        return await super().lookup(street=street, house_number=house_number, lat=lat, lon=lon)


@pytest.mark.anyio
async def test_lookup_cache_writes_do_not_wait_on_the_pipeline(
    session_factory: sessionmaker[Session],
) -> None:
    source = FakeSource([[make_raw("x"), make_raw("y", house_number="5"), make_raw("z")]])
    parcels = CachingParcels(session_factory)
    stats = await collect(source, TEL_AVIV, session_factory=session_factory, parcel_lookup=parcels)
    assert (stats.created, parcels.calls) == (3, 3)


@pytest.mark.anyio
async def test_enrich_missing_parcels_updates_stored_rows(
    session_factory: sessionmaker[Session],
) -> None:
    await collect(FakeSource([[make_raw("x")]]), TEL_AVIV, session_factory=session_factory)
    filled = await enrich_missing_parcels(
        FakeParcels(), session_factory=session_factory, city=TEL_AVIV
    )
    assert filled == 1
    assert rows(session_factory)["x"].gush == 7091


class DetailSource(FakeSource):
    """Adds a "details" payload part only for listings the pipeline has not detailed yet."""

    def __init__(self, ids: list[str]) -> None:
        super().__init__([])
        self.ids = ids
        self.detailed: list[str] = []

    async def fetch(self, city: City, options: FetchOptions) -> AsyncIterator[Page]:
        listings = []
        for listing_id in self.ids:
            raw = make_raw(listing_id)
            if options.wants_details(listing_id):
                self.detailed.append(listing_id)
                raw = raw.model_copy(
                    update={"payload": {**raw.payload, "details": {"description": "פנטהאוז"}}}
                )
            listings.append(raw)
        yield Page(number=1, listings=listings, is_last=True)

    def parse(self, raw: RawListing) -> Listing | None:
        listing = super().parse(raw)
        assert listing is not None
        description = (raw.payload.get("details") or {}).get("description")
        return listing.model_copy(update={"description": description, "raw_payload": raw.payload})


@pytest.mark.anyio
async def test_detail_pages_are_fetched_once_and_carried_over(
    session_factory: sessionmaker[Session],
) -> None:
    first = DetailSource(["a"])
    await collect(first, TEL_AVIV, session_factory=session_factory)
    assert first.detailed == ["a"]

    second = DetailSource(["a", "b"])
    await collect(second, TEL_AVIV, session_factory=session_factory)
    assert second.detailed == ["b"]
    stored = rows(session_factory)
    assert stored["a"].description == "פנטהאוז", "the stored detail payload is reused"
    assert stored["a"].raw_payload["details"] == {"description": "פנטהאוז"}


def test_text_detection_on_bidspirit_notes() -> None:
    document = load_json("bidspirit/catalog_83170.json")
    lot = document["lots"][0]
    raw = RawListing(
        source=Source.BIDSPIRIT,
        source_listing_id="iclaw-nadlan:17210",
        url=lot["url"],
        payload={"lot": lot, "catalog": document["catalog"], "house": document["house"]},
    )
    parsed = parse_bidspirit_lot(raw)
    assert parsed is not None
    listing = apply_text_detection(parsed)
    assert listing.mentions_building_rights
    assert 'תמ"א 38' in listing.building_rights_terms
    assert (listing.rooms, listing.floor, listing.size_sqm, listing.total_floors) == (
        4,
        4,
        89,
        8,
    )
    assert (listing.gush, listing.helka, listing.sub_helka) == (6212, 1107, 13)
