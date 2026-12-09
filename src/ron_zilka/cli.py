"""Command-line interface: `ron-zilka --help`."""

import asyncio
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import httpx
import typer
from sqlalchemy.orm import Session, sessionmaker

from ron_zilka.cities import CITIES, City, get_city
from ron_zilka.config import Settings, get_settings
from ron_zilka.db.engine import make_engine, make_session_factory, upgrade_database
from ron_zilka.db.repository import GisCacheRepository, ListingRepository
from ron_zilka.enrich import ParcelLookup
from ron_zilka.enrich.tlv_gis import TelAvivGis
from ron_zilka.export import ExportFormat, export_listings
from ron_zilka.http_client import make_client
from ron_zilka.log import configure_logging, get_logger
from ron_zilka.models import Source
from ron_zilka.pipeline import collect as collect_listings
from ron_zilka.pipeline import enrich_missing_parcels
from ron_zilka.sources.base import FetchOptions
from ron_zilka.sources.browser import BrowserSetupError, install_chromium, verify_browser
from ron_zilka.sources.registry import open_source, uses_browser

app = typer.Typer(help="Collect and analyze for-sale property listings.", no_args_is_help=True)
db_app = typer.Typer(help="Database maintenance.", no_args_is_help=True)
browser_app = typer.Typer(help="Playwright browser setup and diagnostics.", no_args_is_help=True)
app.add_typer(db_app, name="db")
app.add_typer(browser_app, name="browser")

log = get_logger(__name__)


class SourceChoice(StrEnum):
    ALL = "all"
    BIDSPIRIT = Source.BIDSPIRIT.value
    YAD2 = Source.YAD2.value
    MADLAN = Source.MADLAN.value


CityOption = Annotated[str, typer.Option("--city", help=f"One of: {', '.join(sorted(CITIES))}.")]


@app.callback()
def main(
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging.")] = False,
) -> None:
    configure_logging(verbose=verbose)


def _prepare_database(settings: Settings) -> sessionmaker[Session]:
    settings.ensure_dirs()
    url = settings.resolved_database_url
    upgrade_database(url)
    return make_session_factory(make_engine(url))


def _parcel_lookup(
    city: City, client: httpx.AsyncClient, session_factory: sessionmaker[Session]
) -> ParcelLookup | None:
    if city.slug == "tel-aviv":
        return TelAvivGis(client, cache=GisCacheRepository(session_factory))
    return None


def _resolve_city(slug: str) -> City:
    try:
        return get_city(slug)
    except ValueError as error:
        raise typer.BadParameter(str(error)) from None


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Create or migrate the database schema to the latest version."""
    settings = get_settings()
    _prepare_database(settings)
    typer.echo(f"Database is up to date: {settings.resolved_database_url}")


@browser_app.command("install")
def browser_install(
    with_deps: Annotated[
        bool,
        typer.Option(
            "--with-deps",
            help="Also install OS libraries required by Chromium (may require sudo on Linux).",
        ),
    ] = False,
) -> None:
    """Install Playwright Chromium for Yad2 and Madlan."""
    try:
        install_chromium(with_deps=with_deps)
    except BrowserSetupError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from None
    typer.echo("Playwright Chromium is installed.")


@browser_app.command("check")
def browser_check(
    headed: Annotated[
        bool, typer.Option(help="Verify headed browser launch (requires a display).")
    ] = False,
) -> None:
    """Verify that Playwright Chromium is installed and can launch."""
    settings = get_settings()
    try:
        result = asyncio.run(verify_browser(settings, headed=headed))
    except BrowserSetupError as error:
        typer.echo(f"Browser check failed: {error}", err=True)
        raise typer.Exit(code=1) from None
    mode = "headed" if result.headed else "headless"
    target = (
        f"channel={result.channel}"
        if result.channel
        else str(result.executable_path or "playwright-managed")
    )
    typer.echo(f"Browser check passed ({mode}): {target}")
    if result.browsers_path_env:
        typer.echo(f"PLAYWRIGHT_BROWSERS_PATH={result.browsers_path_env}")
    if result.headed_executable_exists is False:
        typer.echo(
            "Warning: headed Chromium binary is missing; run `ron-zilka browser install` "
            "before using `--headed`.",
            err=True,
        )


@app.command()
def collect(
    source: Annotated[
        SourceChoice, typer.Option("--source", "-s", help="Which source to collect from.")
    ] = SourceChoice.ALL,
    city: CityOption = "tel-aviv",
    max_pages: Annotated[
        int | None, typer.Option(help="Stop after this many pages (catalogs for Bidspirit).")
    ] = None,
    resume: Annotated[bool, typer.Option(help="Continue the last unfinished run.")] = False,
    headed: Annotated[
        bool, typer.Option(help="Show the browser window (lets you solve a captcha once).")
    ] = False,
    details: Annotated[
        bool,
        typer.Option(
            help="Yad2/Madlan: open each new listing's page for its description, phone and "
            "Gush/Helka. Listings collected before are not reopened."
        ),
    ] = True,
    reveal_phones: Annotated[
        bool, typer.Option(help="Yad2: click 'show phone' on each listing. Slow; opt-in.")
    ] = False,
    enrich: Annotated[
        bool, typer.Option(help="Look up missing Gush/Helka in the municipal GIS.")
    ] = True,
) -> None:
    """Collect for-sale listings into the local database."""
    settings = get_settings()
    target_city = _resolve_city(city)
    sources = list(Source) if source is SourceChoice.ALL else [Source(source.value)]
    options = FetchOptions(
        max_pages=max_pages, headed=headed, details=details, reveal_phones=reveal_phones
    )
    failed = asyncio.run(_collect(settings, sources, target_city, options, resume, enrich))
    if failed:
        typer.echo(f"Failed sources: {', '.join(failed)}", err=True)
        raise typer.Exit(code=1)


async def _collect(
    settings: Settings,
    sources: list[Source],
    city: City,
    options: FetchOptions,
    resume: bool,
    enrich: bool,
) -> list[str]:
    session_factory = _prepare_database(settings)
    failed: list[str] = []
    browser_setup_failed = False
    async with make_client(settings) as client:
        parcel_lookup = _parcel_lookup(city, client, session_factory) if enrich else None
        for source in sources:
            if browser_setup_failed and uses_browser(source):
                log.warning("collect.skipped", source=source, reason="browser setup failed")
                failed.append(source.value)
                continue
            try:
                async with open_source(
                    source,
                    client=client,
                    settings=settings,
                    session_factory=session_factory,
                    options=options,
                ) as listing_source:
                    stats = await collect_listings(
                        listing_source,
                        city,
                        session_factory=session_factory,
                        options=options,
                        parcel_lookup=parcel_lookup,
                        resume=resume,
                    )
                typer.echo(
                    f"{source}: {stats.status} - {stats.created} new, {stats.updated} updated, "
                    f"{stats.price_changes} price changes, {stats.enriched} parcels looked up, "
                    f"{stats.deactivated} no longer listed"
                )
            except BrowserSetupError as error:
                browser_setup_failed = True
                log.error("collect.browser_setup_failed", source=source)
                typer.echo(f"Browser setup error: {error}", err=True)
                failed.append(source.value)
            except Exception as error:
                log.error("collect.failed", source=source, error=str(error))
                failed.append(source.value)
    return failed


@app.command()
def enrich(city: CityOption = "tel-aviv") -> None:
    """Look up Gush/Helka for stored listings that still lack it."""
    settings = get_settings()
    target_city = _resolve_city(city)

    async def run() -> int:
        session_factory = _prepare_database(settings)
        async with make_client(settings) as client:
            lookup = _parcel_lookup(target_city, client, session_factory)
            if lookup is None:
                return 0
            return await enrich_missing_parcels(
                lookup, session_factory=session_factory, city=target_city
            )

    typer.echo(f"Filled Gush/Helka for {asyncio.run(run())} listings.")


@app.command()
def export(
    export_format: Annotated[
        ExportFormat, typer.Option("--format", "-f", help="Output file format.")
    ] = ExportFormat.XLSX,
    output: Annotated[Path | None, typer.Option("--output", "-o", help="Output file.")] = None,
    city: CityOption = "tel-aviv",
    source: Annotated[
        list[Source] | None, typer.Option("--source", "-s", help="Repeat to pick several.")
    ] = None,
    include_inactive: Annotated[
        bool, typer.Option(help="Include listings that are no longer online.")
    ] = False,
    building_rights_only: Annotated[
        bool, typer.Option(help="Only listings that mention building rights.")
    ] = False,
) -> None:
    """Export stored listings to Excel or CSV."""
    settings = get_settings()
    target_city = _resolve_city(city)
    session_factory = _prepare_database(settings)
    path = output or (
        settings.data_dir
        / "exports"
        / f"listings-{target_city.slug}-{datetime.now():%Y%m%d-%H%M}.{export_format}"
    )
    with session_factory() as session:
        rows = ListingRepository(session).search(
            sources=source or (),
            city=target_city.name_he,
            include_inactive=include_inactive,
            building_rights_only=building_rights_only,
        )
        export_listings(rows, path, export_format)
    typer.echo(f"Exported {len(rows)} listings to {path}")
