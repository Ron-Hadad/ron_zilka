from datetime import date

import pytest
from pydantic import ValidationError

from ron_zilka.rights.models import (
    ManualUtilized,
    NewBuildingStatus,
    ParcelContext,
    UtilizedSource,
)
from ron_zilka.rights.utilized import summarize_utilized

OLD_BUILDING = ParcelContext(
    existing_buildings=1, existing_max_floors=3, existing_year_built=1955, existing_built_sqm=600
)


def with_new_building(status: NewBuildingStatus, **fields: object) -> ParcelContext:
    return OLD_BUILDING.model_copy(
        update={
            "new_building_status": status,
            "new_building_on": date(2022, 3, 1),
            "new_building_permit": "123",
            "new_building_units": 29,
            "new_building_floors": 10,
            "demolished_floors": 4,
            "demolished_sqm": 1239.9,
        }
        | fields
    )


def test_gis_only() -> None:
    utilized = summarize_utilized(OLD_BUILDING, lot_area_sqm=500)
    assert (utilized.total_sqm, utilized.area_source) == (600, UtilizedSource.GIS_ESTIMATE)
    assert (utilized.floors, utilized.floors_source) == (3, UtilizedSource.GIS)
    assert utilized.main_sqm is utilized.service_sqm is utilized.units is None
    assert utilized.units_per_dunam is None
    assert utilized.notes == []


@pytest.mark.parametrize("status", [NewBuildingStatus.REQUESTED, NewBuildingStatus.PERMITTED])
def test_pending_new_building_describes_the_standing_one(status: NewBuildingStatus) -> None:
    utilized = summarize_utilized(with_new_building(status))
    assert (utilized.total_sqm, utilized.area_source) == (
        1239.9,
        UtilizedSource.PERMIT_DEMOLITION,
    )
    assert (utilized.floors, utilized.floors_source) == (3, UtilizedSource.GIS)
    assert utilized.units is None
    assert f"New building {status} on 01/03/2022" in utilized.notes[0]
    assert "29 units, 10 residential floors" in utilized.notes[0]
    assert "describe the building it replaces" in utilized.notes[0]


def test_demolition_far_from_the_gis_estimate_is_flagged() -> None:
    close = summarize_utilized(
        with_new_building(NewBuildingStatus.REQUESTED, existing_built_sqm=1000)
    )
    assert not any("check the building file" in note for note in close.notes)
    far = summarize_utilized(with_new_building(NewBuildingStatus.REQUESTED, demolished_sqm=250))
    assert (far.total_sqm, far.area_source) == (250, UtilizedSource.PERMIT_DEMOLITION)
    assert "the request demolishes 250 m² but the GIS estimates 600 m²" in far.notes[-1]


def test_pending_without_gis_floors_uses_demolished_floors() -> None:
    context = with_new_building(NewBuildingStatus.PERMITTED, existing_max_floors=None)
    utilized = summarize_utilized(context)
    assert (utilized.floors, utilized.floors_source) == (4, UtilizedSource.PERMIT)


def test_completed_building_with_outdated_gis() -> None:
    utilized = summarize_utilized(with_new_building(NewBuildingStatus.COMPLETED), lot_area_sqm=725)
    assert utilized.total_sqm is None and utilized.area_source is None
    assert (utilized.floors, utilized.floors_source) == (10, UtilizedSource.PERMIT)
    assert (utilized.units, utilized.units_source) == (29, UtilizedSource.PERMIT)
    assert utilized.units_per_dunam == 40.0
    assert any("GIS still shows" in note for note in utilized.notes)
    assert any("residential floors only" in note for note in utilized.notes)


def test_completed_building_taller_than_the_gis_without_a_year() -> None:
    context = with_new_building(NewBuildingStatus.COMPLETED, existing_year_built=None)
    utilized = summarize_utilized(context)
    assert utilized.area_source is None
    assert (utilized.floors, utilized.floors_source) == (10, UtilizedSource.PERMIT)


def test_completed_building_already_in_gis() -> None:
    context = with_new_building(
        NewBuildingStatus.COMPLETED, existing_year_built=2024, existing_max_floors=9
    )
    utilized = summarize_utilized(context)
    assert (utilized.total_sqm, utilized.area_source) == (600, UtilizedSource.GIS_ESTIMATE)
    assert (utilized.floors, utilized.floors_source) == (9, UtilizedSource.GIS)
    assert (utilized.units, utilized.units_source) == (29, UtilizedSource.PERMIT)


def test_manual_entry_wins() -> None:
    manual = ManualUtilized(main_sqm=480, service_sqm=95.5, floors=4, units=8, note="היתר 1965")
    utilized = summarize_utilized(
        with_new_building(NewBuildingStatus.PERMITTED), manual, lot_area_sqm=500
    )
    assert (utilized.main_sqm, utilized.service_sqm, utilized.total_sqm) == (480, 95.5, 575.5)
    assert utilized.area_source is UtilizedSource.MANUAL
    assert (utilized.floors, utilized.floors_source) == (4, UtilizedSource.MANUAL)
    assert (utilized.units, utilized.units_source) == (8, UtilizedSource.MANUAL)
    assert utilized.units_per_dunam == 16.0
    assert utilized.notes[-1] == "היתר 1965"


def test_partial_manual_entry_keeps_other_sources() -> None:
    utilized = summarize_utilized(OLD_BUILDING, ManualUtilized(units=6))
    assert (utilized.units, utilized.units_source) == (6, UtilizedSource.MANUAL)
    assert utilized.area_source is UtilizedSource.GIS_ESTIMATE
    main_only = summarize_utilized(OLD_BUILDING, ManualUtilized(main_sqm=400))
    assert (main_only.main_sqm, main_only.total_sqm) == (400, None)
    assert main_only.area_source is UtilizedSource.MANUAL


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({}, "at least one"),
        ({"note": "only a note"}, "at least one"),
        ({"main_sqm": 500, "service_sqm": 100, "total_sqm": 550}, "more than the total"),
        ({"main_sqm": -5}, "greater than 0"),
        ({"floors": 0}, "greater than 0"),
    ],
)
def test_manual_entry_validation(fields: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ManualUtilized.model_validate(fields)


def test_manual_total_tolerates_rounding() -> None:
    entry = ManualUtilized(main_sqm=500.4, service_sqm=100.4, total_sqm=600)
    assert entry.area_sqm == 600
