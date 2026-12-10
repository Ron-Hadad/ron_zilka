"""Utilized building rights: what stands on a parcel today, merged from several sources.

Each figure keeps its source. A person's entry (read from the building file) wins over the
permit layer, which wins over the GIS buildings layer. Main and service area are only known
from a person's entry; open data gives a total at best.

While a new building is only requested or permitted, the figures describe the building it
replaces, because that is what still stands. Once it is completed, the GIS may still show the
old building; such GIS figures are left out rather than reported as current.
"""

from typing import TYPE_CHECKING

from ron_zilka.rights.models import (
    ManualUtilized,
    NewBuildingStatus,
    ParcelContext,
    UtilizedRights,
    UtilizedSource,
)

if TYPE_CHECKING:
    from ron_zilka.db.schema import ParcelRow

_PENDING = frozenset({NewBuildingStatus.REQUESTED, NewBuildingStatus.PERMITTED})
# Demolition and GIS areas further apart than this ratio likely describe different buildings
# (a request spanning several parcels, or demolishing only part of what stands).
_AREA_MISMATCH = 2.0


def _gis_is_outdated(context: ParcelContext) -> bool:
    if context.new_building_status is not NewBuildingStatus.COMPLETED:
        return False
    built_before = bool(
        context.new_building_on
        and context.existing_year_built
        and context.existing_year_built < context.new_building_on.year
    )
    # The two count floors differently (a setback roof floor, a residential ground floor), so
    # only a gap of two floors or more means the GIS shows another building.
    too_low = bool(
        context.new_building_floors
        and context.existing_max_floors
        and context.existing_max_floors + 1 < context.new_building_floors
    )
    return built_before or too_low


def _area_mismatch_note(context: ParcelContext) -> str | None:
    demolished, estimate = context.demolished_sqm, context.existing_built_sqm
    if not demolished or not estimate:
        return None
    if 1 / _AREA_MISMATCH <= demolished / estimate <= _AREA_MISMATCH:
        return None
    return (
        f"the request demolishes {demolished:,.0f} m² but the GIS estimates {estimate:,.0f} m²; "
        "it may cover several parcels or part of the building, check the building file"
    )


def _new_building_note(context: ParcelContext) -> str | None:
    if context.new_building_status is None:
        return None
    details = [
        f"{context.new_building_units} units" if context.new_building_units else None,
        f"{context.new_building_floors} residential floors"
        if context.new_building_floors
        else None,
    ]
    when = f" on {context.new_building_on:%d/%m/%Y}" if context.new_building_on else ""
    number = f" {context.new_building_permit}" if context.new_building_permit else ""
    shown = ", ".join(detail for detail in details if detail)
    note = f"New building {context.new_building_status}{when} (permit/request{number})"
    note += f": {shown}" if shown else ""
    if context.new_building_status in _PENDING:
        note += "; the figures describe the building it replaces"
    return note


def summarize_utilized(
    context: ParcelContext,
    manual: ManualUtilized | None = None,
    *,
    lot_area_sqm: float | None = None,
) -> UtilizedRights:
    status = context.new_building_status
    pending = status in _PENDING
    completed = status is NewBuildingStatus.COMPLETED
    outdated = _gis_is_outdated(context)
    notes = [note for note in (_new_building_note(context),) if note]
    if outdated:
        notes.append("the GIS still shows the building from before the new one; it is left out")

    main = service = total = None
    area_source = None
    if manual is not None and any(
        value is not None for value in (manual.main_sqm, manual.service_sqm, manual.total_sqm)
    ):
        main, service, total = manual.main_sqm, manual.service_sqm, manual.area_sqm
        area_source = UtilizedSource.MANUAL
    elif pending and context.demolished_sqm:
        total, area_source = context.demolished_sqm, UtilizedSource.PERMIT_DEMOLITION
        if mismatch := _area_mismatch_note(context):
            notes.append(mismatch)
    elif context.existing_built_sqm and not outdated:
        total, area_source = context.existing_built_sqm, UtilizedSource.GIS_ESTIMATE

    floors, floors_source = None, None
    if manual is not None and manual.floors is not None:
        floors, floors_source = manual.floors, UtilizedSource.MANUAL
    elif context.existing_max_floors and not outdated:
        floors, floors_source = context.existing_max_floors, UtilizedSource.GIS
    elif completed and context.new_building_floors:
        floors, floors_source = context.new_building_floors, UtilizedSource.PERMIT
        notes.append("floors are the permit's residential floors only")
    elif pending and context.demolished_floors:
        floors, floors_source = context.demolished_floors, UtilizedSource.PERMIT

    units, units_source = None, None
    if manual is not None and manual.units is not None:
        units, units_source = manual.units, UtilizedSource.MANUAL
    elif completed and context.new_building_units:
        units, units_source = context.new_building_units, UtilizedSource.PERMIT

    per_dunam = (
        round(units / (lot_area_sqm / 1000), 1)
        if units is not None and lot_area_sqm and lot_area_sqm > 0
        else None
    )
    if manual is not None and manual.note:
        notes.append(manual.note)
    return UtilizedRights(
        main_sqm=main,
        service_sqm=service,
        total_sqm=total,
        area_source=area_source,
        floors=floors,
        floors_source=floors_source,
        units=units,
        units_source=units_source,
        units_per_dunam=per_dunam,
        notes=notes,
    )


def parcel_utilized(parcel: "ParcelRow", *, include_manual: bool = True) -> UtilizedRights:
    """Utilized rights of a stored parcel, from its GIS context and any manual entry."""
    entry = parcel.utilized_entry if include_manual else None
    return summarize_utilized(
        ParcelContext.model_validate(parcel, from_attributes=True),
        ManualUtilized.model_validate(entry, from_attributes=True) if entry else None,
        lot_area_sqm=parcel.rights_area_sqm or parcel.lot_area_sqm or parcel.registered_area_sqm,
    )
