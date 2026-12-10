"""Collection pipeline: fetch -> parse -> detect -> enrich -> store."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy.orm import Session, sessionmaker

from ron_zilka.cities import City
from ron_zilka.db.repository import (
    CrawlRunRepository,
    ListingRepository,
    ParcelKey,
    ParcelRepository,
    RunStatus,
    UpsertOutcome,
)
from ron_zilka.db.schema import ListingRow, ParcelRow, RightsReportRow
from ron_zilka.enrich import ParcelLookup, ParcelMatch
from ron_zilka.enrich.tlv_parcel_context import parcel_shape, street_lines
from ron_zilka.log import get_logger
from ron_zilka.models import GushHelkaSource, Listing, PropertyType, RawListing, utcnow
from ron_zilka.parsing.building_rights import detect_building_rights
from ron_zilka.parsing.gush_helka import find_gush_helka, is_valid_gush
from ron_zilka.parsing.numbers import (
    find_area_in_text,
    find_floor_in_text,
    find_plot_area_in_text,
    find_rooms_in_text,
    find_total_floors_in_text,
)
from ron_zilka.parsing.phones import extract_phones, merge_phones
from ron_zilka.parsing.property_type import classify_property_type
from ron_zilka.rights import ParcelContextProvider, RightsProvider
from ron_zilka.rights.models import ParsedSheet
from ron_zilka.rights.sheet_parser import parse_sheet
from ron_zilka.rights.summary import summarize
from ron_zilka.rights.tlv_sheet import SheetError, sha256_hex, store_report
from ron_zilka.rights.volumetric import with_volumetric_estimate
from ron_zilka.sources.base import DETAIL_PAYLOAD_KEYS, FetchOptions, ListingSource

log = get_logger(__name__)


@dataclass
class CollectStats:
    pages: int = 0
    seen: int = 0
    skipped: int = 0
    created: int = 0
    updated: int = 0
    price_changes: int = 0
    enriched: int = 0
    deactivated: int = 0
    status: RunStatus | None = None


def apply_text_detection(listing: Listing) -> Listing:
    """Fill gaps from the listing's free text and flag building-rights mentions."""
    text = listing.text_blob
    if not text:
        return listing
    updates: dict[str, Any] = {}

    rights = detect_building_rights(text)
    updates["mentions_building_rights"] = rights.found
    updates["building_rights_terms"] = rights.terms
    updates["building_rights_snippet"] = rights.snippet

    if listing.gush is None or listing.helka is None:
        found = find_gush_helka(text)
        if found and is_valid_gush(found.gush):
            updates |= {
                "gush": found.gush,
                "helka": found.helka,
                "sub_helka": found.sub_helka,
                "gush_helka_source": GushHelkaSource.LISTING,
            }

    if phones := extract_phones(text):
        updates["phones"] = merge_phones(listing.phones, phones)

    if listing.size_sqm is None:
        updates["size_sqm"] = find_area_in_text(text)
    if listing.plot_sqm is None:
        updates["plot_sqm"] = find_plot_area_in_text(text)
    if listing.rooms is None:
        updates["rooms"] = find_rooms_in_text(text)
    if listing.floor is None:
        floor, total_floors = find_floor_in_text(text)
        updates["floor"] = floor
        if listing.total_floors is None and total_floors is not None:
            updates["total_floors"] = total_floors
    if listing.total_floors is None and "total_floors" not in updates:
        updates["total_floors"] = find_total_floors_in_text(text)
    if listing.property_type is PropertyType.OTHER:
        updates["property_type"] = classify_property_type(listing.property_type_label, text)

    return listing.model_copy(update=updates)


def apply_parcel_match(listing: Listing, match: ParcelMatch) -> Listing:
    return listing.model_copy(
        update={
            "gush": match.gush,
            "helka": match.helka,
            "sub_helka": listing.sub_helka if listing.gush == match.gush else None,
            "gush_helka_source": match.source,
            "lat": listing.lat if listing.lat is not None else match.lat,
            "lon": listing.lon if listing.lon is not None else match.lon,
        }
    )


def needs_parcel(listing: Listing | ListingRow) -> bool:
    return listing.gush is None or listing.helka is None


def carry_over_details(raw: RawListing, stored: dict[str, Any] | None) -> RawListing:
    """Reuse detail-page data from the stored payload when this run skipped the detail page."""
    if not stored:
        return raw
    missing = {
        key: stored[key] for key in DETAIL_PAYLOAD_KEYS if key not in raw.payload and key in stored
    }
    if not missing:
        return raw
    return raw.model_copy(update={"payload": {**raw.payload, **missing}})


async def collect(
    source: ListingSource,
    city: City,
    *,
    session_factory: sessionmaker[Session],
    options: FetchOptions | None = None,
    parcel_lookup: ParcelLookup | None = None,
    resume: bool = False,
) -> CollectStats:
    options = options or FetchOptions()
    stats = CollectStats()
    with session_factory() as session:
        runs = CrawlRunRepository(session)
        listings = ListingRepository(session)
        run = runs.start(source.source, city.slug, resume=resume)
        session.commit()

        def has_details(source_listing_id: str) -> bool:
            stored = listings.stored_payload(source.source, source_listing_id)
            return stored is not None and "details" in stored

        options = replace(
            options,
            start_page=max(options.start_page, run.last_page + 1),
            skip_details=options.skip_details or has_details,
        )
        log.info("collect.start", source=source.source, city=city.slug, page=options.start_page)

        reached_end = False
        try:
            async for page in source.fetch(city, options):
                seen_at = utcnow()
                for raw in page.listings:
                    stats.seen += 1
                    stored = listings.stored_payload(source.source, raw.source_listing_id)
                    listing = source.parse(carry_over_details(raw, stored))
                    if listing is None:
                        stats.skipped += 1
                        continue
                    listing = apply_text_detection(listing).model_copy(
                        update={"city": city.name_he}
                    )
                    if parcel_lookup and needs_parcel(listing):
                        match = await parcel_lookup.lookup(
                            street=listing.street,
                            house_number=listing.house_number,
                            lat=listing.lat,
                            lon=listing.lon,
                        )
                        if match:
                            listing = apply_parcel_match(listing, match)
                            stats.enriched += 1
                    result = listings.upsert(listing, seen_at=seen_at)
                    # Caches write through their own connections; SQLite allows one writer.
                    session.commit()
                    if result.outcome is UpsertOutcome.CREATED:
                        stats.created += 1
                    else:
                        stats.updated += 1
                    stats.price_changes += int(result.price_changed)
                runs.record_page(run, page=page.number, listings=len(page.listings))
                session.commit()
                stats.pages += 1
                reached_end = page.is_last
                log.info("collect.page", page=page.number, listings=len(page.listings))

            stats.status = RunStatus.COMPLETED if reached_end else RunStatus.PARTIAL
            if stats.status is RunStatus.COMPLETED:
                stats.deactivated = listings.deactivate_unseen(
                    source.source, city.name_he, seen_before=run.started_at
                )
            runs.finish(run, stats.status)
            session.commit()
        except BaseException as error:
            session.rollback()
            runs.finish(run, RunStatus.FAILED, error=repr(error))
            session.commit()
            raise
    log.info("collect.done", **{k: str(v) for k, v in vars(stats).items()})
    return stats


async def enrich_missing_parcels(
    parcel_lookup: ParcelLookup,
    *,
    session_factory: sessionmaker[Session],
    city: City | None = None,
) -> int:
    """Look up Gush/Helka for stored listings that still lack it. Returns the number filled."""
    filled = 0
    with session_factory() as session:
        rows = ListingRepository(session).missing_gush_helka(city=city.name_he if city else None)
        for row in rows:
            match = await parcel_lookup.lookup(
                street=row.street, house_number=row.house_number, lat=row.lat, lon=row.lon
            )
            if match is None:
                continue
            row.gush, row.helka, row.sub_helka = match.gush, match.helka, None
            row.gush_helka_source = match.source.value
            row.lat = row.lat if row.lat is not None else match.lat
            row.lon = row.lon if row.lon is not None else match.lon
            filled += 1
            session.commit()
    return filled


@dataclass
class RightsStats:
    parcels: int = 0
    reports: int = 0
    parse_failures: int = 0
    no_sheet: int = 0
    failed: int = 0


async def _parse_report(
    repository: ParcelRepository, parcel: ParcelRow, report: RightsReportRow, pdf: bytes
) -> ParsedSheet | None:
    """Parse one stored PDF and save its rows and summary; None when parsing failed."""
    try:
        sheet = await asyncio.to_thread(parse_sheet, pdf)
    except Exception as error:  # pdfminer raises many unrelated types on malformed PDFs
        log.warning("rights.parse_failed", path=report.pdf_path, error=repr(error))
        repository.apply_parse(report, None, None, error=repr(error))
        return None
    summary = with_volumetric_estimate(
        summarize(sheet),
        parcel=parcel_shape(parcel.polygon_wkt),
        streets=street_lines(parcel.streets_wkt),
        front_line_m=sheet.front_line_m,
        road_width_m=sheet.road_width_m,
        lot_area_sqm=sheet.rights_area_sqm or sheet.lot_area_sqm,
    )
    repository.apply_parse(report, sheet, summary)
    return sheet


async def _fetch_parcel_rights(
    provider: RightsProvider,
    context_provider: ParcelContextProvider | None,
    repository: ParcelRepository,
    parcel: ParcelRow,
    *,
    rights_dir: Path,
    stats: RightsStats,
) -> None:
    # All network work (including GIS cache writes on their own connections) happens before
    # this session writes, because SQLite allows a single writer.
    index = await provider.options(parcel.gush, parcel.helka)
    if index is None:
        repository.mark_fetched(parcel, error="no rights sheet offered for this parcel")
        stats.no_sheet += 1
        return
    pdfs = await asyncio.gather(*(provider.report(index, option) for option in index.options))
    context = (
        await context_provider.fetch(parcel.gush, parcel.helka, fresh=True)
        if context_provider
        else None
    )
    repository.record_index(parcel, index)
    if context is not None:
        repository.apply_context(parcel, context)
    repository.drop_reports_except(parcel, [option.code for option in index.options])
    parcel_facts: ParsedSheet | None = None
    for option, pdf in zip(index.options, pdfs, strict=True):
        path = store_report(rights_dir, parcel.gush, parcel.helka, option.code, pdf)
        report = repository.save_report(
            parcel, option, pdf_path=str(path), pdf_sha256=sha256_hex(pdf)
        )
        sheet = await _parse_report(repository, parcel, report, pdf)
        stats.reports += 1
        stats.parse_failures += sheet is None
        parcel_facts = parcel_facts or sheet
    if parcel_facts is not None:
        repository.apply_sheet(parcel, parcel_facts)
    repository.mark_fetched(parcel)


async def enrich_rights(
    provider: RightsProvider,
    *,
    session_factory: sessionmaker[Session],
    city: City,
    rights_dir: Path,
    context_provider: ParcelContextProvider | None = None,
    max_age: timedelta = timedelta(days=90),
    refresh: bool = False,
    limit: int | None = None,
    parcels: Sequence[ParcelKey] | None = None,
) -> RightsStats:
    """Fetch, store and parse the official rights sheets of listed parcels.

    By default covers every parcel of an active listing whose sheet is missing or older than
    `max_age`; `parcels` restricts the run to specific (gush, helka) pairs.
    """
    stats = RightsStats()
    with session_factory() as session:
        repository = ParcelRepository(session)
        targets = (
            list(parcels)
            if parcels is not None
            else repository.parcels_to_fetch(
                city=city.name_he, max_age=max_age, refresh=refresh, limit=limit
            )
        )
        log.info("rights.start", city=city.slug, parcels=len(targets))
        for gush, helka in targets:
            parcel = repository.get_or_create(city.name_he, gush, helka)
            session.commit()
            try:
                await _fetch_parcel_rights(
                    provider,
                    context_provider,
                    repository,
                    parcel,
                    rights_dir=rights_dir,
                    stats=stats,
                )
            except (httpx.HTTPError, SheetError) as error:
                session.rollback()
                log.warning("rights.fetch_failed", gush=gush, helka=helka, error=str(error))
                stats.failed += 1
                continue
            stats.parcels += 1
            session.commit()
            log.info("rights.parcel_done", gush=gush, helka=helka)
    return stats


async def reparse_rights(
    session_factory: sessionmaker[Session], *, city: City | None = None
) -> int:
    """Re-run the parser and summaries over stored PDFs (e.g. after a parser change)."""
    reparsed = 0
    with session_factory() as session:
        repository = ParcelRepository(session)
        facts: dict[int, tuple[ParcelRow, ParsedSheet]] = {}
        for report in repository.reports(city=city.name_he if city else None):
            path = Path(report.pdf_path)
            if not path.is_file():
                log.warning("rights.pdf_missing", path=report.pdf_path)
                continue
            sheet = await _parse_report(repository, report.parcel, report, path.read_bytes())
            if sheet is not None:
                facts.setdefault(report.parcel_id, (report.parcel, sheet))
            reparsed += 1
            session.commit()
        for parcel, sheet in facts.values():
            repository.apply_sheet(parcel, sheet)
        session.commit()
    return reparsed
