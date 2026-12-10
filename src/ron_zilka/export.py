"""Export stored listings to CSV or Excel."""

import csv
from collections.abc import Callable, Mapping, Sequence
from enum import StrEnum
from pathlib import Path

import phonenumbers
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from ron_zilka.db.repository import ParcelKey
from ron_zilka.db.schema import ListingRow, ParcelRow, RightsReportRow
from ron_zilka.rights.summary import FLAG_FREEZE
from ron_zilka.rights.tlv_sheet import sheet_url


class ExportFormat(StrEnum):
    CSV = "csv"
    XLSX = "xlsx"


CellValue = str | int | float | bool | None

# Spreadsheet apps execute cells that start with these characters as formulas.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
# Excel rejects longer cell values.
_MAX_CELL_CHARS = 32_000
_LINK_HEADERS = frozenset({"url", "rights_sheet_url"})
_WIDE_HEADERS = frozenset({"url", "building_rights_snippet", "title", "rights_sheet_url", "note"})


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


def primary_report(parcel: ParcelRow) -> RightsReportRow | None:
    """The report option with the largest approved area (usually "new building")."""
    parsed = [report for report in parcel.reports if report.parse_error is None]
    if not parsed:
        return None
    return max(parsed, key=lambda report: (report.total_area_sqm or -1.0, -int(report.id or 0)))


def unused_rights_sqm(parcel: ParcelRow, report: RightsReportRow | None) -> float | None:
    """Approved above-ground area minus the estimated built area; an estimate either way."""
    if report is None or report.total_area_sqm is None or parcel.existing_built_sqm is None:
        return None
    return round(report.total_area_sqm - parcel.existing_built_sqm, 1)


def _pending_plans(parcel: ParcelRow) -> str:
    return _joined(
        [
            plan.number
            for plan in parcel.plans
            if plan.status == "in_planning" and plan.scope != "national"
        ]
    )


RightsGetter = Callable[[ParcelRow, RightsReportRow | None], CellValue]

RIGHTS_COLUMNS: tuple[tuple[str, RightsGetter], ...] = (
    ("rights_land_use", lambda p, r: _joined(p.land_uses)),
    ("rights_plans", lambda p, r: _joined(r.governing_plans) if r else None),
    ("rights_model", lambda p, r: r.rights_model if r else None),
    ("rights_option", lambda p, r: r.option_label if r else None),
    ("approved_max_floors", lambda p, r: r.max_floors if r else None),
    ("approved_max_units", lambda p, r: r.max_units if r else None),
    ("approved_area_sqm", lambda p, r: r.total_area_sqm if r else None),
    ("approved_area_is_estimate", lambda p, r: r.area_is_estimate if r else None),
    ("estimate_confidence", lambda p, r: r.estimate_confidence if r else None),
    ("freeze_77_78", lambda p, r: FLAG_FREEZE in r.flags if r else None),
    ("pending_plans", lambda p, r: _pending_plans(p)),
    ("rights_flags", lambda p, r: _joined(r.flags) if r else None),
    ("existing_floors", lambda p, r: p.existing_max_floors),
    ("existing_year_built", lambda p, r: p.existing_year_built),
    ("existing_built_sqm", lambda p, r: p.existing_built_sqm),
    ("unused_rights_sqm_estimate", unused_rights_sqm),
    ("preservation", lambda p, r: p.preservation),
    ("rights_sheet_url", lambda p, r: sheet_url(p.gush, p.helka)),
    (
        "rights_fetched_at",
        lambda p, r: (
            p.rights_fetched_at.isoformat(timespec="seconds") if p.rights_fetched_at else None
        ),
    ),
)

HEADERS = [name for name, _ in COLUMNS] + [name for name, _ in RIGHTS_COLUMNS]

ITEM_HEADERS = [
    "gush",
    "helka",
    "option_code",
    "option_label",
    "position",
    "right",
    "structure",
    "floor",
    "location",
    "value_text",
    "value",
    "unit",
    "qualifier",
    "use",
    "plan",
    "note",
]

Parcels = Mapping[ParcelKey, ParcelRow]


def _safe(value: CellValue) -> CellValue:
    if isinstance(value, str):
        value = value[:_MAX_CELL_CHARS]
        if value.startswith(_FORMULA_PREFIXES):
            return "'" + value
    return value


def _parcel_of(row: ListingRow, parcels: Parcels) -> ParcelRow | None:
    if row.gush is None or row.helka is None:
        return None
    return parcels.get((row.gush, row.helka))


def _record(row: ListingRow, parcels: Parcels) -> list[CellValue]:
    values = [getter(row) for _, getter in COLUMNS]
    parcel = _parcel_of(row, parcels)
    if parcel is None:
        values.extend(None for _ in RIGHTS_COLUMNS)
    else:
        report = primary_report(parcel)
        values.extend(getter(parcel, report) for _, getter in RIGHTS_COLUMNS)
    return [_safe(value) for value in values]


def to_records(rows: Sequence[ListingRow], parcels: Parcels | None = None) -> list[list[CellValue]]:
    return [_record(row, parcels or {}) for row in rows]


def item_records(rows: Sequence[ListingRow], parcels: Parcels) -> list[list[CellValue]]:
    """One row per rights item of every report of the exported listings' parcels."""
    seen: set[ParcelKey] = set()
    records: list[list[CellValue]] = []
    for row in rows:
        parcel = _parcel_of(row, parcels)
        if parcel is None or (parcel.gush, parcel.helka) in seen:
            continue
        seen.add((parcel.gush, parcel.helka))
        for report in parcel.reports:
            for item in report.items:
                values: list[CellValue] = [
                    parcel.gush,
                    parcel.helka,
                    report.option_code,
                    report.option_label,
                    item.position,
                    item.name,
                    item.structure,
                    item.floor,
                    item.location,
                    item.value_text,
                    item.value,
                    item.unit,
                    item.qualifier,
                    item.use,
                    item.plan,
                    item.note,
                ]
                records.append([_safe(value) for value in values])
    return records


def write_csv(rows: Sequence[ListingRow], path: Path, parcels: Parcels | None = None) -> None:
    # utf-8-sig adds a BOM so Excel opens Hebrew text correctly.
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADERS)
        writer.writerows(to_records(rows, parcels))


def _fill_sheet(sheet: Worksheet, headers: list[str], records: list[list[CellValue]]) -> None:
    sheet.sheet_view.rightToLeft = True
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    link_columns = [index for index, header in enumerate(headers, 1) if header in _LINK_HEADERS]
    for record in records:
        sheet.append(record)
        for column in link_columns:
            link_cell = sheet.cell(row=sheet.max_row, column=column)
            if isinstance(link_cell.value, str) and link_cell.value.startswith("http"):
                link_cell.hyperlink = link_cell.value
                link_cell.style = "Hyperlink"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for index, header in enumerate(headers, start=1):
        width = 60 if header in _WIDE_HEADERS else 16
        sheet.column_dimensions[get_column_letter(index)].width = width


def write_xlsx(rows: Sequence[ListingRow], path: Path, parcels: Parcels | None = None) -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "listings"
    _fill_sheet(sheet, HEADERS, to_records(rows, parcels))
    if parcels:
        _fill_sheet(
            workbook.create_sheet("rights_items"), ITEM_HEADERS, item_records(rows, parcels)
        )
    workbook.save(path)


def export_listings(
    rows: Sequence[ListingRow],
    path: Path,
    export_format: ExportFormat,
    parcels: Parcels | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if export_format is ExportFormat.CSV:
        write_csv(rows, path, parcels)
    else:
        write_xlsx(rows, path, parcels)
    return path
