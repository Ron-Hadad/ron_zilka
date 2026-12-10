"""Gush/Helka lookup from the Tel Aviv-Yafo municipality's public ArcGIS service.

Layer 527 (addresses) carries `ms_gush`/`ms_chelka` per street and house number.
Layer 524 (parcels) answers point-in-polygon queries for listings that only have coordinates.
"""

import re
from typing import Any, Protocol

import httpx

from ron_zilka.enrich import ParcelMatch
from ron_zilka.http_client import get_with_retry
from ron_zilka.log import get_logger
from ron_zilka.models import GushHelkaSource
from ron_zilka.parsing.address import house_number_digits
from ron_zilka.parsing.text import normalize_text

BASE_URL = "https://gisn.tel-aviv.gov.il/arcgis/rest/services/IView2/MapServer"
ADDRESS_LAYER = 527
PARCEL_LAYER = 524
MIN_STREET_SIMILARITY = 0.5

_STREET_TYPE_WORDS = frozenset(
    {"רחוב", "רח'", "שדרות", "שד'", "סמטת", "סמ'", "דרך", "כיכר", "ככר", "שביל", "מעבר"}
)
_TOKEN = re.compile(r"[\u05d0-\u05ea]+(?:'[\u05d0-\u05ea]*)*|\d+")

log = get_logger(__name__)


class JsonCache(Protocol):
    def get(self, key: str) -> dict[str, Any] | None: ...

    def put(self, key: str, payload: dict[str, Any]) -> None: ...


class GisError(Exception):
    pass


async def query_layer(
    client: httpx.AsyncClient, base_url: str, layer: int, params: dict[str, str]
) -> list[dict[str, Any]]:
    """Raw features (attributes and, when requested, geometry) of an ArcGIS layer query."""
    response = await get_with_retry(
        client, f"{base_url}/{layer}/query", params={**params, "f": "json"}
    )
    response.raise_for_status()
    data = response.json()
    if "error" in data:
        raise GisError(str(data["error"]))
    return list(data.get("features", []))


def street_tokens(street: str) -> list[str]:
    """Words of a street name without type words, e.g. "שדרות רוטשילד" -> ["רוטשילד"]."""
    words = _TOKEN.findall(normalize_text(street))
    return [word for word in words if word not in _STREET_TYPE_WORDS]


def street_similarity(tokens: list[str], candidate: str) -> float:
    ours, theirs = set(tokens), set(street_tokens(candidate))
    if not ours or not theirs:
        return 0.0
    return len(ours & theirs) / len(ours | theirs)


def choose_address(tokens: list[str], features: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The best-matching address by street-name similarity; None when the best is ambiguous."""
    scored = [
        (street_similarity(tokens, str(f.get("t_rechov") or "")), f)
        for f in features
        if f.get("ms_gush") and f.get("ms_chelka")
    ]
    scored = [(score, f) for score, f in scored if score >= MIN_STREET_SIMILARITY]
    if not scored:
        return None
    best_score = max(score for score, _ in scored)
    best = [f for score, f in scored if score == best_score]
    if len({(f["ms_gush"], f["ms_chelka"]) for f in best}) > 1:
        return None
    return best[0]


class TelAvivGis:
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

    async def _query(self, layer: int, cache_key: str, params: dict[str, str]) -> list[Any]:
        if self._cache and (cached := self._cache.get(cache_key)) is not None:
            return list(cached.get("features", []))
        raw = await query_layer(self._client, self._base_url, layer, params)
        features = [feature.get("attributes", {}) for feature in raw]
        if self._cache:
            self._cache.put(cache_key, {"features": features})
        return features

    async def lookup_address(self, street: str, house_number: int) -> ParcelMatch | None:
        tokens = street_tokens(street)
        if not tokens:
            return None
        anchor = max(tokens, key=len).replace("'", "''")
        features = await self._query(
            ADDRESS_LAYER,
            f"tlv:address:{' '.join(tokens)}:{house_number}",
            {
                "where": f"t_rechov LIKE '%{anchor}%' AND ms_bayit = {house_number}",
                "outFields": "t_rechov,ms_bayit,ms_gush,ms_chelka,lat,lon",
                "returnGeometry": "false",
            },
        )
        best = choose_address(tokens, features)
        if best is None:
            return None
        return ParcelMatch(
            gush=int(best["ms_gush"]),
            helka=int(best["ms_chelka"]),
            source=GushHelkaSource.TLV_GIS,
            lat=best.get("lat"),
            lon=best.get("lon"),
        )

    async def lookup_point(self, lat: float, lon: float) -> ParcelMatch | None:
        features = await self._query(
            PARCEL_LAYER,
            f"tlv:point:{lat:.6f},{lon:.6f}",
            {
                "geometry": f"{lon},{lat}",
                "geometryType": "esriGeometryPoint",
                "inSR": "4326",
                "spatialRel": "esriSpatialRelIntersects",
                "outFields": "ms_gush,ms_chelka",
                "returnGeometry": "false",
            },
        )
        for feature in features:
            if feature.get("ms_gush") and feature.get("ms_chelka"):
                return ParcelMatch(
                    gush=int(feature["ms_gush"]),
                    helka=int(feature["ms_chelka"]),
                    source=GushHelkaSource.TLV_GIS,
                    lat=lat,
                    lon=lon,
                )
        return None

    async def lookup(
        self,
        *,
        street: str | None,
        house_number: str | None,
        lat: float | None,
        lon: float | None,
    ) -> ParcelMatch | None:
        try:
            number = house_number_digits(house_number)
            if (
                street
                and number is not None
                and (match := await self.lookup_address(street, number))
            ):
                return match
            if lat is not None and lon is not None:
                return await self.lookup_point(lat, lon)
        except (httpx.HTTPError, GisError, ValueError) as error:
            log.warning("tlv_gis.lookup_failed", street=street, error=str(error))
        return None
