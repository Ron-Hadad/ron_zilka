import json

import pytest
from shapely import LineString, Polygon, box

from ron_zilka.enrich.tlv_parcel_context import esri_lines, esri_polygon
from ron_zilka.rights.models import RightsModel, RightsSummary
from ron_zilka.rights.volumetric import (
    FLAG_GEOMETRY_MISSING,
    FLAG_RULES_MISSING,
    Confidence,
    EdgeKind,
    VolumetricInput,
    classify_edges,
    estimate,
    with_volumetric_estimate,
)
from ron_zilka.rights.volumetric_rules import RULES

from support import FIXTURES

ROVA_4 = RULES["3729א"]
# A 20 m wide, 30 m deep lot whose 20 m side faces a street centreline 8 m away.
LOT = box(0, 0, 20, 30)
STREET = LineString([(-50, 38), (70, 38)])
SIDE_STREET = LineString([(28, -50), (28, 80)])


def lot_input(**overrides: object) -> VolumetricInput:
    values: dict[str, object] = {
        "parcel": LOT,
        "streets": [STREET],
        "max_floors": 6,
        "front_line_m": 4.0,
        "side_line_m": 3.0,
        "rear_line_m": 5.0,
        "road_width_m": 12.0,
        "lot_area_sqm": 600.0,
        "density_factor_sqm": 90.0,
    }
    values.update(overrides)
    return VolumetricInput(**values)  # type: ignore[arg-type]


def test_classifies_front_side_and_rear() -> None:
    result = classify_edges(LOT, [STREET], 12.0)
    kinds = sorted((edge.kind.value, round(edge.line.length)) for edge in result.edges)
    assert kinds == [("front", 20), ("rear", 20), ("side", 30), ("side", 30)]
    assert not result.corner and not result.fallback


def test_rectangular_lot() -> None:
    result = estimate(lot_input(), ROVA_4)
    # Coverage 14 x 21, ground floor 14 x 18 (3 m front strip),
    # roof 14 x 16 (3 m more at the front, 2 m at the rear).
    assert (result.coverage_sqm, result.ground_sqm, result.roof_sqm) == (294.0, 252.0, 224.0)
    assert result.typical_floors == 5
    assert result.total_sqm == 294 * 5 + 252 + 224
    assert result.units == 22  # 1946 / 90 = 21.6, halves round up
    assert result.confidence is Confidence.HIGH


def test_units_round_half_up() -> None:
    result = estimate(lot_input(density_factor_sqm=1946 / 21.5), ROVA_4)
    assert result.units == 22


def test_corner_lot_has_no_rear() -> None:
    result = classify_edges(LOT, [STREET, SIDE_STREET], 12.0)
    assert result.corner
    assert EdgeKind.REAR not in {edge.kind for edge in result.edges}
    corner = estimate(lot_input(streets=[STREET, SIDE_STREET]), ROVA_4)
    assert corner.confidence is Confidence.MEDIUM
    assert corner.coverage_sqm == (20 - 4 - 3) * (30 - 4 - 3)


def test_coverage_cap_on_large_lots() -> None:
    big = box(0, 0, 40, 40)
    result = estimate(
        lot_input(parcel=big, lot_area_sqm=1600.0, streets=[LineString([(-50, 48), (90, 48)])]),
        ROVA_4,
    )
    assert result.coverage_sqm == 800.0
    assert any("capped" in text for text in result.assumptions)


def test_defaults_and_missing_streets_lower_confidence() -> None:
    defaults = estimate(lot_input(side_line_m=None, density_factor_sqm=None), ROVA_4)
    assert defaults.confidence is Confidence.MEDIUM
    assert defaults.density_factor_sqm == ROVA_4.density_factor_sqm
    no_streets = estimate(lot_input(streets=[]), ROVA_4)
    assert no_streets.confidence is Confidence.LOW


def test_low_rise_roof_setback() -> None:
    result = estimate(lot_input(max_floors=4), ROVA_4)
    assert result.roof_sqm == 14 * (30 - 9 - 2)


def test_matches_published_estimate_for_6213_460() -> None:
    """Pinkas 4: an independent estimate gives ~3,018 m² and 34 units above ground."""
    data = json.loads((FIXTURES / "tlv_rights" / "context_6213_460.json").read_text("utf-8"))
    parcel = esri_polygon(data["tlv:ctx:6213:460:parcel"]["features"][0]["geometry"])
    assert isinstance(parcel, Polygon)
    streets = [
        line
        for feature in data["tlv:ctx:6213:460:streets"]["features"]
        for line in esri_lines(feature["geometry"])
    ]
    # Values from the parcel's rights sheet (6213_460_opt1.pdf).
    result = estimate(
        VolumetricInput(
            parcel=parcel,
            streets=streets,
            max_floors=8,
            front_line_m=6.0,
            side_line_m=3.0,
            rear_line_m=5.0,
            road_width_m=28.0,
            lot_area_sqm=727.0,
            density_factor_sqm=90.0,
        ),
        ROVA_4,
    )
    assert result.total_sqm == pytest.approx(3018, rel=0.10)
    assert abs(result.units - 34) <= 3
    assert result.confidence is Confidence.HIGH


def volumetric_summary(**overrides: object) -> RightsSummary:
    values: dict[str, object] = {
        "rights_model": RightsModel.VOLUMETRIC,
        "rights_plan": "3729א",
        "max_floors": 6,
        "side_line_m": 3.0,
        "rear_line_m": 5.0,
        "density_factor_sqm": 90.0,
    }
    values.update(overrides)
    return RightsSummary.model_validate(values)


def test_with_volumetric_estimate_fills_area_and_units() -> None:
    summary = with_volumetric_estimate(
        volumetric_summary(),
        parcel=LOT,
        streets=[STREET],
        front_line_m=4.0,
        road_width_m=12.0,
        lot_area_sqm=600.0,
    )
    assert summary.area_is_estimate
    assert summary.total_area_sqm == 1946.0
    assert summary.total_area_pct == pytest.approx(324.3, abs=0.1)
    assert summary.max_units == 22
    assert summary.estimate_method == "volumetric:3729א"
    assert summary.estimate_confidence == "high"
    assert summary.assumptions


def test_with_volumetric_estimate_flags_what_is_missing() -> None:
    no_rules = with_volumetric_estimate(
        volumetric_summary(rights_plan="3616א"),
        parcel=LOT,
        streets=[STREET],
        front_line_m=4.0,
        road_width_m=12.0,
        lot_area_sqm=600.0,
    )
    assert no_rules.flags == [FLAG_RULES_MISSING]
    assert no_rules.total_area_sqm is None
    no_geometry = with_volumetric_estimate(
        volumetric_summary(),
        parcel=None,
        streets=[],
        front_line_m=4.0,
        road_width_m=12.0,
        lot_area_sqm=600.0,
    )
    assert no_geometry.flags == [FLAG_GEOMETRY_MISSING]
    percent = RightsSummary(rights_model=RightsModel.PERCENT, total_area_sqm=100.0)
    assert (
        with_volumetric_estimate(
            percent, parcel=LOT, streets=[], front_line_m=None, road_width_m=None, lot_area_sqm=None
        )
        is percent
    )
