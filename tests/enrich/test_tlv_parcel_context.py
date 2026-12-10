import json
from datetime import date
from typing import Any

import httpx
import pytest
import respx
from shapely import MultiPolygon, Polygon

from ron_zilka.enrich.tlv_gis import BASE_URL, PARCEL_LAYER
from ron_zilka.enrich.tlv_parcel_context import (
    TelAvivParcelContext,
    build_context,
    esri_polygon,
    parcel_shape,
    street_lines,
)
from ron_zilka.rights.models import NewBuildingStatus

from support import FIXTURES


class DictCache:
    def __init__(self, data: dict[str, dict[str, Any]] | None = None) -> None:
        self.data = dict(data or {})

    def get(self, key: str) -> dict[str, Any] | None:
        return self.data.get(key)

    def put(self, key: str, payload: dict[str, Any]) -> None:
        self.data[key] = payload


def recorded(gush: int, helka: int) -> dict[str, dict[str, Any]]:
    path = FIXTURES / "tlv_rights" / f"context_{gush}_{helka}.json"
    data: dict[str, dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    return data


def square(x0: float, y0: float, size: float, *, clockwise: bool = True) -> list[list[float]]:
    ring = [[x0, y0], [x0, y0 + size], [x0 + size, y0 + size], [x0 + size, y0], [x0, y0]]
    return ring if clockwise else ring[::-1]


def test_esri_polygon_shells_and_holes() -> None:
    shape = esri_polygon({"rings": [square(0, 0, 10), square(2, 2, 2, clockwise=False)]})
    assert isinstance(shape, Polygon)
    assert shape.area == 96
    multi = esri_polygon({"rings": [square(0, 0, 10), square(20, 0, 10)]})
    assert isinstance(multi, MultiPolygon)
    assert esri_polygon(None) is None


@pytest.mark.anyio
async def test_context_from_recorded_responses() -> None:
    with respx.mock() as router:
        async with httpx.AsyncClient() as client:
            context = await TelAvivParcelContext(
                client, cache=DictCache(recorded(6212, 543))
            ).fetch(6212, 543)
        assert not router.calls
    assert context is not None
    assert context.registered_area_sqm == 593
    assert (context.existing_buildings, context.existing_max_floors) == (1, 2)
    assert context.existing_year_built == 1947
    assert context.existing_footprint_sqm == pytest.approx(200.8, abs=0.1)
    assert context.existing_built_sqm == pytest.approx(401.7, abs=0.1)
    assert context.tama38_zone == "רובעים 3,4"
    assert context.preservation is False
    assert context.white_city_zone is None
    shape = parcel_shape(context.polygon_wkt)
    assert shape is not None and shape.area == pytest.approx(589.1, abs=0.5)
    assert street_lines(context.streets_wkt)


@pytest.mark.anyio
async def test_new_building_request_from_recorded_responses() -> None:
    async with httpx.AsyncClient() as client:
        context = await TelAvivParcelContext(client, cache=DictCache(recorded(6213, 460))).fetch(
            6213, 460
        )
    assert context is not None
    assert context.building_file == "04780040"
    assert context.new_building_status is NewBuildingStatus.REQUESTED
    assert context.new_building_on == date(2023, 6, 21)
    assert (context.new_building_units, context.new_building_floors) == (29, 10)
    assert (context.demolished_floors, context.demolished_sqm) == (4, 1239.92)
    assert context.permits_count == 0


@pytest.mark.anyio
async def test_fresh_fetch_bypasses_cache_and_unknown_parcel_is_none() -> None:
    cache = DictCache(recorded(6212, 543))
    with respx.mock() as router:
        route = router.get(f"{BASE_URL}/{PARCEL_LAYER}/query").respond(json={"features": []})
        async with httpx.AsyncClient() as client:
            context = await TelAvivParcelContext(client, cache=cache).fetch(6212, 543, fresh=True)
    assert context is None
    assert route.call_count == 1
    assert cache.data["tlv:ctx:6212:543:parcel"] == {"features": []}


def test_neighbours_and_permits_are_filtered_by_overlap() -> None:
    parcel = Polygon([(0, 0), (0, 20), (20, 20), (20, 0)])
    inside = {"rings": [square(5, 5, 10)]}
    neighbour = {"rings": [square(19, 5, 10)]}
    context = build_context(
        parcel,
        registered_area=None,
        streets=[],
        buildings=[
            {"attributes": {"ms_komot": 3, "year": 1960}, "geometry": inside},
            {"attributes": {"ms_komot": 9, "year": 2020}, "geometry": neighbour},
        ],
        permits=[
            {
                "attributes": {
                    "permission_date": 1_600_000_000_000,
                    "permission_num": 123,
                    "yechidot_diyur": 12,
                    "sw_tama_38": "כן",
                },
                "geometry": inside,
            },
            {"attributes": {"permission_date": None}, "geometry": inside},
        ],
        preservation=[{"attributes": {"t_hatraa": "מבנה לשימור"}, "geometry": inside}],
        white_city=[{"attributes": {"t_ezor": "אזור ההכרזה"}}],
        tama38=[],
    )
    assert (context.existing_buildings, context.existing_max_floors) == (1, 3)
    assert (context.existing_footprint_sqm, context.existing_built_sqm) == (100, 300)
    assert context.registered_area_sqm == 400
    assert (context.permits_count, context.last_permit_number, context.last_permit_units) == (
        1,
        "123",
        12,
    )
    assert context.has_tama38_permit is True
    assert (context.preservation, context.preservation_name) == (True, "מבנה לשימור")
    assert context.white_city_zone == "אזור ההכרזה"
    assert context.streets_wkt is None
