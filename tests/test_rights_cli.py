from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook
from typer.testing import CliRunner

from ron_zilka import cli, pipeline
from ron_zilka.cities import TEL_AVIV
from ron_zilka.config import Settings
from ron_zilka.db.repository import ListingRepository
from ron_zilka.export import HEADERS, ITEM_HEADERS
from ron_zilka.models import Listing, Source

from support import FakeParcelContext, FakeRightsSheets, golden_parse

runner = CliRunner()
SHEETS = {(6212, 543): {"בנין חדש": "6212_543_opt1", "בנין קיים": "6212_543_opt2"}}


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    configured = Settings(data_dir=tmp_path, database_url=None)
    monkeypatch.setattr(cli, "get_settings", lambda: configured)
    monkeypatch.setattr(pipeline, "parse_sheet", golden_parse)
    return configured


@pytest.fixture
def sheets(monkeypatch: pytest.MonkeyPatch) -> FakeRightsSheets:
    provider = FakeRightsSheets(SHEETS)
    monkeypatch.setattr(cli, "_rights_providers", lambda *args: (provider, FakeParcelContext()))
    return provider


def test_rights_show_fetches_once_and_prints_summary(
    settings: Settings, sheets: FakeRightsSheets
) -> None:
    result = runner.invoke(cli.app, ["rights", "show", "6212", "543"])
    assert result.exit_code == 0, result.output
    output = result.output
    assert "Gush 6212 Helka 543  יהודה המכבי 12" in output
    assert "fr_meda_main.asp?gush=6212&helka=543" in output
    assert "[1] בנין חדש: volumetric (3729א)" in output
    assert "units 23, area 1,487" in output
    assert "estimate, high confidence" in output
    assert "flags: freeze_77_78" in output
    assert "Existing: 1 building(s), 2 floors, built 1947" in output
    assert "Plans in preparation:" in output

    again = runner.invoke(cli.app, ["rights", "show", "6212", "543"])
    assert again.exit_code == 0
    assert sheets.requested == [(6212, 543)]
    refreshed = runner.invoke(cli.app, ["rights", "show", "6212", "543", "--refresh"])
    assert refreshed.exit_code == 0
    assert sheets.requested == [(6212, 543), (6212, 543)]


def test_rights_show_reports_unavailable_sheet(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = FakeRightsSheets(SHEETS, failing=frozenset({(7000, 1)}))
    monkeypatch.setattr(cli, "_rights_providers", lambda *args: (provider, FakeParcelContext()))
    result = runner.invoke(cli.app, ["rights", "show", "7000", "1"])
    assert result.exit_code == 1
    assert "Could not fetch the rights sheet of 7000/1." in result.output


def add_listing(settings: Settings, **fields: Any) -> None:
    with cli._prepare_database(settings)() as session:
        ListingRepository(session).upsert(
            Listing(
                source=Source.YAD2,
                source_listing_id="abc",
                url="https://www.yad2.co.il/realestate/item/abc",
                city=TEL_AVIV.name_he,
                **fields,
            )
        )
        session.commit()


def test_fetch_reparse_and_export(
    settings: Settings, sheets: FakeRightsSheets, tmp_path: Path
) -> None:
    add_listing(settings, gush=6212, helka=543)

    fetched = runner.invoke(cli.app, ["rights", "fetch"])
    assert fetched.exit_code == 0, fetched.output
    assert "Rights sheets: 1 parcels, 2 reports, 0 without a sheet" in fetched.output
    reparsed = runner.invoke(cli.app, ["rights", "reparse"])
    assert "Re-parsed 2 rights reports." in reparsed.output

    path = tmp_path / "out.xlsx"
    exported = runner.invoke(cli.app, ["export", "-o", str(path)])
    assert exported.exit_code == 0, exported.output
    workbook = load_workbook(path)
    listings = workbook["listings"]
    assert [cell.value for cell in listings[1]] == HEADERS
    values = {header: cell for header, cell in zip(HEADERS, listings[2], strict=True)}
    assert values["rights_model"].value == "volumetric"
    assert values["rights_option"].value == "בנין חדש"
    assert values["approved_max_units"].value == 23
    assert values["approved_area_is_estimate"].value is True
    assert values["freeze_77_78"].value is True
    assert values["existing_floors"].value == 2
    assert values["unused_rights_sqm_estimate"].value == pytest.approx(1085.5, abs=1)
    assert values["rights_sheet_url"].hyperlink is not None
    items = workbook["rights_items"]
    assert [cell.value for cell in items[1]] == ITEM_HEADERS
    assert items.max_row == 1 + 23 + len(golden_parse(b"%PDF 6212_543_opt2").items)


def test_export_without_parcels_has_empty_rights(settings: Settings, tmp_path: Path) -> None:
    add_listing(settings)
    path = tmp_path / "out.xlsx"
    assert runner.invoke(cli.app, ["export", "-o", str(path)]).exit_code == 0
    workbook = load_workbook(path)
    assert workbook.sheetnames == ["listings"]
    row = {h: c.value for h, c in zip(HEADERS, workbook["listings"][2], strict=True)}
    assert row["rights_model"] is None and row["rights_sheet_url"] is None
