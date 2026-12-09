import csv
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ron_zilka.db.repository import ListingRepository
from ron_zilka.db.schema import ListingRow
from ron_zilka.export import HEADERS, ExportFormat, export_listings
from ron_zilka.models import Listing, PropertyType, Source


def stored_rows(session_factory: sessionmaker[Session]) -> list[ListingRow]:
    with session_factory() as session:
        ListingRepository(session).upsert(
            Listing(
                source=Source.YAD2,
                source_listing_id="abc",
                url="https://www.yad2.co.il/realestate/item/abc",
                title='=HYPERLINK("http://evil")',
                price_ils=3_500_000,
                street="דיזנגוף",
                house_number="100",
                phones=["+972507654321"],
                property_type=PropertyType.PENTHOUSE,
                building_rights_terms=["זכויות בנייה"],
                mentions_building_rights=True,
            )
        )
        session.commit()
        return list(session.scalars(select(ListingRow)).all())


def test_csv_export(tmp_path: Path, session_factory: sessionmaker[Session]) -> None:
    path = export_listings(stored_rows(session_factory), tmp_path / "out.csv", ExportFormat.CSV)
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        records = list(csv.DictReader(handle))
    assert list(records[0]) == HEADERS
    record = records[0]
    assert record["street"] == "דיזנגוף"
    assert record["price_ils"] == "3500000"
    assert record["phones"] == "050-765-4321"
    assert record["property_type"] == "penthouse"
    assert record["building_rights_terms"] == "זכויות בנייה"
    assert record["title"].startswith("'=")


def test_xlsx_export(tmp_path: Path, session_factory: sessionmaker[Session]) -> None:
    path = export_listings(
        stored_rows(session_factory), tmp_path / "x" / "out.xlsx", ExportFormat.XLSX
    )
    sheet = load_workbook(path).active
    assert sheet is not None
    assert [cell.value for cell in sheet[1]] == HEADERS
    values = {header: cell for header, cell in zip(HEADERS, sheet[2], strict=True)}
    assert values["price_ils"].value == 3_500_000
    assert values["url"].hyperlink is not None
    assert values["title"].data_type == "s"
    assert sheet.sheet_view.rightToLeft
