"""Estimated floor area and unit count for parcels under volumetric plans.

The parcel polygon's edges are classified as front (facing a street centreline), rear
(roughly parallel to the front, on the far side) or side. Each floor's footprint is the
parcel minus a strip along every edge as deep as that edge's setback. The result is an
estimate and is always stored with its assumptions and a confidence level.
"""

import itertools
import math
from dataclasses import dataclass, field
from enum import StrEnum

from shapely import LineString, MultiPolygon, Point, Polygon, unary_union
from shapely.geometry.base import BaseGeometry

from ron_zilka.rights.models import RightsModel, RightsSummary
from ron_zilka.rights.volumetric_rules import VolumetricRules, rules_for

DEFAULT_ROAD_WIDTH_M = 12.0
FRONT_DISTANCE_TOLERANCE_M = 5.0
PARALLEL_TOLERANCE_DEG = 30.0
CORNER_MIN_ANGLE_DEG = 45.0
SIMPLIFY_TOLERANCE_M = 0.3
AREA_MISMATCH_SHARE = 0.05

FLAG_RULES_MISSING = "volumetric_rules_missing"
FLAG_GEOMETRY_MISSING = "parcel_geometry_missing"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class EdgeKind(StrEnum):
    FRONT = "front"
    SIDE = "side"
    REAR = "rear"


@dataclass(frozen=True)
class Edge:
    line: LineString
    kind: EdgeKind
    main_front: bool = False

    @property
    def angle(self) -> float:
        (x0, y0), (x1, y1) = self.line.coords[0], self.line.coords[-1]
        return math.degrees(math.atan2(y1 - y0, x1 - x0)) % 180


@dataclass(frozen=True)
class VolumetricInput:
    parcel: Polygon | MultiPolygon
    streets: list[LineString]
    max_floors: int
    front_line_m: float | None = None
    side_line_m: float | None = None
    rear_line_m: float | None = None
    road_width_m: float | None = None
    lot_area_sqm: float | None = None
    density_factor_sqm: float | None = None


@dataclass(frozen=True)
class VolumetricEstimate:
    total_sqm: float
    units: int
    coverage_sqm: float
    ground_sqm: float
    roof_sqm: float
    typical_floors: int
    corner: bool
    confidence: Confidence
    density_factor_sqm: float
    assumptions: list[str] = field(default_factory=list)


def _angle_between(a: float, b: float) -> float:
    diff = abs(a - b) % 180
    return min(diff, 180 - diff)


def _line_angle_near(line: LineString, point: Point) -> float:
    position = line.project(point)
    start = line.interpolate(max(position - 1.0, 0.0))
    end = line.interpolate(min(position + 1.0, line.length))
    return math.degrees(math.atan2(end.y - start.y, end.x - start.x)) % 180


def _main_polygon(parcel: Polygon | MultiPolygon) -> Polygon:
    if isinstance(parcel, Polygon):
        return parcel
    return max(parcel.geoms, key=lambda polygon: polygon.area)


def _edges(polygon: Polygon) -> list[LineString]:
    simplified = polygon.simplify(SIMPLIFY_TOLERANCE_M)
    ring = simplified if isinstance(simplified, Polygon) and not simplified.is_empty else polygon
    return [
        LineString([start, end])
        for start, end in itertools.pairwise(ring.exterior.coords)
        if Point(start).distance(Point(end)) > 0.01
    ]


@dataclass(frozen=True)
class EdgeClassification:
    edges: list[Edge]
    corner: bool
    fallback: bool
    assumptions: list[str]


def classify_edges(
    polygon: Polygon, streets: list[LineString], road_width_m: float | None
) -> EdgeClassification:
    """Front edges run along a street centreline at about half the road width from it."""
    lines = _edges(polygon)
    assumptions: list[str] = []
    threshold = max(road_width_m or 0.0, DEFAULT_ROAD_WIDTH_M) / 2 + FRONT_DISTANCE_TOLERANCE_M
    fronts: list[int] = []
    distances: list[float] = []
    for index, line in enumerate(lines):
        midpoint = line.interpolate(0.5, normalized=True)
        if not streets:
            distances.append(math.inf)
            continue
        street = min(streets, key=lambda s: s.distance(midpoint))
        distance = street.distance(midpoint)
        distances.append(distance)
        edge_angle = Edge(line, EdgeKind.SIDE).angle
        if distance <= threshold and (
            _angle_between(edge_angle, _line_angle_near(street, midpoint)) <= PARALLEL_TOLERANCE_DEG
        ):
            fronts.append(index)
    fallback = not fronts
    if fallback:
        if streets:
            fronts = [min(range(len(lines)), key=lambda i: distances[i])]
            assumptions.append("no edge runs along a street; the edge nearest a street is front")
        else:
            fronts = [max(range(len(lines)), key=lambda i: lines[i].length)]
            assumptions.append("no street centrelines; the longest edge is assumed to be front")

    main = max(fronts, key=lambda i: lines[i].length)
    main_angle = Edge(lines[main], EdgeKind.FRONT).angle
    corner = any(
        _angle_between(Edge(lines[i], EdgeKind.FRONT).angle, main_angle) > CORNER_MIN_ANGLE_DEG
        for i in fronts
    )
    centroid_distance = lines[main].distance(polygon.centroid)
    edges: list[Edge] = []
    for index, line in enumerate(lines):
        if index in fronts:
            edges.append(Edge(line, EdgeKind.FRONT, main_front=index == main))
            continue
        parallel = _angle_between(Edge(line, EdgeKind.SIDE).angle, main_angle) <= (
            PARALLEL_TOLERANCE_DEG
        )
        far = lines[main].distance(line.interpolate(0.5, normalized=True)) > centroid_distance
        kind = EdgeKind.REAR if parallel and far and not corner else EdgeKind.SIDE
        edges.append(Edge(line, kind))
    if corner:
        assumptions.append("corner lot: two street fronts, no rear setback")
    return EdgeClassification(edges, corner, fallback, assumptions)


def _inset(polygon: Polygon, setbacks: list[tuple[LineString, float]]) -> BaseGeometry:
    strips = [
        line.buffer(depth, cap_style="flat", join_style="mitre")
        for line, depth in setbacks
        if depth > 0
    ]
    return polygon.difference(unary_union(strips)) if strips else polygon


def _round_half_up(value: float) -> int:
    return math.floor(value + 0.5)


def estimate(data: VolumetricInput, rules: VolumetricRules) -> VolumetricEstimate:
    polygon = _main_polygon(data.parcel)
    classified = classify_edges(polygon, data.streets, data.road_width_m)
    edges, corner = classified.edges, classified.corner
    assumptions = list(classified.assumptions)
    confidence = Confidence.LOW if classified.fallback else Confidence.HIGH

    def downgrade() -> None:
        nonlocal confidence
        if confidence is Confidence.HIGH:
            confidence = Confidence.MEDIUM

    def line_or_default(value: float | None, default: float, name: str) -> float:
        if value is not None:
            return value
        assumptions.append(f"{name} line not on the sheet; using the plan default {default:g} m")
        downgrade()
        return default

    front = line_or_default(data.front_line_m, rules.default_front_line_m, "front")
    side = line_or_default(data.side_line_m, rules.default_side_line_m, "side")
    rear = line_or_default(data.rear_line_m, rules.default_rear_line_m, "rear")
    depth = {EdgeKind.FRONT: front, EdgeKind.SIDE: side, EdgeKind.REAR: rear}

    lot_area = data.lot_area_sqm or polygon.area
    if data.lot_area_sqm and abs(polygon.area - data.lot_area_sqm) > (
        AREA_MISMATCH_SHARE * data.lot_area_sqm
    ):
        assumptions.append(
            f"GIS parcel area {polygon.area:.0f} m² differs from the sheet's {data.lot_area_sqm:g}"
        )
        confidence = Confidence.LOW
    if isinstance(data.parcel, MultiPolygon) or corner:
        downgrade()

    coverage = _inset(polygon, [(edge.line, depth[edge.kind]) for edge in edges]).area
    if lot_area >= rules.coverage_cap_min_lot_sqm:
        cap = rules.coverage_cap_share * lot_area
        if coverage > cap:
            assumptions.append(f"coverage capped at {rules.coverage_cap_share:.0%} of the lot")
            coverage = cap

    ground = _inset(
        polygon,
        [
            (
                edge.line,
                depth[edge.kind]
                + (rules.ground_floor_front_strip_m if edge.kind is EdgeKind.FRONT else 0.0),
            )
            for edge in edges
        ],
    ).area

    low_rise = data.max_floors <= rules.low_rise_max_floors
    main_extra = rules.low_rise_roof_front_setback_m if low_rise else rules.roof_front_setback_m
    other_extra = (
        rules.low_rise_roof_second_front_setback_m
        if low_rise
        else rules.roof_second_front_setback_m
    )

    def roof_extra(edge: Edge) -> float:
        if edge.kind is EdgeKind.FRONT:
            return main_extra if edge.main_front or not corner else other_extra
        if edge.kind is EdgeKind.REAR and not low_rise:
            return rules.roof_rear_setback_m
        return 0.0

    roof = _inset(
        polygon, [(edge.line, depth[edge.kind] + roof_extra(edge)) for edge in edges]
    ).area

    ground, roof = min(ground, coverage), min(roof, coverage)
    typical_floors = max(data.max_floors - 1, 0)
    total = coverage * typical_floors + ground + roof * rules.roof_floors
    assumptions.append(
        f"{typical_floors} typical floors of {coverage:.0f} m², ground floor {ground:.0f} m², "
        f"{rules.roof_floors} partial roof floor of {roof:.0f} m²"
    )

    density = data.density_factor_sqm
    if density is None:
        density = rules.density_factor_sqm
        assumptions.append(f"density factor {density:g} m²/unit (plan default)")
        downgrade()
    else:
        assumptions.append(f"density factor {density:g} m²/unit (from the sheet)")

    return VolumetricEstimate(
        total_sqm=round(total, 1),
        units=_round_half_up(total / density),
        coverage_sqm=round(coverage, 1),
        ground_sqm=round(ground, 1),
        roof_sqm=round(roof, 1),
        typical_floors=typical_floors,
        corner=corner,
        confidence=confidence,
        density_factor_sqm=density,
        assumptions=assumptions,
    )


def with_volumetric_estimate(
    summary: RightsSummary,
    *,
    parcel: Polygon | MultiPolygon | None,
    streets: list[LineString],
    front_line_m: float | None,
    road_width_m: float | None,
    lot_area_sqm: float | None,
) -> RightsSummary:
    """The summary with an estimated area and unit count when the plan is volumetric."""
    if summary.rights_model is not RightsModel.VOLUMETRIC or summary.total_area_sqm is not None:
        return summary
    rules = rules_for(summary.rights_plan)
    if rules is None or summary.max_floors is None:
        return summary.model_copy(update={"flags": [*summary.flags, FLAG_RULES_MISSING]})
    if parcel is None:
        return summary.model_copy(update={"flags": [*summary.flags, FLAG_GEOMETRY_MISSING]})
    result = estimate(
        VolumetricInput(
            parcel=parcel,
            streets=streets,
            max_floors=summary.max_floors,
            front_line_m=front_line_m,
            side_line_m=summary.side_line_m,
            rear_line_m=summary.rear_line_m,
            road_width_m=road_width_m,
            lot_area_sqm=lot_area_sqm,
            density_factor_sqm=summary.density_factor_sqm,
        ),
        rules,
    )
    area = lot_area_sqm or parcel.area
    return summary.model_copy(
        update={
            "total_area_sqm": result.total_sqm,
            "total_area_pct": round(result.total_sqm / area * 100, 1) if area else None,
            "max_units": summary.max_units or result.units,
            "area_is_estimate": True,
            "estimate_method": f"volumetric:{rules.plan}",
            "estimate_confidence": result.confidence.value,
            "density_factor_sqm": result.density_factor_sqm,
            "assumptions": result.assumptions,
        }
    )
