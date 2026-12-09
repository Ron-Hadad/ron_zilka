import re
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy.orm import Session, sessionmaker

from ron_zilka.db.repository import GisCacheRepository
from ron_zilka.enrich.tlv_gis import (
    ADDRESS_LAYER,
    BASE_URL,
    PARCEL_LAYER,
    TelAvivGis,
    choose_address,
    street_similarity,
    street_tokens,
)
from ron_zilka.models import GushHelkaSource

from support import load_json

ADDRESS_URL = f"{BASE_URL}/{ADDRESS_LAYER}/query"
PARCEL_URL = f"{BASE_URL}/{PARCEL_LAYER}/query"
ADDRESS_FIXTURES = (
    "tlv_gis/address_marshal_43.json",
    "tlv_gis/address_harechev_9.json",
    "tlv_gis/address_ben_yehuda_12.json",
)
WHERE = re.compile(r"t_rechov LIKE '%(?P<anchor>.+?)%' AND ms_bayit = (?P<number>\d+)")


def address_response(request: httpx.Request) -> httpx.Response:
    """Answer like the real layer: substring match on street name plus exact house number."""
    where = WHERE.fullmatch(request.url.params["where"])
    assert where is not None
    features = [
        feature
        for fixture in ADDRESS_FIXTURES
        for feature in load_json(fixture)["features"]
        if where["anchor"] in feature["attributes"]["t_rechov"]
        and feature["attributes"]["ms_bayit"] == int(where["number"])
    ]
    return httpx.Response(200, json={"features": features})


def test_street_tokens_drop_type_words() -> None:
    assert street_tokens("שדרות רוטשילד") == ["רוטשילד"]
    assert street_tokens("רח' בן יהודה") == ["בן", "יהודה"]
    assert street_tokens("המלך ג׳ורג׳") == ["המלך", "ג'ורג'"]


def test_street_similarity_ignores_word_order() -> None:
    assert street_similarity(["לואי", "מרשל"], "מרשל לואי") == 1.0
    assert street_similarity(["הרכב"], "הרכבי אברהם") == 0.0


def test_choose_address_rejects_ambiguous_matches() -> None:
    features: list[dict[str, Any]] = [
        {"t_rechov": "הרצל", "ms_gush": 1, "ms_chelka": 1},
        {"t_rechov": "הרצל", "ms_gush": 2, "ms_chelka": 2},
    ]
    assert choose_address(["הרצל"], features) is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("street", "number", "expected"),
    [
        ("לואי מרשל", "43", (6212, 1107)),
        ("הרכב", "9", (7067, 1)),
        ("בן יהודה", "12", (6910, 94)),
        ("רחוב שלא קיים", "1", None),
    ],
)
async def test_address_lookup(street: str, number: str, expected: tuple[int, int] | None) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ADDRESS_URL).mock(side_effect=address_response)
        async with httpx.AsyncClient() as client:
            match = await TelAvivGis(client).lookup(
                street=street, house_number=number, lat=None, lon=None
            )
    if expected is None:
        assert match is None
    else:
        assert match is not None
        assert (match.gush, match.helka) == expected
        assert match.source is GushHelkaSource.TLV_GIS
        assert match.lat is not None


@pytest.mark.anyio
async def test_falls_back_to_point_lookup() -> None:
    with respx.mock(assert_all_called=True) as router:
        router.get(ADDRESS_URL).mock(side_effect=address_response)
        point = router.get(PARCEL_URL).respond(json=load_json("tlv_gis/parcel_point.json"))
        async with httpx.AsyncClient() as client:
            match = await TelAvivGis(client).lookup(
                street="לא קיים", house_number="5", lat=32.0636, lon=34.7794
            )
    assert match is not None
    assert (match.gush, match.helka) == (6941, 48)
    assert point.calls.last.request.url.params["inSR"] == "4326"


@pytest.mark.anyio
async def test_cache_avoids_repeat_requests(session_factory: sessionmaker[Session]) -> None:
    cache = GisCacheRepository(session_factory)
    with respx.mock() as router:
        route = router.get(ADDRESS_URL).mock(side_effect=address_response)
        async with httpx.AsyncClient() as client:
            gis = TelAvivGis(client, cache=cache)
            for _ in range(3):
                match = await gis.lookup(street="לואי מרשל", house_number="43", lat=None, lon=None)
                assert match is not None
    assert route.call_count == 1


@pytest.mark.anyio
async def test_service_errors_do_not_raise() -> None:
    with respx.mock() as router:
        router.get(ADDRESS_URL).respond(json={"error": {"code": 400, "message": "bad"}})
        async with httpx.AsyncClient() as client:
            match = await TelAvivGis(client).lookup(
                street="הרכב", house_number="9", lat=None, lon=None
            )
    assert match is None
