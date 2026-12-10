"""CSV round trip for utilized rights entered by hand.

`write_template` lists parcels with their building file link and the open-data figures for
reference; a person fills the value columns from the building file and `read_entries` loads
them back. Rows whose value columns are all empty are skipped, so a partly filled template
can be imported as is.
"""

import csv
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from ron_zilka.db.repository import ParcelKey
from ron_zilka.db.schema import ParcelRow
from ron_zilka.enrich.tlv_permits import building_file_url
from ron_zilka.export import CellValue, safe_cell
from ron_zilka.rights.models import ManualUtilized
from ron_zilka.rights.utilized import parcel_utilized

VALUE_HEADERS = [
    "main_sqm",
    "service_sqm",
    "total_sqm",
    "floors",
    "units",
    "note",
    "document_url",
]
TEMPLATE_HEADERS = [
    "gush",
    "helka",
    "street",
    "house_number",
    "building_file",
    "building_file_url",
    "auto_total_sqm",
    "auto_area_source",
    "auto_floors",
    "auto_units",
    *VALUE_HEADERS,
]
_NUMBER_FIELDS = ("main_sqm", "service_sqm", "total_sqm")
_WHOLE_FIELDS = ("floors", "units")
_TEXT_FIELDS = ("note", "document_url")


@dataclass(frozen=True)
class EntryRow:
    line: int
    gush: int
    helka: int
    manual: ManualUtilized


class EntriesError(Exception):
    """A CSV file with invalid rows; nothing from it should be stored."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("\n".join(errors))
        self.errors = errors


def _number(text: str) -> float:
    return float(text.replace(",", ""))


def _whole(text: str) -> int:
    value = _number(text)
    if value != int(value):
        raise ValueError(f"{text!r} is not a whole number")
    return int(value)


def _cell(record: dict[str, str | None], name: str) -> str:
    return (record.get(name) or "").strip()


def _parse(line: int, record: dict[str, str | None]) -> EntryRow | None:
    values: dict[str, float | int | str] = {}
    for name in _NUMBER_FIELDS:
        if text := _cell(record, name):
            values[name] = _number(text)
    for name in _WHOLE_FIELDS:
        if text := _cell(record, name):
            values[name] = _whole(text)
    for name in _TEXT_FIELDS:
        if text := _cell(record, name):
            values[name] = text
    if not values.keys() - set(_TEXT_FIELDS):
        return None
    try:
        gush, helka = _whole(_cell(record, "gush")), _whole(_cell(record, "helka"))
    except ValueError:
        gush = helka = 0
    if gush <= 0 or helka <= 0:
        raise ValueError("gush and helka must be positive whole numbers")
    return EntryRow(line, gush, helka, ManualUtilized.model_validate(values))


def validation_messages(error: ValidationError) -> str:
    """A pydantic error as one readable line."""
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or 'row'}: {item['msg']}"
        for item in error.errors()
    )


def read_entries(path: Path) -> list[EntryRow]:
    """Filled rows of a template; raises `EntriesError` listing every invalid row."""
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = {"gush", "helka"} - set(reader.fieldnames or [])
        if missing:
            raise EntriesError([f"missing column(s): {', '.join(sorted(missing))}"])
        rows: list[EntryRow] = []
        errors: list[str] = []
        seen: dict[ParcelKey, int] = {}
        for line, record in enumerate(reader, start=2):
            try:
                row = _parse(line, record)
            except ValidationError as error:
                errors.append(f"line {line}: {validation_messages(error)}")
                continue
            except ValueError as error:
                errors.append(f"line {line}: {error}")
                continue
            if row is None:
                continue
            if (first := seen.setdefault((row.gush, row.helka), line)) != line:
                errors.append(f"line {line}: {row.gush}/{row.helka} already on line {first}")
                continue
            rows.append(row)
    if errors:
        raise EntriesError(errors)
    return rows


def _template_record(key: ParcelKey, parcel: ParcelRow | None) -> list[CellValue]:
    gush, helka = key
    record: dict[str, CellValue] = {
        "gush": gush,
        "helka": helka,
        "building_file_url": building_file_url(gush, helka),
    }
    if parcel is not None:
        auto = parcel_utilized(parcel, include_manual=False)
        record |= {
            "street": safe_cell(parcel.street),
            "house_number": safe_cell(parcel.house_number),
            "building_file": parcel.building_file,
            "auto_total_sqm": auto.total_sqm,
            "auto_area_source": auto.area_source,
            "auto_floors": auto.floors,
            "auto_units": auto.units,
        }
        if entry := parcel.utilized_entry:
            record |= {name: getattr(entry, name) for name in VALUE_HEADERS}
    return [record.get(header) for header in TEMPLATE_HEADERS]


def write_template(
    path: Path, keys: Sequence[ParcelKey], parcels: Mapping[ParcelKey, ParcelRow]
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig adds a BOM so Excel opens Hebrew text correctly.
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(TEMPLATE_HEADERS)
        writer.writerows(_template_record(key, parcels.get(key)) for key in keys)
    return path
