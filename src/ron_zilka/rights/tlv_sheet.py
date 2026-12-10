"""Official rights sheets (דף זכויות / מידע מוקדם) from the Tel Aviv-Yafo engineering site.

The options page lists the report variants offered for a parcel (for example "בנין חדש" and
"בנין קיים"); each variant is a separate PDF. Requests are plain GETs, kept slow on purpose.
"""

import asyncio
import hashlib
import random
import re
from pathlib import Path

import httpx

from ron_zilka.http_client import RetryableStatusError, get_with_retry
from ron_zilka.log import get_logger
from ron_zilka.rights.models import SheetIndex, SheetOption

BASE_URL = "https://gisn.tel-aviv.gov.il/medamukdam/fr_asp"
PAGE_ENCODING = "cp1255"

_JS_VAR = re.compile(r"^\s*(is_\w+)\s*=\s*'(.*)';\s*$", re.MULTILINE)
_OPTION = re.compile(r"<OPTION\s+VALUE=(\w+)>([^<]*)", re.IGNORECASE)

log = get_logger(__name__)


class SheetError(Exception):
    pass


def parse_options_page(html: str, *, gush: int, helka: int) -> SheetIndex | None:
    """The parcel's report options; None when the site offers no sheet for it."""
    variables = dict(_JS_VAR.findall(html))
    options = [
        SheetOption(code=code, label=" ".join(label.split()))
        for code, label in _OPTION.findall(variables.get("is_opts", ""))
    ]
    if not options:
        return None
    migrash = variables.get("is_migrash", "").strip()
    status = variables.get("is_status", "").strip()
    return SheetIndex(
        gush=gush,
        helka=helka,
        migrash=int(migrash) if migrash.isdigit() else None,
        gush_status=variables.get("is_gushstatus", "").strip() or None,
        status_code=status if status.isdigit() else "0",
        options=options,
    )


def sheet_url(gush: int, helka: int, *, base_url: str = BASE_URL) -> str:
    """The official page a person can open to see the parcel's rights sheet."""
    return f"{base_url}/fr_meda_main.asp?gush={gush}&helka={helka}&iriaMode=internet"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def report_path(root: Path, gush: int, helka: int, option_code: str) -> Path:
    return root / f"{gush}-{helka}" / f"opt{option_code}.pdf"


def store_report(root: Path, gush: int, helka: int, option_code: str, pdf: bytes) -> Path:
    path = report_path(root, gush, helka, option_code)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pdf)
    return path


class TelAvivRightsSheet:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str = BASE_URL,
        timeout_seconds: float = 60.0,
        concurrency: int = 2,
        min_delay_seconds: float = 1.0,
        max_delay_seconds: float = 3.0,
    ) -> None:
        self._client = client
        self._base_url = base_url
        self._timeout = timeout_seconds
        self._semaphore = asyncio.Semaphore(concurrency)
        self._delay = (min_delay_seconds, max_delay_seconds)

    def sheet_url(self, gush: int, helka: int) -> str:
        return sheet_url(gush, helka, base_url=self._base_url)

    async def _get(self, url: str, params: dict[str, str | int]) -> httpx.Response:
        async with self._semaphore:
            await asyncio.sleep(random.uniform(*self._delay))
            response = await get_with_retry(
                self._client, url, params=params, attempts=3, timeout=self._timeout
            )
        response.raise_for_status()
        return response

    async def options(self, gush: int, helka: int) -> SheetIndex | None:
        try:
            response = await self._get(
                f"{self._base_url}/fr_meda_main.asp",
                {"gush": gush, "helka": helka, "iriaMode": "internet"},
            )
        except RetryableStatusError as error:
            raise SheetError(f"options page for {gush}/{helka}: {error}") from error
        return parse_options_page(
            response.content.decode(PAGE_ENCODING, errors="replace"), gush=gush, helka=helka
        )

    async def report(self, index: SheetIndex, option: SheetOption) -> bytes:
        params: dict[str, str | int] = {
            "gush": index.gush,
            "helka": index.report_helka,
            "opt": option.code,
            "status": index.status_code,
            "street": 0,
            "house": 0,
        }
        try:
            response = await self._get(f"{self._base_url}/fr_meda_single.asp", params)
        except RetryableStatusError as error:
            raise SheetError(f"report {option.code} for {index.gush}/{index.helka}") from error
        if not response.content.startswith(b"%PDF"):
            raise SheetError(
                f"report {option.code} for {index.gush}/{index.helka} is not a PDF "
                f"({response.headers.get('content-type')})"
            )
        log.debug("rights.report_fetched", gush=index.gush, helka=index.helka, opt=option.code)
        return response.content
