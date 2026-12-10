import csv
from pathlib import Path

import pytest
from openpyxl import load_workbook
from sqlalchemy import func, select
from typer.testing import CliRunner

from ron_zilka import cli, pipeline
from ron_zilka.cities import TEL_AVIV
from ron_zilka.config import Settings
from ron_zilka.db.repository import ListingRepository
from ron_zilka.db.schema import UtilizedEntryRow
from ron_zilka.export import HEADERS
from ron_zilka.models import Listing, Source
from ron_zilka.utilized_io import TEMPLATE_HEADERS

from support import FakeParcelContext, FakeRightsSheets, golden_parse

runner = CliRunner()
SHEETS = {
    (6212, 543): {"בנין חדש": "6212_543_opt1", "בנין קיים": "6212_543_opt2"},
    (6213, 460): {"בנין חדש": "6213_460_opt1"},
}


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    configured = Settings(data_dir=tmp_path, database_url=None)
    monkeypatch.setattr(cli, "get_settings", lambda: configured)
    monkeypatch.setattr(pipeline, "parse_sheet", golden_parse)
    provider = FakeRightsSheets(SHEETS)
    monkeypatch.setattr(cli, "_rights_providers", lambda *args: (provider, FakeParcelContext()))
    return configured


def add_listings(settings: Settings, *parcels: tuple[int, int]) -> None:
    with cli._prepare_database(settings)() as session:
        for gush, helka in parcels:
            ListingRepository(session).upsert(
                Listing(
                    source=Source.YAD2,
                    source_listing_id=f"{gush}-{helka}",
                    url=f"https://www.yad2.co.il/realestate/item/{gush}-{helka}",
                    city=TEL_AVIV.name_he,
                    gush=gush,
                    helka=helka,
                )
            )
        session.commit()


def entries(settings: Settings) -> int:
    with cli._prepare_database(settings)() as session:
        return session.scalar(select(func.count()).select_from(UtilizedEntryRow)) or 0


def test_set_merges_validates_and_clears(settings: Settings) -> None:
    first = runner.invoke(
        cli.app, ["utilized", "set", "6212", "543", "--main-sqm", "300", "--service-sqm", "60"]
    )
    assert first.exit_code == 0, first.output
    assert "total 360 m² (manual), main 300 m², service 60 m²" in first.output
    assert "block=6212_543" in first.output

    units = runner.invoke(cli.app, ["utilized", "set", "6212", "543", "--units", "4"])
    assert "units 4 (manual)" in units.output
    assert "main 300 m²" in units.output

    rejected = runner.invoke(cli.app, ["utilized", "set", "6212", "543", "--total-sqm", "200"])
    assert rejected.exit_code == 1
    assert "Not saved" in rejected.output and "more than the total" in rejected.output
    assert (
        "total 360 m²"
        in runner.invoke(cli.app, ["utilized", "set", "6212", "543", "--floors", "2"]).output
    )

    assert (
        "Cleared the entry for 6212/543."
        in runner.invoke(cli.app, ["utilized", "clear", "6212", "543"]).output
    )
    assert (
        "No entry for 6212/543."
        in runner.invoke(cli.app, ["utilized", "clear", "6212", "543"]).output
    )
    assert entries(settings) == 0


def test_rights_show_includes_utilized_section(settings: Settings) -> None:
    result = runner.invoke(cli.app, ["rights", "show", "6213", "460"])
    assert result.exit_code == 0, result.output
    assert "Utilized: total 1,239.9 m² (permit_demolition)" in result.output
    assert "floors 4 (gis)" in result.output
    assert "New building requested on 21/06/2023 (permit/request 20230927)" in result.output
    assert "29 units, 10 residential floors" in result.output
    assert "Building file (file 04780040):" in result.output


def test_template_import_and_export(settings: Settings, tmp_path: Path) -> None:
    add_listings(settings, (6212, 543), (6213, 460))
    assert runner.invoke(cli.app, ["rights", "fetch"]).exit_code == 0

    template = tmp_path / "template.csv"
    written = runner.invoke(cli.app, ["utilized", "template", "-o", str(template)])
    assert written.exit_code == 0, written.output
    assert "Wrote 2 parcels" in written.output
    with template.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert list(rows[0]) == TEMPLATE_HEADERS
    first, second = rows
    assert (first["gush"], first["helka"], first["street"]) == ("6212", "543", "יהודה המכבי")
    assert (first["auto_total_sqm"], first["auto_area_source"]) == ("401.7", "gis_estimate")
    assert first["building_file_url"].endswith("block=6212_543")
    assert (second["building_file"], second["auto_area_source"]) == (
        "04780040",
        "permit_demolition",
    )

    first |= {"main_sqm": "1,050", "service_sqm": "210", "units": "8", "note": "היתר 1960"}
    with template.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=TEMPLATE_HEADERS)
        writer.writeheader()
        writer.writerows([first, second])
    imported = runner.invoke(cli.app, ["utilized", "import", str(template)])
    assert imported.exit_code == 0, imported.output
    assert "Imported 1 entries." in imported.output

    missing = tmp_path / "missing.csv"
    runner.invoke(cli.app, ["utilized", "template", "-o", str(missing), "--missing-only"])
    with missing.open(encoding="utf-8-sig", newline="") as handle:
        assert [row["helka"] for row in csv.DictReader(handle)] == ["460"]

    workbook = tmp_path / "out.xlsx"
    assert runner.invoke(cli.app, ["export", "-o", str(workbook)]).exit_code == 0
    sheet = load_workbook(workbook)["listings"]
    records = [
        {header: cell for header, cell in zip(HEADERS, row, strict=True)}
        for row in sheet.iter_rows(min_row=2)
    ]
    by_helka = {record["helka"].value: record for record in records}
    manual = by_helka[543]
    assert (manual["utilized_main_sqm"].value, manual["utilized_service_sqm"].value) == (1050, 210)
    assert manual["utilized_total_sqm"].value == 1260
    assert manual["utilized_area_source"].value == "manual"
    assert (manual["utilized_units"].value, manual["utilized_units_per_dunam"].value) == (8, 13.5)
    assert manual["unused_rights_sqm_estimate"].value == pytest.approx(227.2, abs=1)
    assert manual["unused_units"].value == 23 - 8
    assert manual["utilized_notes"].value == "היתר 1960"
    assert manual["building_file_url"].hyperlink is not None
    pending = by_helka[460]
    assert pending["utilized_area_source"].value == "permit_demolition"
    assert pending["new_building_status"].value == "requested"
    assert pending["building_file"].value == "04780040"


def test_import_rejects_invalid_rows_and_stores_nothing(settings: Settings, tmp_path: Path) -> None:
    path = tmp_path / "bad.csv"
    path.write_text(
        "gush,helka,main_sqm,service_sqm,total_sqm,floors,units,note\n"
        "6212,543,300,60,,,,\n"
        "6212,544,abc,,,,,\n"
        "6212,545,500,100,550,,,\n"
        "6212,543,,,,3,,\n"
        "x,1,,,,2.5,,\n"
        "6212,546,,,,,,only a note\n",
        encoding="utf-8",
    )
    result = runner.invoke(cli.app, ["utilized", "import", str(path)])
    assert result.exit_code == 1
    output = result.output
    assert "Nothing imported" in output
    assert "line 3: could not convert string to float: 'abc'" in output
    assert "line 4: " in output and "more than the total" in output
    assert "line 5: 6212/543 already on line 2" in output
    assert "line 6: '2.5' is not a whole number" in output
    assert "line 7" not in output
    assert entries(settings) == 0

    no_columns = tmp_path / "columns.csv"
    no_columns.write_text("block,parcel\n1,2\n", encoding="utf-8")
    missing = runner.invoke(cli.app, ["utilized", "import", str(no_columns)])
    assert missing.exit_code == 1
    assert "missing column(s): gush, helka" in missing.output
