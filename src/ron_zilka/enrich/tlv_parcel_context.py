"""Parcel shape and what stands on it today, from the Tel Aviv-Yafo municipal GIS.

All geometry is requested in Israeli TM Grid (EPSG:2039) so areas and distances are metres.
Layers are queried by the parcel's bounding box and filtered locally by real overlap, which
keeps URLs short and drops neighbours that merely touch the parcel boundary.
"""

import json
from typing import Any

import httpx
from shapely import MultiLineString, MultiPolygon, Point, Polygon, from_wkt
from shapely.geometry import LinearRing, LineString
from shapely.geometry.base import BaseGeometry

from ron_zilka.enrich.tlv_gis import BASE_URL, PARCEL_LAYER, GisError, JsonCache, query_layer
from ron_zilka.enrich.tlv_permits import epoch_date, latest_building_file, latest_new_building
from ron_zilka.log import get_logger
from ron_zilka.rights.models import ParcelContext

ITM_WKID = "2039"
STREET_LAYER = 507
BUILDING_LAYER = 513
PERMIT_LAYER = 772
PRESERVATION_LAYER = 682
WHITE_CITY_LAYER = 671
TAMA38_LAYER = 801

STREET_SEARCH_MARGIN_M = 40.0
MIN_OVERLAP_SHARE = 0.5
MIN_PRESERVATION_OVERLAP_SQM = 1.0

log = get_logger(__name__)

Feature = dict[str, Any]


def esri_polygon(geometry: dict[str, Any] | None) -> Polygon | MultiPolygon | None:
    """An Esri JSON polygon: clockwise rings are shells, counter-clockwise rings are holes."""
    rings = [LinearRing(ring) for ring in (geometry or {}).get("rings", []) if len(ring) >= 4]
    shells = [ring for ring in rings if not ring.is_ccw]
    holes = [ring for ring in rings if ring.is_ccw]
    polygons = []
    for shell in shells:
        shell_polygon = Polygon(shell)
        inner = [hole for hole in holes if shell_polygon.contains(Polygon(hole))]
        polygons.append(Polygon(shell, inner))
    if not polygons:
        return None
    result = polygons[0] if len(polygons) == 1 else MultiPolygon(polygons)
    if result.is_valid:
        return result
    repaired = result.buffer(0)
    return repaired if isinstance(repaired, Polygon | MultiPolygon) else None


def esri_lines(geometry: dict[str, Any] | None) -> list[LineString]:
    return [LineString(path) for path in (geometry or {}).get("paths", []) if len(path) >= 2]


def _envelope(shape: BaseGeometry, margin: float = 0.0) -> str:
    min_x, min_y, max_x, max_y = shape.bounds
    return f"{min_x - margin},{min_y - margin},{max_x + margin},{max_y + margin}"


def _overlap_share(feature_shape: BaseGeometry | None, parcel: BaseGeometry) -> float:
    if feature_shape is None or feature_shape.area <= 0:
        return 0.0
    return float(feature_shape.intersection(parcel).area / feature_shape.area)


def _int(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and value > 0 else None


class TelAvivParcelContext:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        cache: JsonCache | None = None,
        base_url: str = BASE_URL,
    ) -> None:
        self._client = client
        self._cache = cache
        self._base_url = base_url

    async def _features(
        self, layer: int, cache_key: str, params: dict[str, str], *, fresh: bool
    ) -> list[Feature]:
        if self._cache and not fresh and (cached := self._cache.get(cache_key)) is not None:
            return list(cached.get("features", []))
        features = await query_layer(self._client, self._base_url, layer, params)
        if self._cache:
            self._cache.put(cache_key, {"features": features})
        return features

    async def _in_box(
        self, layer: int, key: str, box: str, *, geometry: bool, fresh: bool
    ) -> list[Feature]:
        return await self._features(
            layer,
            key,
            {
                "geometry": box,
                "geometryType": "esriGeometryEnvelope",
                "inSR": ITM_WKID,
                "outSR": ITM_WKID,
                "spatialRel": "esriSpatialRelIntersects",
                "outFields": "*",
                "returnGeometry": "true" if geometry else "false",
            },
            fresh=fresh,
        )

    async def _at_point(self, layer: int, key: str, point: Point, *, fresh: bool) -> list[Feature]:
        return await self._features(
            layer,
            key,
            {
                "geometry": json.dumps({"x": point.x, "y": point.y}),
                "geometryType": "esriGeometryPoint",
                "inSR": ITM_WKID,
                "spatialRel": "esriSpatialRelIntersects",
                "outFields": "*",
                "returnGeometry": "false",
            },
            fresh=fresh,
        )

    async def fetch(self, gush: int, helka: int, *, fresh: bool = False) -> ParcelContext | None:
        """Context for one parcel; None when the parcel is not in the GIS."""
        try:
            return await self._fetch(gush, helka, fresh=fresh)
        except (httpx.HTTPError, GisError, ValueError) as error:
            log.warning("tlv_context.failed", gush=gush, helka=helka, error=str(error))
            return None

    async def _fetch(self, gush: int, helka: int, *, fresh: bool) -> ParcelContext | None:
        prefix = f"tlv:ctx:{gush}:{helka}"
        parcels = await self._features(
            PARCEL_LAYER,
            f"{prefix}:parcel",
            {
                "where": f"ms_gush = {int(gush)} AND ms_chelka = {int(helka)}",
                "outFields": "ms_gush,ms_chelka,ms_shetach_rashum",
                "returnGeometry": "true",
                "outSR": ITM_WKID,
            },
            fresh=fresh,
        )
        parcel_feature = next((f for f in parcels if f.get("geometry")), None)
        parcel = esri_polygon(parcel_feature["geometry"]) if parcel_feature else None
        if parcel_feature is None or parcel is None:
            return None
        box = _envelope(parcel)
        streets = await self._in_box(
            STREET_LAYER,
            f"{prefix}:streets",
            _envelope(parcel, STREET_SEARCH_MARGIN_M),
            geometry=True,
            fresh=fresh,
        )
        buildings = await self._in_box(
            BUILDING_LAYER, f"{prefix}:buildings", box, geometry=True, fresh=fresh
        )
        permits = await self._in_box(
            PERMIT_LAYER, f"{prefix}:permits", box, geometry=True, fresh=fresh
        )
        preservation = await self._in_box(
            PRESERVATION_LAYER, f"{prefix}:preservation", box, geometry=True, fresh=fresh
        )
        inside = parcel.representative_point()
        white_city = await self._at_point(
            WHITE_CITY_LAYER, f"{prefix}:white_city", inside, fresh=fresh
        )
        tama38 = await self._at_point(TAMA38_LAYER, f"{prefix}:tama38", inside, fresh=fresh)
        return build_context(
            parcel,
            registered_area=parcel_feature.get("attributes", {}).get("ms_shetach_rashum"),
            streets=streets,
            buildings=buildings,
            permits=permits,
            preservation=preservation,
            white_city=white_city,
            tama38=tama38,
        )


def build_context(
    parcel: Polygon | MultiPolygon,
    *,
    registered_area: Any,
    streets: list[Feature],
    buildings: list[Feature],
    permits: list[Feature],
    preservation: list[Feature],
    white_city: list[Feature],
    tama38: list[Feature],
) -> ParcelContext:
    lines = [line for feature in streets for line in esri_lines(feature.get("geometry"))]

    on_parcel = []
    for feature in buildings:
        shape = esri_polygon(feature.get("geometry"))
        if shape is not None and _overlap_share(shape, parcel) >= MIN_OVERLAP_SHARE:
            on_parcel.append((feature.get("attributes", {}), shape.intersection(parcel).area))
    footprint = sum(area for _, area in on_parcel)
    floors = [_int(attrs.get("ms_komot")) for attrs, _ in on_parcel]
    built = sum(area * (floor or 0) for (_, area), floor in zip(on_parcel, floors, strict=True))
    largest = max(on_parcel, key=lambda pair: pair[1])[0] if on_parcel else {}

    requests = [
        feature.get("attributes", {})
        for feature in permits
        if _overlap_share(esri_polygon(feature.get("geometry")), parcel) >= MIN_OVERLAP_SHARE
    ]
    granted = [attrs for attrs in requests if epoch_date(attrs.get("permission_date"))]
    last_permit = max(granted, key=lambda attrs: attrs.get("permission_date") or 0, default=None)
    new_building = latest_new_building(requests)

    listed = [
        feature.get("attributes", {})
        for feature in preservation
        if (shape := esri_polygon(feature.get("geometry"))) is not None
        and shape.intersection(parcel).area >= MIN_PRESERVATION_OVERLAP_SQM
    ]
    preservation_name = next(
        (
            str(attrs.get("shem_mivne") or attrs.get("t_hatraa")).strip()
            for attrs in listed
            if attrs.get("shem_mivne") or attrs.get("t_hatraa")
        ),
        None,
    )
    white_city_zone = next(
        (
            str(f["attributes"]["t_ezor"])
            for f in white_city
            if f.get("attributes", {}).get("t_ezor")
        ),
        None,
    )
    tama38_zone = next(
        (
            str(f["attributes"]["zone_desc"])
            for f in tama38
            if f.get("attributes", {}).get("zone_desc")
        ),
        None,
    )

    return ParcelContext(
        polygon_wkt=parcel.wkt,
        streets_wkt=MultiLineString(lines).wkt if lines else None,
        registered_area_sqm=float(registered_area) if registered_area else round(parcel.area, 1),
        existing_buildings=len(on_parcel),
        existing_max_floors=max((f for f in floors if f), default=None),
        existing_year_built=_int(largest.get("year")),
        existing_footprint_sqm=round(footprint, 1) if on_parcel else None,
        existing_built_sqm=round(built, 1) if built else None,
        permits_count=len(granted),
        last_permit_on=epoch_date(last_permit.get("permission_date")) if last_permit else None,
        last_permit_number=(
            str(last_permit["permission_num"])
            if last_permit and last_permit.get("permission_num")
            else None
        ),
        last_permit_units=_int(last_permit.get("yechidot_diyur")) if last_permit else None,
        has_tama38_permit=any(attrs.get("sw_tama_38") == "כן" for attrs in granted),
        preservation=bool(listed),
        preservation_name=preservation_name,
        white_city_zone=white_city_zone,
        tama38_zone=tama38_zone,
        building_file=latest_building_file(requests),
        new_building_status=new_building.status if new_building else None,
        new_building_on=new_building.on if new_building else None,
        new_building_permit=new_building.number if new_building else None,
        new_building_units=new_building.units if new_building else None,
        new_building_floors=new_building.residential_floors if new_building else None,
        demolished_floors=new_building.demolished_floors if new_building else None,
        demolished_sqm=new_building.demolished_sqm if new_building else None,
    )


def parcel_shape(wkt: str | None) -> Polygon | MultiPolygon | None:
    """A stored parcel polygon."""
    shape = from_wkt(wkt) if wkt else None
    return shape if isinstance(shape, Polygon | MultiPolygon) else None


def street_lines(wkt: str | None) -> list[LineString]:
    """Stored street centrelines."""
    shape = from_wkt(wkt) if wkt else None
    if isinstance(shape, LineString):
        return [shape]
    if isinstance(shape, MultiLineString):
        return list(shape.geoms)
    return []
