"""Export stored listings to CSV or Excel."""

import csv
from collections.abc import Callable, Sequence
from enum import StrEnum
from pathlib import Path

import phonenumbers
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from ron_zilka.db.schema import ListingRow


class ExportFormat(StrEnum):
    CSV = "csv"
    XLSX = "xlsx"


CellValue = str | int | float | bool | None

# Spreadsheet apps execute cells that start with these characters as formulas.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _national_phone(e164: str) -> str:
    try:
        number = phonenumbers.parse(e164, "IL")
    except phonenumbers.NumberParseException:
        return e164
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.NATIONAL)


def _joined(values: list[str]) -> str:
    return ", ".join(values)


COLUMNS: tuple[tuple[str, Callable[[ListingRow], CellValue]], ...] = (
    ("source", lambda r: r.source),
    ("url", lambda r: r.url),
    ("price_ils", lambda r: r.price_ils),
    ("city", lambda r: r.city),
    ("neighborhood", lambda r: r.neighborhood),
    ("street", lambda r: r.street),
    ("house_number", lambda r: r.house_number),
    ("raw_address", lambda r: r.raw_address),
    ("phones", lambda r: _joined([_national_phone(p) for p in r.phones])),
    ("contact_name", lambda r: r.contact_name),
    ("is_agent", lambda r: r.is_agent),
    ("gush", lambda r: r.gush),
    ("helka", lambda r: r.helka),
    ("sub_helka", lambda r: r.sub_helka),
    ("gush_helka_source", lambda r: r.gush_helka_source),
    ("size_sqm", lambda r: r.size_sqm),
    ("plot_sqm", lambda r: r.plot_sqm),
    ("rooms", lambda r: r.rooms),
    ("property_type", lambda r: r.property_type),
    ("property_type_label", lambda r: r.property_type_label),
    ("floor", lambda r: r.floor),
    ("total_floors", lambda r: r.total_floors),
    ("mentions_building_rights", lambda r: r.mentions_building_rights),
    ("building_rights_terms", lambda r: _joined(r.building_rights_terms)),
    ("building_rights_snippet", lambda r: r.building_rights_snippet),
    ("title", lambda r: r.title),
    ("lat", lambda r: r.lat),
    ("lon", lambda r: r.lon),
    ("is_active", lambda r: r.is_active),
    ("first_seen_at", lambda r: r.first_seen_at.isoformat(timespec="seconds")),
    ("last_seen_at", lambda r: r.last_seen_at.isoformat(timespec="seconds")),
    ("source_listing_id", lambda r: r.source_listing_id),
)
HEADERS = [name for name, _ in COLUMNS]


def _safe(value: CellValue) -> CellValue:
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def to_records(rows: Sequence[ListingRow]) -> list[list[CellValue]]:
    return [[_safe(getter(row)) for _, getter in COLUMNS] for row in rows]


def write_csv(rows: Sequence[ListingRow], path: Path) -> None:
    # utf-8-sig adds a BOM so Excel opens Hebrew text correctly.
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADERS)
        writer.writerows(to_records(rows))


def write_xlsx(rows: Sequence[ListingRow], path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "listings"
    sheet.sheet_view.rightToLeft = True
    sheet.append(HEADERS)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    url_column = HEADERS.index("url") + 1
    for record in to_records(rows):
        sheet.append(record)
        link_cell = sheet.cell(row=sheet.max_row, column=url_column)
        if isinstance(link_cell.value, str) and link_cell.value.startswith("http"):
            link_cell.hyperlink = link_cell.value
            link_cell.style = "Hyperlink"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for index, header in enumerate(HEADERS, start=1):
        width = 60 if header in {"url", "building_rights_snippet", "title"} else 16
        sheet.column_dimensions[get_column_letter(index)].width = width
    workbook.save(path)


def export_listings(rows: Sequence[ListingRow], path: Path, export_format: ExportFormat) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if export_format is ExportFormat.CSV:
        write_csv(rows, path)
    else:
        write_xlsx(rows, path)
    return path
