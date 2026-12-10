from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from ron_zilka import pipeline
from ron_zilka.cities import TEL_AVIV
from ron_zilka.db.repository import ListingRepository, ParcelRepository
from ron_zilka.db.schema import ParcelRow, RightsItemRow, RightsReportRow
from ron_zilka.models import Listing, Source, utcnow
from ron_zilka.pipeline import enrich_rights, reparse_rights
from ron_zilka.rights.models import SheetOption

from support import FakeParcelContext, FakeRightsSheets, golden_parse

CITY = TEL_AVIV.name_he
SHEETS = {
    (6212, 543): {"בנין חדש": "6212_543_opt1", "בנין קיים": "6212_543_opt2"},
    (6213, 460): {"בנין חדש": "6213_460_opt1"},
}


@pytest.fixture(autouse=True)
def golden_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "parse_sheet", golden_parse)


def add_listing(
    session_factory: sessionmaker[Session], listing_id: str, gush: int, helka: int
) -> None:
    with session_factory() as session:
        ListingRepository(session).upsert(
            Listing(
                source=Source.YAD2,
                source_listing_id=listing_id,
                url=f"https://example.test/{listing_id}",
                city=CITY,
                gush=gush,
                helka=helka,
            )
        )
        session.commit()


async def run(
    session_factory: sessionmaker[Session], rights_dir: Path, **kwargs: object
) -> pipeline.RightsStats:
    return await enrich_rights(
        FakeRightsSheets(SHEETS, failing=frozenset({(7000, 1)})),
        context_provider=FakeParcelContext(),
        session_factory=session_factory,
        city=TEL_AVIV,
        rights_dir=rights_dir,
        **kwargs,  # type: ignore[arg-type]
    )


@pytest.mark.anyio
async def test_enrich_rights_end_to_end(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    for listing_id, gush, helka in (("a", 6212, 543), ("b", 6212, 543), ("c", 6628, 279)):
        add_listing(session_factory, listing_id, gush, helka)
    add_listing(session_factory, "d", 7000, 1)

    stats = await run(session_factory, tmp_path)
    assert (stats.parcels, stats.reports, stats.no_sheet, stats.failed) == (2, 2, 1, 1)
    assert stats.parse_failures == 0

    with session_factory() as session:
        repository = ParcelRepository(session)
        parcel = repository.get(CITY, 6212, 543)
        assert parcel is not None and parcel.rights_fetched_at is not None
        assert (parcel.street, parcel.house_number, parcel.lot_area_sqm) == (
            "יהודה המכבי",
            "12",
            593,
        )
        assert parcel.land_uses == ["מגורים ב"]
        assert len(parcel.plans) == 60
        assert parcel.existing_built_sqm == pytest.approx(401.7, abs=0.1)
        assert parcel.polygon_wkt is not None and parcel.streets_wkt is not None
        new, existing = parcel.reports
        assert (new.option_code, new.option_label) == ("1", "בנין חדש")
        assert new.rights_model == "volumetric"
        assert new.area_is_estimate and new.estimate_confidence == "high"
        assert new.total_area_sqm == pytest.approx(1487.2, abs=1)
        assert (new.max_floors, new.max_units, new.density_factor_sqm) == (6, 23, 65)
        assert "freeze_77_78" in new.flags
        assert len(new.items) == 23
        assert Path(new.pdf_path) == tmp_path / "6212-543" / "opt1.pdf"
        assert Path(new.pdf_path).read_bytes().startswith(b"%PDF")
        assert len(new.pdf_sha256) == 64
        assert existing.rights_model == "unknown" and existing.total_area_sqm is None

        no_sheet = repository.get(CITY, 6628, 279)
        assert no_sheet is not None and no_sheet.rights_fetched_at is not None
        assert no_sheet.rights_error == "no rights sheet offered for this parcel"
        failed = repository.get(CITY, 7000, 1)
        assert failed is not None and failed.rights_fetched_at is None

    # Fresh sheets are skipped; the failed parcel is retried.
    again = FakeRightsSheets(SHEETS, failing=frozenset({(7000, 1)}))
    await enrich_rights(again, session_factory=session_factory, city=TEL_AVIV, rights_dir=tmp_path)
    assert again.requested == [(7000, 1)]

    refreshed = FakeRightsSheets(SHEETS)
    await enrich_rights(
        refreshed,
        session_factory=session_factory,
        city=TEL_AVIV,
        rights_dir=tmp_path,
        refresh=True,
        limit=2,
    )
    assert refreshed.requested == [(6212, 543), (6628, 279)]


@pytest.mark.anyio
async def test_refetch_replaces_items_and_drops_withdrawn_options(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    await run(session_factory, tmp_path, parcels=[(6212, 543)])
    narrowed = FakeRightsSheets({(6212, 543): {"בנין חדש": "6212_543_opt1"}})
    await enrich_rights(
        narrowed,
        session_factory=session_factory,
        city=TEL_AVIV,
        rights_dir=tmp_path,
        parcels=[(6212, 543)],
    )
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(RightsReportRow)) == 1
        assert session.scalar(select(func.count()).select_from(RightsItemRow)) == 23


@pytest.mark.anyio
async def test_reparse_uses_stored_pdfs(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    await run(session_factory, tmp_path, parcels=[(6213, 460)])
    with session_factory() as session:
        report = session.scalars(select(RightsReportRow)).one()
        report.total_area_sqm, report.items = None, []
        session.commit()

    assert await reparse_rights(session_factory, city=TEL_AVIV) == 1
    with session_factory() as session:
        report = session.scalars(select(RightsReportRow)).one()
        assert report.total_area_sqm == pytest.approx(3154.6, abs=1)
        assert report.max_units == 35
        assert len(report.items) > 10


def test_parcels_to_fetch_respects_age_and_activity(session_factory: sessionmaker[Session]) -> None:
    add_listing(session_factory, "a", 6212, 543)
    add_listing(session_factory, "b", 6213, 460)
    add_listing(session_factory, "c", 6628, 279)
    with session_factory() as session:
        repository = ParcelRepository(session)
        fresh = repository.get_or_create(CITY, 6212, 543)
        repository.mark_fetched(fresh)
        stale = repository.get_or_create(CITY, 6213, 460)
        repository.mark_fetched(stale)
        stale.rights_fetched_at = utcnow() - timedelta(days=100)
        listing = ListingRepository(session).get(Source.YAD2, "c")
        assert listing is not None
        listing.is_active = False
        session.commit()

        max_age = timedelta(days=90)
        assert repository.parcels_to_fetch(city=CITY, max_age=max_age) == [(6213, 460)]
        assert repository.parcels_to_fetch(city=CITY, max_age=max_age, refresh=True) == [
            (6212, 543),
            (6213, 460),
        ]
        assert repository.parcels_to_fetch(city="חיפה", max_age=max_age) == []


def test_deleting_a_parcel_cascades(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session:
        repository = ParcelRepository(session)
        parcel = repository.get_or_create(CITY, 6212, 543)
        report = repository.save_report(
            parcel, SheetOption(code="1", label="x"), pdf_path="p", pdf_sha256="0" * 64
        )
        repository.apply_parse(report, golden_parse(b"%PDF 6628_279_opt1"), None)
        session.commit()
        session.delete(parcel)
        session.commit()
        assert session.scalar(select(func.count()).select_from(RightsItemRow)) == 0
        assert session.scalar(select(func.count()).select_from(ParcelRow)) == 0
